package app.aniplayer.ui.theme

import app.aniplayer.shared.model.UiFontEntry
import java.io.InputStream
import java.security.MessageDigest

internal const val MAX_FONT_BYTES = 40 * 1024 * 1024
val UI_FONT_ID = Regex("[A-Za-z0-9_-]{1,48}")

internal data class UiFace(val id: String, val title: String, val note: String, val path: String? = null)

internal val bundledUiFaces = listOf(
    UiFace("default", "默认字体", "经典无衬线"),
    UiFace("rounded", "圆体", "系统圆体或无衬线"),
    UiFace("fangsong", "仿宋", "系统仿宋或衬线"),
    UiFace("dengxian", "等线", "清晰均衡", "/static/fonts/Deng.ttf"),
    UiFace("yahei", "微软雅黑", "简洁舒展", "/static/fonts/msyh.ttc"),
    UiFace("childfun", "童趣体", "活泼圆润", "/static/fonts/ui/ChildFunSans.ttf"),
    UiFace("xiaolai", "小赖字体", "手写风格", "/static/fonts/ui/Xiaolai-Regular.ttf"),
    UiFace("yozai", "悠哉字体", "柔和笔画", "/static/fonts/ui/Yozai-Regular.ttf"),
).associateBy { it.id }

private val uploadName = Regex("[A-Za-z0-9_-]{1,48}\\.(ttf|otf|ttc|woff2?)", RegexOption.IGNORE_CASE)

internal fun validUploadName(name: String): Boolean = uploadName.matches(name) && name.substringBefore('.') !in bundledUiFaces

/** Treat catalog paths as data. Only a direct font under the authenticated app's own UI folder is valid. */
internal fun uploadedFace(entry: UiFontEntry): UiFace? {
    val name = entry.url.removePrefix("/static/fonts/ui/")
    if (name == entry.url || !validUploadName(name) || name.substringBefore('.') != entry.id) return null
    if (entry.size !in 0L..MAX_FONT_BYTES.toLong()) return null
    val note = if (name.substringAfterLast('.').startsWith("woff", true)) "网页字体" else "自定义上传"
    return UiFace(entry.id, entry.name.ifBlank { entry.id }, note, entry.url)
}

internal fun fontCacheKey(base: String, account: String, path: String): String =
    MessageDigest.getInstance("SHA-256").digest(listOf(base.trimEnd('/'), account, path).joinToString("\u0000").toByteArray())
        .joinToString("") { "%02x".format(it) }

/** Bound the read even when a picker omits (or lies about) the asset size. */
internal fun readFontUpload(input: InputStream, declared: Long?, limit: Int = MAX_FONT_BYTES): ByteArray {
    require(declared == null || declared == -1L || declared in 1L..limit.toLong()) { "请选择 40 MB 以内的字体" }
    val expected = declared?.takeIf { it > 0 }?.toInt()
    var bytes = ByteArray(expected ?: minOf(limit, 64 * 1024))
    var used = 0
    while (used < bytes.size) {
        val count = input.read(bytes, used, bytes.size - used)
        if (count < 0) break
        check(count > 0) { "文件读取中断" }
        used += count
        if (used == bytes.size && expected == null && used < limit) {
            bytes = bytes.copyOf(minOf(used * 2, limit))
        }
    }
    check(used > 0 && (expected == null || used == expected)) { "字体文件不完整" }
    check(input.read() == -1) { "文件大小不符或已超过 40 MB" }
    return if (used == bytes.size) bytes else bytes.copyOf(used)
}
