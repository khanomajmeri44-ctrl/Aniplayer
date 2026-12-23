package app.aniplayer.platform

import app.aniplayer.shared.model.AppRelease
import java.io.File
import java.security.MessageDigest

/** A cached copy and an incoming package must match the same channel record. */
internal fun AppRelease.verifyApkBytes(file: File) {
    check(sha256.isNotBlank()) { "更新通道未提供安装包校验值" }
    check(size >= 0 && file.isFile && file.length() > 0 && (size == 0L || size == file.length())) {
        "安装包大小不匹配"
    }
    val digest = MessageDigest.getInstance("SHA-256")
    file.inputStream().buffered().use { input ->
        val buffer = ByteArray(128 * 1024)
        while (true) {
            val count = input.read(buffer)
            if (count < 0) break
            digest.update(buffer, 0, count)
        }
    }
    val actual = digest.digest().joinToString("") { "%02x".format(it) }
    check(actual.equals(sha256, ignoreCase = true)) { "安装包校验失败" }
}

internal fun AppRelease.verifyIdentity(expectedPackage: String, actualPackage: String?, actualVersion: String?) {
    val expectedVersion = if (variant == "debug") "$version-debug" else version
    check(actualPackage == expectedPackage && actualVersion == expectedVersion) { "安装包与更新通道的应用或版本不匹配" }
}
