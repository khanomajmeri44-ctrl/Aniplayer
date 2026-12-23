package app.aniplayer.platform

import android.content.Context
import app.aniplayer.shared.cache.DiskCache
import java.io.File
import java.security.MessageDigest

/** 基于 filesDir 的响应缓存；文件名为 key 的 MD5，避免非法字符与路径穿越。 */
class AndroidDiskCache(context: Context) : DiskCache {
    private val dir = File(context.applicationContext.filesDir, "response-cache").apply { mkdirs() }

    private fun fileFor(key: String): File {
        val digest = MessageDigest.getInstance("MD5").digest(key.toByteArray())
        val name = digest.joinToString("") { "%02x".format(it) }
        return File(dir, name)
    }

    override fun get(key: String): String? =
        fileFor(key).takeIf { it.isFile }?.runCatching { readText() }?.getOrNull()

    override fun put(key: String, value: String) {
        runCatching { fileFor(key).writeText(value) }
    }

    override fun remove(key: String) {
        runCatching { fileFor(key).delete() }
    }

    override fun clear() {
        runCatching { dir.listFiles()?.forEach { it.delete() } }
    }
}
