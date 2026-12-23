package app.aniplayer.ui.theme

import android.content.Context
import android.graphics.Typeface
import app.aniplayer.shared.platform.AndroidSecureCookieStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.time.Duration

/** Only files accepted by Android's font decoder become cached UI faces.
 * All callers supply the normalized client base and a catalog-validated relative path.
 */
internal class UiFontCache(context: Context) {
    private val directory = File(context.cacheDir, "ui-fonts-v2")
    private val writer = Mutex()
    private val http = OkHttpClient.Builder()
        .cookieJar(AndroidSecureCookieStore(context.applicationContext))
        .followRedirects(false)
        .followSslRedirects(false)
        .connectTimeout(Duration.ofSeconds(10))
        .readTimeout(Duration.ofSeconds(30))
        .callTimeout(Duration.ofMinutes(3))
        .build()

    private fun parse(file: File): Typeface? = runCatching {
        if (!file.isFile || file.length() !in 12L..MAX_FONT_BYTES.toLong()) null
        else Typeface.Builder(file).build()
    }.getOrNull()

    suspend fun load(base: String, owner: String, face: UiFace): Typeface = withContext(Dispatchers.IO) {
        val path = requireNotNull(face.path)
        require(owner.isNotBlank() && (bundledUiFaces[face.id]?.path == path ||
            (path.startsWith("/static/fonts/ui/") && validUploadName(path.removePrefix("/static/fonts/ui/")) &&
                path.substringAfterLast('/').substringBefore('.') == face.id)))
        val key = fontCacheKey(base, owner, path)
        val file = File(directory, "$key.font")
        val tag = File(directory, "$key.tag")
        val address = base.trimEnd('/') + path
        val initialTag = writer.withLock {
            if (file.isFile && tag.isFile && tag.length() in 1L..160L) {
                tag.readText().takeIf { it.matches(Regex("\"[a-fA-F0-9]{16,128}\"")) }
            } else null
        }
        for (attempt in 0..1) {
            ensureActive()
            val expected = initialTag.takeIf { attempt == 0 }
            val request = Request.Builder().url(address).apply {
                if (expected != null) header("If-None-Match", expected)
            }.build()
            val call = http.newCall(request)
            val loaded = call.execute().use { response ->
                ensureActive()
                if (response.code == 304 && expected != null) {
                    return@use writer.withLock {
                        if (tag.isFile && tag.readText() == expected) parse(file) else null
                    }
                }
                check(response.code == 200) { "字体请求失败（" + response.code + "）" }
                val body = checkNotNull(response.body)
                val length = body.contentLength()
                check(length == -1L || length in 12L..MAX_FONT_BYTES.toLong())
                check(directory.isDirectory || directory.mkdirs() || directory.isDirectory)
                val temp = File.createTempFile(key, ".part", directory)
                try {
                    body.byteStream().use { input ->
                        temp.outputStream().use { out ->
                            val buffer = ByteArray(64 * 1024)
                            var count = 0
                            while (true) {
                                ensureActive()
                                val read = input.read(buffer)
                                if (read < 0) break
                                count += read
                                check(read > 0 && count <= MAX_FONT_BYTES)
                                out.write(buffer, 0, read)
                            }
                            check(length < 0 || count.toLong() == length)
                        }
                    }
                    ensureActive()
                    val result = checkNotNull(parse(temp)) { "此设备无法读取该字体" }
                    writer.withLock {
                        ensureActive()
                        // Remove the old validator before publishing. Interruption
                        // between these steps can only cause a fresh download.
                        check(!tag.exists() || tag.delete())
                        check(temp.renameTo(file))
                        response.header("ETag")?.takeIf { it.length <= 160 }?.let { tag.writeText(it) }
                    }
                    result
                } finally {
                    temp.delete()
                }
            }
            if (loaded != null) return@withContext loaded
        }
        error("字体缓存读取失败")
    }
}
