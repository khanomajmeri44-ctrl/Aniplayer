package app.aniplayer.ui

import app.aniplayer.shared.cache.DiskCache
import app.aniplayer.shared.model.*
import app.aniplayer.shared.playback.PlatformPlayer
import app.aniplayer.shared.playback.PlatformPlayerEvent
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.Collections
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

internal class CatalogMemoryDiskCache : DiskCache {
    private val entries = ConcurrentHashMap<String, String>()
    override fun get(key: String): String? = entries[key]
    override fun put(key: String, value: String) { entries[key] = value }
    override fun remove(key: String) { entries.remove(key) }
}

/** Local HTTP responses are held explicitly to exercise real UI request ordering. */
internal class CatalogInteractionFixture : AutoCloseable {
    class Pending(val path: String, val body: String) {
        private val gate = CountDownLatch(1)
        @Volatile var status = 200
        @Volatile var payload = "{}"
        @Volatile var sent = false
        fun complete(payload: String, status: Int = 200) {
            this.payload = payload
            this.status = status
            gate.countDown()
        }
        fun await() = gate.await(25, TimeUnit.SECONDS)
    }
    private val server = ServerSocket(0, 20, InetAddress.getByName("127.0.0.1"))
    private val executor = Executors.newCachedThreadPool { Thread(it, "catalog-local-fixture").apply { isDaemon = true } }
    @Volatile private var closed = false
    @Volatile var extras: String = """{"items":[]}"""
    @Volatile var heldCalendar: Pending? = null
    @Volatile var heldRooms: Pending? = null
    val previews = Collections.synchronizedList(mutableListOf<Pending>())
    val subscriptions = Collections.synchronizedList(mutableListOf<Pending>())
    val replacementPreviews = Collections.synchronizedList(mutableListOf<String>())
    val url = "http://127.0.0.1:${server.localPort}/"
    val summary = (1..12).joinToString("\n") { "第${it}段完整简介，保持放大后的字体与自然换行。" }
    val work = CatalogItem(id = 42, title = "需要自然换行的很长作品标题与篇章信息", groupName = "很长的字幕组与发行信息需要自然换行", bangumiTv = CatalogBangumiTv(CatalogSubject(id = 900, summary = summary)))
    val missing = EpisodeMedia(episode = 83.0, displayEpisode = 11.0, file = 2, name = "待补资源", status = "missing")
    val episodes = EpisodeCatalog(items = listOf(missing), seriesEntries = listOf(SeriesEntry(42, label = "第一篇章"), SeriesEntry(43, label = "第二篇章")))

    init { executor.execute { while (!closed) { val socket = try { server.accept() } catch (_: Exception) { break }; executor.execute { handle(socket) } } } }
    private fun readLine(input: BufferedInputStream): String = buildString {
        while (true) { val c = input.read(); if (c < 0 || c == 10) break; if (c != 13) append(c.toChar()) }
    }
    private fun handle(socket: Socket) = socket.use {
        try {
            socket.soTimeout = 5000
            val input = BufferedInputStream(socket.getInputStream())
            val request = readLine(input).split(' ')
            val path = request.getOrNull(1).orEmpty()
            val plainPath = path.substringBefore('?')
            var length = 0
            while (true) { val line = readLine(input); if (line.isEmpty()) break; if (line.startsWith("Content-Length:", true)) length = line.substringAfter(':').trim().toInt() }
            val body = if (length > 0) input.readNBytes(length).toString(Charsets.UTF_8) else ""
            if (plainPath == "/api/replacement/download") replacementPreviews.add(body)
            val pending = when {
                plainPath == "/api/mikan/calendar" -> heldCalendar
                plainPath == "/api/v1/watch-rooms" -> heldRooms
                plainPath.startsWith("/api/mikan/bangumi/") -> Pending(path, body).also { previews.add(it) }
                plainPath == "/api/v1/subscriptions" -> Pending(path, body).also { subscriptions.add(it) }
                else -> null
            }
            if (pending != null && !pending.await()) return@use
            val response = pending?.payload ?: when {
                plainPath == "/api/mikan/calendar" -> Json.encodeToString(MikanListPayload(items = listOf(MikanCard(42, "作品 A"), MikanCard(43, "作品 B"))))
                plainPath == "/api/v1/catalog" -> Json.encodeToString(CatalogPayload(items = listOf(work)))
                plainPath == "/api/v1/library/42/extras" -> extras
                plainPath.startsWith("/api/v1/library/") && plainPath.endsWith("/episodes") -> Json.encodeToString(episodes)
                plainPath.startsWith("/api/v1/library/") && plainPath.endsWith("/download") -> "{\"status\":\"missing\"}"
                plainPath == "/api/replacement/options" -> Json.encodeToString(ReplacementOptionsPayload(groups = (1..10).map { ReplacementOption(it.toLong(), "长名字字幕组 $it · 完整资源名称") }))
                plainPath == "/api/replacement/download" -> Json.encodeToString(ReplacementPreviewPayload(submitted = listOf(ReplacementSource(83.0, "本地预览字幕组", (1..12).joinToString("\n") { "完整资源预览段落 $it，不省略资源说明。" }))))
                plainPath == "/api/progress" -> Json.encodeToString(WatchProgressPayload())
                plainPath == "/api/v1/watch-rooms" -> "{\"rooms\":[]}"
                plainPath == "/api/v1/auth/state" -> "{\"ok\":true,\"initialized\":true,\"authenticated\":true,\"user\":{\"id\":\"qa\",\"username\":\"QA\"}}"
                else -> "{\"ok\":true}"
            }
            val status = pending?.status ?: 200
            val bytes = response.toByteArray(Charsets.UTF_8)
            socket.getOutputStream().apply {
                write("HTTP/1.1 $status ${if (status == 200) "OK" else "Unavailable"}\r\nContent-Type: application/json\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n".toByteArray())
                write(bytes); flush()
            }
            if (pending != null) pending.sent = true
        } catch (_: java.io.IOException) { } catch (_: InterruptedException) { }
    }
    fun detail(id: Int, title: String, resource: String? = null): String = Json.encodeToString(MikanDetail(id = id, title = title, groups = listOf(MikanGroup(11, "A 组"), MikanGroup(12, "B 组")), rssPreview = resource?.let { listOf(MikanRssPreviewItem(it)) }.orEmpty()))
    override fun close() {
        closed = true
        heldCalendar?.complete("{}")
        heldRooms?.complete("{}")
        (previews.toList() + subscriptions.toList()).forEach { it.complete("{}") }
        server.close()
        executor.shutdownNow()
    }
}

internal object CatalogFixturePlayer : PlatformPlayer {
    override fun setEventListener(listener: ((PlatformPlayerEvent) -> Unit)?) = Unit
    override suspend fun prepare(source: PlaybackSource, resumePositionSeconds: Double) = Unit
    override fun play() = Unit
    override fun pause() = Unit
    override fun seekTo(positionSeconds: Double) = Unit
    override fun setVolume(volume: Float) = Unit
    override fun setMuted(muted: Boolean) = Unit
    override fun release() = Unit
}
