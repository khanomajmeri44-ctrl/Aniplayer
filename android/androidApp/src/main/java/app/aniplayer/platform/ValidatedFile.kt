package app.aniplayer.platform

import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING

/**
 * Each attempt owns one sibling file. The writer must close it and validate its
 * contents before returning. A failure or cancellation never removes the previous file.
 */
internal inline fun publishValidatedFile(target: File, writeAndVerify: (File) -> Unit) {
    val directory = requireNotNull(target.absoluteFile.parentFile)
    directory.mkdirs()
    val staged = File.createTempFile(".incoming-", if (target.extension == "apk") ".apk" else ".part", directory)
    try {
        writeAndVerify(staged)
        if (!staged.isFile || staged.length() == 0L) throw IOException("文件内容为空")
        Files.move(staged.toPath(), target.toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
    } finally {
        staged.delete()
    }
}
