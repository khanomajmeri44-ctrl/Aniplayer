package app.aniplayer.playback

import android.content.Context
import android.net.Uri
import android.os.SystemClock
import androidx.annotation.OptIn
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.ParserException
import androidx.media3.common.util.Clock
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.ByteArrayDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.DataSourceBitmapLoader
import androidx.media3.datasource.HttpDataSource
import androidx.media3.datasource.TransferListener
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.transformer.Composition
import androidx.media3.transformer.DefaultAssetLoaderFactory
import androidx.media3.transformer.DefaultDecoderFactory
import androidx.media3.transformer.DefaultEncoderFactory
import androidx.media3.transformer.EditedMediaItem
import androidx.media3.transformer.ExportException
import androidx.media3.transformer.ExportResult
import androidx.media3.transformer.InAppFragmentedMp4Muxer
import androidx.media3.transformer.Transformer
import app.aniplayer.shared.model.VideoFile
import app.aniplayer.shared.playback.ClientTranscodeAsset
import app.aniplayer.shared.playback.ClientTranscodePlatform
import java.io.File
import java.io.IOException
import java.nio.ByteBuffer
import java.util.Locale
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlin.math.ceil
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.OkHttpClient

/** Private, in-process HLS transport. Each requested interval is exported by
 * Media3 and gets its own initialization segment and discontinuity. */
