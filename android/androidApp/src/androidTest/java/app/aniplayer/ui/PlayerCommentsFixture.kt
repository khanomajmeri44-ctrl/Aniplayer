package app.aniplayer.ui

import android.graphics.Bitmap
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.playback.PlatformPlayer
import app.aniplayer.shared.playback.PlatformPlayerEvent
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.Collections
import java.util.concurrent.Executors

/** Loopback-only Bangumi proxy fixture. Mutation records never leave the test process. */
internal class PlayerCommentsFixture : AutoCloseable {
    private val server = ServerSocket(0, 20, InetAddress.getByName("127.0.0.1"))
    private val executor = Executors.newCachedThreadPool { task -> Thread(task, "player-comments-fixture").apply { isDaemon = true } }
    private var closed = false
    @Volatile var owner = "qa"
    @Volatile var failSession = false
    @Volatile var failMutation = false
    @Volatile var verified = true
    @Volatile var bound = true
    val owners = Collections.synchronizedList(mutableListOf<String>())
    val mutations = Collections.synchronizedList(mutableListOf<String>())
    @Volatile var failComments = false
    val posted = Collections.synchronizedList(mutableListOf<Pair<Int, String>>())
    val deleted = Collections.synchronizedList(mutableListOf<Pair<Int, Long>>())
    val requestedEpisodes = Collections.synchronizedList(mutableListOf<Int>())
    val url = "http://127.0.0.1:${server.localPort}/"
    private val image = java.io.ByteArrayOutputStream().use { output ->
        val bitmap = Bitmap.createBitmap(120, 80, Bitmap.Config.ARGB_8888)
        bitmap.eraseColor(android.graphics.Color.rgb(120, 184, 219))
        bitmap.compress(Bitmap.CompressFormat.PNG, 100, output)
        bitmap.recycle()
        output.toByteArray()
    }

    init {
        executor.execute {
            while (!closed) {
                val socket = try { server.accept() } catch (_: Exception) { break }
                if (closed) {
                    runCatching { socket.close() }
                    break
                }
                try {
                    executor.execute { handle(socket) }
                } catch (_: java.util.concurrent.RejectedExecutionException) {
                    // close() shuts the pool down while an accepted socket is being submitted.
                    runCatching { socket.close() }
                }
            }
        }
    }

    private fun readLine(input: BufferedInputStream): String = buildString {
        while (true) { val value = input.read(); if (value < 0 || value == 10) break; if (value != 13) append(value.toChar()) }
    }

    private fun handle(socket: Socket) = socket.use {
        try {
            socket.soTimeout = 5000
            val input = BufferedInputStream(socket.getInputStream())
            val request = readLine(input).split(' ')
            val method = request.firstOrNull().orEmpty()
            val path = request.getOrNull(1)?.substringBefore('?').orEmpty()
            var length = 0
            var expected = ""
            while (true) {
                val line = readLine(input)
                if (line.isEmpty()) break
                if (line.startsWith("Content-Length:", true)) length = line.substringAfter(':').trim().toInt()
                if (line.startsWith("X-Expected-User-Id:", true)) expected = line.substringAfter(':').trim()
            }
            val body = if (length > 0) input.readNBytes(length).toString(Charsets.UTF_8) else ""
            val episode = Regex("/api/v1/bgm/ep/(\\d+)/comments").find(path)?.groupValues?.get(1)?.toInt()
            val session = path == "/api/v1/bgm/session"
            val scoped = session || episode != null || (path.startsWith("/api/v1/bgm/subject/") && path.endsWith("/rate"))
            if (scoped) owners.add(expected)
            val mismatch = scoped && expected != owner
            val unavailable = session && (failSession || (method != "GET" && failMutation))
            val response = when {
                mismatch || unavailable -> JSONObject().put("ok", false)
                path == "/api/v1/auth/state" -> JSONObject().put("ok", true).put("authenticated", true).put("initialized", true).put("user", JSONObject().put("id", owner).put("username", "本地测试").put("permissions", JSONArray()))
                session -> {
                    if (method != "GET") {
                        mutations.add(method)
                        bound = method == "POST"
                    }
                    JSONObject().put("ok", true).put("bound", bound).apply {
                        if (bound) put("nickname", "viewer-$owner")
                        if (method == "POST") put("verified", verified)
                    }
                }
                path == "/api/v1/bgm/episodes" -> JSONObject().put("data", JSONArray().put(JSONObject().put("id", 211).put("type", 0).put("ep", 21)).put(JSONObject().put("id", 221).put("type", 0).put("ep", 22)))
                episode != null && method == "POST" && path.endsWith("/delete") -> {
                    deleted.add(episode to path.substringBefore("/delete").substringAfterLast('/').toLong())
                    JSONObject().put("ok", true)
                }
                episode != null && method == "POST" -> { posted.add(episode to JSONObject(body).getString("content")); JSONObject().put("ok", true) }
                episode != null -> {
                    requestedEpisodes.add(episode)
                    JSONObject().put("ok", true).put("html", html(episode)).put("erasable", JSONArray(listOf(3)))
                }
                path == "/api/v1/watch-rooms" -> JSONObject().put("rooms", JSONArray())
                else -> JSONObject().put("ok", true)
            }
            val isImage = path.startsWith("/comment-image") || path.startsWith("/img/")
            val bytes = if (isImage) image else response.toString().toByteArray()
            val status = when {
                mismatch -> 409
                unavailable || (failComments && episode != null && method == "GET") -> 503
                else -> 200
            }
            socket.getOutputStream().apply {
                write("HTTP/1.1 $status ${if (status == 200) "OK" else "Unavailable"}\r\nContent-Type: ${if (isImage) "image/png" else "application/json"}\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n".toByteArray())
                write(bytes); flush()
            }
        } catch (_: java.io.IOException) { }
    }

    private fun html(episode: Int): String = (1..3).joinToString("") { id ->
        val name = listOf("纸飞机", "夜航", "我的昵称")[id - 1]
        val text = if (episode == 221) "新集评论 $id" else when (id) {
            1 -> "窗边的夜景好舒服，这一集的氛围很喜欢。"
            2 -> "<div class=\"quote\"><q>回复 纸飞机：这一集的氛围很喜欢。</q></div>配乐和停顿也刚刚好，适合慢慢看。"
            else -> "<b>完整的富文本</b> @纸飞机 <img src=\"${url}img/smiles/bgm/20.png\" alt=\"(bgm20)\"/><br/><img src=\"${url}comment-image\"/>"
        }
        """<div id="post_$id" class="row row_reply"><a class="avatar"><span style="background-image:url('${url}comment-image')"></span></a><strong><a href="/user/test$id">$name</a></strong><small><a class="floor-anchor">#$id</a> - 今天 20:36</small><div class="message clearit">$text</div><div class="likes_grid"></div></div>"""
    }

    override fun close() { closed = true; server.close(); executor.shutdownNow() }
}

/** These tests render comment/controls components and never ask a decoder to play media. */
internal class CommentsFixturePlayer : PlatformPlayer {
    override fun setEventListener(listener: ((PlatformPlayerEvent) -> Unit)?) = Unit
    override suspend fun prepare(source: PlaybackSource, resumePositionSeconds: Double) = Unit
    override fun play() = Unit
    override fun pause() = Unit
    override fun seekTo(positionSeconds: Double) = Unit
    override fun setVolume(volume: Float) = Unit
    override fun setMuted(muted: Boolean) = Unit
    override fun release() = Unit
}
