package app.aniplayer.ui

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Shader
import org.json.JSONArray
import org.json.JSONObject
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.Executors

/** Entirely local test data. No production sessions, remote images or mutating endpoints. */
internal class GlassFixtureServer : AutoCloseable {
    private val server = ServerSocket(0, 20, java.net.InetAddress.getByName("127.0.0.1"))
    private val executor = Executors.newCachedThreadPool()
    @Volatile private var closed = false
    @Volatile var failDiscover = false
    @Volatile var isAdmin = false
    @Volatile var boundBangumi = false
    val actions = java.util.concurrent.CopyOnWriteArrayList<String>()
    val url = "http://127.0.0.1:${server.localPort}/"
    private fun obj(vararg values: Pair<String, Any?>) = JSONObject().apply { values.forEach { put(it.first, it.second) } }
    private fun array(count: Int, item: (Int) -> Any) = JSONArray().apply { repeat(count) { put(item(it)) } }
    private val covers = (0..5).map { index ->
        val bitmap = Bitmap.createBitmap(480, 640, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        val hues = intArrayOf(0xff406ca6.toInt(), 0xff986184.toInt(), 0xff318e88.toInt(), 0xff8365ad.toInt(), 0xffa57642.toInt(), 0xff478995.toInt())
        paint.shader = LinearGradient(0f, 0f, 480f, 640f, hues[index], 0xff182e48.toInt(), Shader.TileMode.CLAMP)
        canvas.drawPaint(paint)
        paint.shader = null; paint.color = 0x55ffffff; canvas.drawCircle(340f, 160f, 150f, paint)
        paint.color = Color.WHITE; paint.textSize = 48f; canvas.drawText("ANIPLAYER", 28f, 540f, paint)
        paint.textSize = 28f; canvas.drawText("GLASS STUDY / 0${index + 1}", 30f, 590f, paint)
        java.io.ByteArrayOutputStream().use { stream ->
            bitmap.compress(Bitmap.CompressFormat.PNG, 100, stream); bitmap.recycle(); stream.toByteArray()
        }
    }
    init {
        executor.execute {
            while (!closed) {
                val socket = try { server.accept() } catch (_: java.io.IOException) { break }
                executor.execute { handle(socket) }
            }
        }
    }
    private fun handle(socket: Socket) = socket.use {
        try {
            socket.soTimeout = 3000
            val reader = socket.getInputStream().bufferedReader()
            val request = reader.readLine() ?: return@use
            val path = request.split(" ").getOrNull(1)?.substringBefore('?').orEmpty()
            var length = 0
            while (true) {
                val line = reader.readLine() ?: break
                if (line.isEmpty()) break
                if (line.startsWith("Content-Length:", ignoreCase = true)) length = line.substringAfter(':').trim().toInt()
            }
            val requestBody = CharArray(length)
            var read = 0
            while (read < length) {
                val count = reader.read(requestBody, read, length - read)
                if (count < 0) break
                read += count
            }
            if (path == "/api/v1/jobs/action") actions += String(requestBody, 0, read)
            val bytes: ByteArray
            val type: String
            val status: Int
            if (path.startsWith("/cover/")) {
                bytes = covers[(path.substringAfterLast('/').toIntOrNull() ?: 0) % covers.size]
                type = "image/png"; status = 200
            } else {
                val body = when {
                    path == "/api/v1/auth/state" -> obj("ok" to true, "authenticated" to true, "initialized" to true,
                        "user" to obj("id" to "qa", "username" to "玻璃体验", "is_admin" to isAdmin, "permissions" to JSONArray(listOf("agent.use"))))
                    path == "/api/v1/catalog" -> obj("items" to array(24) { i ->
                        obj("id" to i + 1, "title" to "测试番剧 ${i + 1}", "status" to "complete",
                            "cover" to "${url}cover/${i % 6}", "summary" to obj("expected_count" to 12, "landed_count" to 12))
                    })
                    path.endsWith("/episodes") -> obj("items" to array(12) { i ->
                        obj("episode" to i + 1, "name" to "第 ${i + 1} 集", "status" to "complete", "playable" to true)
                    })
                    path == "/api/v1/jobs" -> obj("jobs" to array(12) { i -> obj("id" to "$i", "title" to "缓存番剧 ${i + 1}",
                        "status" to when (i) { 1 -> "waiting_input"; 2 -> "failed"; 3 -> "succeeded"; else -> "running" },
                        "percent" to (i + 1) * 7, "message" to if (i == 2) "测试任务失败，可查看说明后重试读取" else "后台处理中", "cancelable" to (i != 3)) })
                    path == "/api/v1/jobs/action" -> obj("ok" to true)
                    path.startsWith("/api/mikan/") && failDiscover -> null
                    path.startsWith("/api/mikan/") -> obj("items" to array(24) { i -> obj("id" to i + 1, "title" to "新番推荐 ${i + 1}", "image" to "${url}cover/${i % 6}") })
                    path == "/api/v1/agent/threads" -> obj("threads" to array(36) { i -> obj("id" to "qa-$i", "title" to "历史记录 $i", "message_count" to 40) })
                    path.startsWith("/api/v1/agent/threads/") -> obj("thread" to obj("id" to "qa-0", "title" to "历史记录 0"),
                        "messages" to array(40) { i -> obj("id" to "m$i", "thread_id" to "qa-0", "role" to if (i % 2 == 0) "user" else "assistant",
                            "content" to "第 $i 条消息：**玻璃主题体验**\n\n清晰的文字与柔和的背景层次。保持可读性，滚动内容可从操作层下方经过。") })
                    path == "/api/v1/agent/runs" -> obj("runs" to JSONArray())
                    path == "/api/v1/watch-progress" -> obj("items" to JSONObject().apply {
                        repeat(3) { i -> put("${i + 1}:$i", obj("bangumi_id" to i + 1, "episode" to i + 2,
                            "file" to i, "position" to (210 + i * 160), "duration" to 1430, "updated_at" to (1000 - i))) }
                    })
                    path == "/api/v1/watch-rooms" -> obj("rooms" to JSONArray())
                    path == "/api/v1/preferences" -> obj("ok" to true, "preferences" to JSONObject())
                    path == "/api/v1/ui/fonts" -> obj("ok" to true, "fonts" to JSONArray())
                    path == "/api/v1/bgm/session" -> obj("ok" to true, "bound" to boundBangumi, "nickname" to "清风", "avatar" to "")
                    path == "/api/v1/account/email" -> obj("ok" to true, "email" to "", "push_enabled" to false)
                    path == "/api/v1/push/status" -> obj("ok" to true, "server_ready" to false)
                    else -> null
                }
                status = if (body == null) 404 else 200
                bytes = (body ?: obj("ok" to false, "error" to "Fixture endpoint unavailable")).toString().toByteArray()
                type = "application/json"
            }
            val output = socket.getOutputStream()
            output.write("HTTP/1.1 $status ${if (status == 200) "OK" else "Not Found"}\r\nContent-Type: $type\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n".toByteArray())
            output.write(bytes); output.flush()
        } catch (_: java.io.IOException) { }
    }
    override fun close() { closed = true; server.close(); executor.shutdownNow() }
}