@OptIn(UnstableApi::class)
internal class AndroidClientTranscoder(
    private val context: Context,
    http: OkHttpClient,
) : ClientTranscodePlatform {
    private data class PlaybackSample(val id: String, val bufferedMs: Long, val rate: Float)
    @Volatile private var playback: PlaybackSample? = null

    fun observePlayback(uri: Uri?, bufferedMs: Long, rate: Float, intendsPlayback: Boolean) {
        playback = if (uri?.scheme == SCHEME && intendsPlayback) {
            uri.host?.let { PlaybackSample(it, bufferedMs, rate) }
        } else null
    }

    private val sessions = ConcurrentHashMap<String, LocalSession>()
    private val upstream = OkHttpDataSource.Factory(http)
    private val software by lazy { AndroidSoftwareTranscoder(context, http) }

    override suspend fun openClientTranscode(
        sourceUrl: String, file: VideoFile, durationSeconds: Double, resumeSeconds: Double,
    ): ClientTranscodeAsset? {
        if (Uri.parse(sourceUrl).scheme !in setOf("http", "https") || file.width == null || file.height == null ||
            !durationSeconds.isFinite() || durationSeconds <= 0.0 || durationSeconds > 24 * 3600 ||
            !resumeSeconds.isFinite()) return null
        val id = UUID.randomUUID().toString()
        val local = LocalSession(id, sourceUrl, file, ceil(durationSeconds * 1000).toLong())
        var published = false
        try {
            local.parts((resumeSeconds * 1000 / SEGMENT_MS).toInt().coerceIn(0, local.count - 1))
            sessions[id] = local
            published = true
            return ClientTranscodeAsset("$SCHEME://$id/index.m3u8") { sessions.remove(id)?.close() }
        } finally {
            if (!published) local.close()
        }
    }

    fun handles(uri: Uri) = uri.scheme == SCHEME

    fun routingFactory(normal: DataSource.Factory): DataSource.Factory = DataSource.Factory {
        object : DataSource {
            private val listeners = mutableListOf<TransferListener>()
            private var delegate: DataSource? = null
            override fun addTransferListener(listener: TransferListener) { listeners.add(listener) }
            override fun open(spec: DataSpec): Long {
                val next = if (handles(spec.uri)) ByteArrayDataSource { uri -> data(uri) } else normal.createDataSource()
                delegate = next
                listeners.forEach(next::addTransferListener)
                return next.open(spec)
            }
            override fun getUri(): Uri? = delegate?.uri
            override fun getResponseHeaders(): Map<String, List<String>> = delegate?.responseHeaders.orEmpty()
            override fun read(buffer: ByteArray, offset: Int, length: Int): Int =
                checkNotNull(delegate).read(buffer, offset, length)
            override fun close() { delegate?.close(); delegate = null }
        }
    }

    private fun data(uri: Uri): ByteArray {
        val id = uri.host ?: throw IOException("Invalid local media URL")
        val session = sessions[id] ?: throw IOException("Closed local media")
        if (uri.path == "/index.m3u8") return session.playlist()
        val paths = uri.pathSegments
        val index = paths.getOrNull(1)?.toIntOrNull()
        if (paths.size != 2 || index == null || index !in 0 until session.count ||
            paths[0] !in setOf("init", "segment")) throw IOException("Invalid local media interval")
        try {
            val parts = runBlocking { session.parts(index) }
            return if (paths[0] == "init") parts.init else parts.media
        } catch (error: Exception) {
            if (sessions.remove(id, session)) session.close()
            throw ParserException.createForMalformedContainer("Local video conversion failed", error)
        }
    }

    private inner class LocalSession(val id: String, val url: String, val file: VideoFile, val durationMs: Long) {
        val count = ceil(durationMs.toDouble() / SEGMENT_MS).toInt()
        private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        private val segments = LinkedHashMap<Int, Mp4Parts>()
        private val gate = Mutex()
        private val pace = LocalTranscodePace()
        private var previousIndex = -1
        private var fallbackIndex = -1
        private var useSoftware = file.codecName in setOf("h264", "avc", "avc1") &&
            listOf("10le", "10be", "12le", "12be", "p10", "p12").any(file.pixelFormat::contains)

        fun close() { scope.cancel() }

        fun playlist(): ByteArray = buildString {
            append("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:6\n")
            for (index in 0 until count) {
                if (index > 0) append("#EXT-X-DISCONTINUITY\n")
                append("#EXT-X-MAP:URI=\"init/$index\"\n")
                val length = minOf(SEGMENT_MS, durationMs - index * SEGMENT_MS)
                append("#EXTINF:${String.format(Locale.ROOT, "%.3f", length / 1000.0)},\nsegment/$index\n")
            }
            append("#EXT-X-ENDLIST\n")
        }.encodeToByteArray()

        suspend fun parts(index: Int): Mp4Parts {
            val task = scope.async {
                gate.withLock {
                    segments.remove(index)?.let { cached -> segments[index] = cached; return@withLock cached }
                    if (previousIndex + 1 != index) {
                        pace.reset()
                        fallbackIndex = -1
                    }
                    if (index == fallbackIndex && playback?.id == id) {
                        throw IOException("Local conversion cannot maintain playback speed")
                    }
                    val startedAt = SystemClock.elapsedRealtime()
                    val start = index * SEGMENT_MS
                    val end = minOf(start + SEGMENT_MS, durationMs)
                    val segment = withTimeoutOrNull(8500) {
                        if (useSoftware) return@withTimeoutOrNull exportSoftware(url, file, start, end)
                        try {
                            export(url, file, start, end)
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (unsupported: Exception) {
                            if (generateSequence<Throwable>(unsupported) { it.cause }
                                    .any { it is HttpDataSource.HttpDataSourceException }) throw unsupported
                            useSoftware = true
                            exportSoftware(url, file, start, end)
                        }
                    } ?: throw IOException("Local media conversion timed out")
                    previousIndex = index
                    val playbackSample = playback?.takeIf { it.id == id }
                    if (playbackSample == null) {
                        pace.reset()
                    } else if (index + 1 < count && pace.observe(end - start, SystemClock.elapsedRealtime() - startedAt,
                            playbackSample.bufferedMs + end - start, playbackSample.rate)) {
                        fallbackIndex = index + 1
                    }
                    segments[index] = segment
                    if (segments.size > 3) segments.remove(segments.keys.first())
                    segment
                }
            }
            return try { task.await() } catch (cancelled: CancellationException) { task.cancel(); throw cancelled }
        }
    }

    private suspend fun exportSoftware(url: String, file: VideoFile, startMs: Long, endMs: Long): Mp4Parts {
        val target = File(context.cacheDir, "ani-local-${UUID.randomUUID()}.mp4")
        try {
            software.export(url, file, startMs, endMs, target)
            return readLocalOutput(target)
        } catch (unavailable: LinkageError) {
            throw IOException("Local software video conversion unavailable", unavailable)
        } finally {
            withContext(NonCancellable + Dispatchers.IO) { target.delete() }
        }
    }

    private suspend fun readLocalOutput(target: File): Mp4Parts = withContext(Dispatchers.IO) {
        check(target.length() in 1..(24L * 1024 * 1024))
        splitFragmentedMp4(target.readBytes())
    }

    private suspend fun export(url: String, file: VideoFile, startMs: Long, endMs: Long): Mp4Parts {
        val target = File(context.cacheDir, "ani-local-${UUID.randomUUID()}.mp4")
        var activeTransformer: Transformer? = null
        try {
            val result = withContext(Dispatchers.Main.immediate) {
                suspendCancellableCoroutine { continuation ->
                    val mediaFactory = DefaultMediaSourceFactory(context).setDataSourceFactory(upstream)
                    val assetLoader = DefaultAssetLoaderFactory(
                        context, DefaultDecoderFactory.Builder(context).build(), Clock.DEFAULT, mediaFactory,
                        DataSourceBitmapLoader(context),
                    )
                    val item = MediaItem.Builder().setUri(url).setClippingConfiguration(
                        MediaItem.ClippingConfiguration.Builder().setStartPositionMs(startMs).setEndPositionMs(endMs).build(),
                    ).build()
                    val transformer = Transformer.Builder(context)
                        .setAssetLoaderFactory(assetLoader)
                        .setVideoMimeType(MimeTypes.VIDEO_H264)
                        .setAudioMimeType(MimeTypes.AUDIO_AAC)
                        .setEncoderFactory(DefaultEncoderFactory.Builder(context).setEnableFallback(false).build())
                        .setMuxerFactory(InAppFragmentedMp4Muxer.Factory(1000))
                        .addListener(object : Transformer.Listener {
                            override fun onCompleted(composition: Composition, result: ExportResult) {
                                if (continuation.isActive) continuation.resume(result)
                            }
                            override fun onError(composition: Composition, result: ExportResult, exception: ExportException) {
                                if (continuation.isActive) continuation.resumeWithException(exception)
                            }
                        }).build()
                    if (continuation.isActive) {
                        activeTransformer = transformer
                        transformer.start(EditedMediaItem.Builder(item).build(), target.absolutePath)
                    }
                }
            }
            check(result.videoFrameCount > 0 && result.width == file.width && result.height == file.height)
            check(file.audioCodec.isBlank() || result.audioMimeType == MimeTypes.AUDIO_AAC)
            check(result.videoMimeType == MimeTypes.VIDEO_H264)
            check(result.durationMs >= endMs - startMs - 400)
            return readLocalOutput(target)
        } finally {
            try {
                withContext(NonCancellable + Dispatchers.Main.immediate) { activeTransformer?.cancel() }
            } finally {
                withContext(NonCancellable + Dispatchers.IO) { target.delete() }
            }
        }
    }

    companion object {
        private const val SCHEME = "aniplayer-transcode"
        private const val SEGMENT_MS = 6000L
    }
}

internal data class Mp4Parts(val init: ByteArray, val media: ByteArray)

internal fun splitFragmentedMp4(data: ByteArray): Mp4Parts {
    val bytes = ByteBuffer.wrap(data)
    var split = 0
    var hasMovie = false
    while (split + 8 <= data.size) {
        val end = boxEnd(bytes, split, data.size)
        when (bytes.getInt(split + 4)) {
            0x6d6f6f76 -> hasMovie = true // moov
            0x6d6f6f66 -> { // moof
                if (!hasMovie) break
                val media = data.copyOfRange(split, data.size)
                rebaseFragmentOffsets(ByteBuffer.wrap(media), split)
                return Mp4Parts(data.copyOfRange(0, split), media)
            }
        }
        split = end
    }
    throw IOException("No fragmented local video output")
}

private fun boxEnd(bytes: ByteBuffer, offset: Int, limit: Int): Int {
    if (limit - offset < 8) throw IOException("Truncated local MP4 box")
    val size = bytes.getInt(offset)
    if (size < 8 || size > limit - offset) throw IOException("Invalid local MP4 box size")
    return offset + size
}

private fun rebaseFragmentOffsets(bytes: ByteBuffer, prefixSize: Int) {
    // The Media3 muxer writes absolute tfhd offsets. The HLS extractor
    // reads each media URI from byte zero, with initialization on its own URI.
    fun walk(start: Int, limit: Int) {
        var offset = start
        while (offset < limit) {
            val end = boxEnd(bytes, offset, limit)
            when (bytes.getInt(offset + 4)) {
                0x6d6f6f66, 0x74726166 -> walk(offset + 8, end) // moof, traf
                0x74666864 -> { // tfhd
                    if (end - offset < 16) throw IOException("Truncated local MP4 track header")
                    if (bytes.getInt(offset + 8) and 1 != 0) {
                        if (end - offset < 24) throw IOException("Truncated local MP4 data offset")
                        val position = bytes.getLong(offset + 16) - prefixSize
                        if (position !in 0L until bytes.limit().toLong()) throw IOException("Invalid local MP4 data offset")
                        bytes.putLong(offset + 16, position)
                    }
                }
            }
            offset = end
        }
    }
    walk(0, bytes.limit())
}
