package app.aniplayer.playback

import android.content.Context
import android.media.MediaExtractor
import android.media.MediaFormat
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.ParcelFileDescriptor
import android.os.ProxyFileDescriptorCallback
import android.os.storage.StorageManager
import android.system.ErrnoException
import android.system.OsConstants
import app.aniplayer.shared.model.VideoFile
import com.arthenica.ffmpegkit.FFmpegKit
import com.arthenica.ffmpegkit.ReturnCode
import java.io.File
import java.io.IOException
import java.util.concurrent.atomic.AtomicReference
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import okhttp3.Call
import okhttp3.OkHttpClient
import okhttp3.Request

/** Use the existing HTTP client's authenticated byte ranges through a seekable
 * file descriptor. FFmpeg sees a local descriptor without URLs or cookies. */
internal class AndroidSoftwareTranscoder(private val context: Context, http: OkHttpClient) {
    private val upstream = http.newBuilder().followRedirects(false).followSslRedirects(false).build()

    suspend fun export(url: String, file: VideoFile, startMs: Long, endMs: Long, target: File) =
        withContext(Dispatchers.IO) {
            require(file.size > 0)
            val thread = HandlerThread("client-transcode-range").apply { start() }
            val input = FfmpegRangeInput(upstream, url, file.size) { thread.quitSafely() }
            var descriptorOpened = false
            try {
                val storage = checkNotNull(context.getSystemService(StorageManager::class.java))
                storage.openProxyFileDescriptor(
                    ParcelFileDescriptor.MODE_READ_ONLY, input, Handler(thread.looper),
                ).use { descriptor ->
                    descriptorOpened = true
                    val height = checkNotNull(file.height)
                    val rate = (height.toLong() * height * 6).coerceIn(1_200_000, 24_000_000)
                    val args = arrayOf(
                        "-hide_banner", "-nostdin", "-loglevel", "error",
                        "-protocol_whitelist", "fd",
                        "-threads", "2", "-ss", milliseconds(startMs), "-fd", descriptor.fd.toString(), "-i", "fd:",
                        "-t", milliseconds(endMs - startMs), "-map", "0:v:0", "-map", "0:a:0?",
                        "-sn", "-dn", "-filter_threads", "1", "-pix_fmt", "yuv420p",
                        "-c:v", "libopenh264", "-threads:v", "2", "-b:v", rate.toString(), "-g", "48",
                        "-c:a", "aac", "-b:a", "192k",
                        "-movflags", "+empty_moov+default_base_moof+frag_keyframe", "-f", "mp4", "-y", target.absolutePath,
                    )
                    suspendCancellableCoroutine { continuation ->
                        val session = FFmpegKit.executeWithArgumentsAsync(args) { result ->
                            if (!continuation.isActive) {
                                target.delete()
                            } else if (ReturnCode.isSuccess(result.returnCode)) {
                                continuation.resume(Unit)
                            } else {
                                continuation.resumeWithException(IOException("Local software video conversion failed"))
                            }
                        }
                        continuation.invokeOnCancellation {
                            input.cancel()
                            FFmpegKit.cancel(session.sessionId)
                        }
                    }
                }
                verifyOutput(target, file)
            } finally {
                input.cancel()
                if (!descriptorOpened) thread.quitSafely()
            }
        }

    private fun verifyOutput(output: File, file: VideoFile) {
        val extractor = MediaExtractor()
        try {
            extractor.setDataSource(output.absolutePath)
            val tracks = (0 until extractor.trackCount).associateBy { index ->
                extractor.getTrackFormat(index).getString(MediaFormat.KEY_MIME)
            }
            val video = checkNotNull(tracks[MediaFormat.MIMETYPE_VIDEO_AVC])
            val format = extractor.getTrackFormat(video)
            check(format.getInteger(MediaFormat.KEY_WIDTH) == file.width &&
                format.getInteger(MediaFormat.KEY_HEIGHT) == file.height)
            verifySample(extractor, video)
            if (file.audioCodec.isNotBlank()) {
                verifySample(extractor, checkNotNull(tracks[MediaFormat.MIMETYPE_AUDIO_AAC]))
            }
        } finally {
            extractor.release()
        }
    }

    private fun verifySample(extractor: MediaExtractor, track: Int) {
        extractor.selectTrack(track)
        check(extractor.sampleTrackIndex == track)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) check(extractor.sampleSize > 0)
        extractor.unselectTrack(track)
    }

    private fun milliseconds(value: Long) = "${value / 1000}.${(value % 1000).toString().padStart(3, '0')}"
}

private class FfmpegRangeInput(
    private val http: OkHttpClient,
    private val url: String,
    private val size: Long,
    private val releaseThread: () -> Unit,
) : ProxyFileDescriptorCallback() {
    private var cachedStart = -1L
    private var cached = ByteArray(0)
    private val reading = AtomicReference<Call?>()
    @Volatile private var canceled = false

    override fun onGetSize(): Long = size

    override fun onRead(offset: Long, size: Int, data: ByteArray): Int {
        if (offset >= this.size) return 0
        if (offset < 0 || canceled) throw ErrnoException("read", OsConstants.EIO)
        val length = minOf(size.toLong(), this.size - offset).toInt()
        var copied = 0
        try {
            while (copied < length) {
                val position = offset + copied
                if (position !in cachedStart until cachedStart + cached.size) readBlock(position)
                val start = (position - cachedStart).toInt()
                val count = minOf(length - copied, cached.size - start)
                cached.copyInto(data, copied, start, start + count)
                copied += count
            }
        } catch (badInput: IOException) {
            throw ErrnoException("read", OsConstants.EIO, badInput)
        }
        return copied
    }

    private fun readBlock(position: Long) {
        val offset = if (position < HEADER_SIZE) 0 else HEADER_SIZE + (position - HEADER_SIZE) / BLOCK_SIZE * BLOCK_SIZE
        val blockSize = if (offset == 0L) HEADER_SIZE else BLOCK_SIZE
        val end = minOf(offset + blockSize, size) - 1
        val request = Request.Builder().url(url).header("Range", "bytes=$offset-$end")
            .header("Accept-Encoding", "identity").build()
        val call = http.newCall(request)
        reading.set(call)
        if (canceled) call.cancel()
        try {
            call.execute().use { response ->
                if (response.code != 206 || response.header("Content-Range") != "bytes $offset-$end/$size") {
                    throw IOException("Source did not honor local media byte range")
                }
                val block = ByteArray((end - offset + 1).toInt())
                val stream = response.body?.byteStream() ?: throw IOException("Local media response is empty")
                java.io.DataInputStream(stream).readFully(block)
                cached = block
                cachedStart = offset
            }
        } finally {
            reading.compareAndSet(call, null)
        }
    }

    override fun onRelease() {
        cancel()
        releaseThread()
    }

    fun cancel() {
        canceled = true
        reading.getAndSet(null)?.cancel()
    }

    private companion object {
        const val HEADER_SIZE = 128 * 1024L
        const val BLOCK_SIZE = 2 * 1024 * 1024L
    }
}
