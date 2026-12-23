package app.aniplayer.platform

import app.aniplayer.shared.model.AppRelease
import java.io.File
import java.io.IOException
import kotlinx.coroutines.CancellationException
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class ValidatedFileTest {
    @get:Rule val folder = TemporaryFolder()

    @Test fun incompleteReplacementsCannotEraseLastGoodFile() {
        for (name in listOf("splash", "theme_blue", "app.apk")) {
            val target = File(folder.newFolder(), name)
            target.writeText("previous")
            for (error in listOf(IOException("source"), IllegalStateException("verify"), CancellationException())) {
                assertThrows(error.javaClass) {
                    publishValidatedFile(target) {
                        it.writeText("incomplete")
                        throw error
                    }
                }
                assertEquals("previous", target.readText())
                assertEquals(listOf(name), target.parentFile!!.list()!!.toList())
            }
            assertThrows(IOException::class.java) { publishValidatedFile(target) {} }
            assertEquals("previous", target.readText())
            publishValidatedFile(target) { it.writeText("complete") }
            assertEquals("complete", target.readText())
            assertEquals(listOf(name), target.parentFile!!.list()!!.toList())
        }
    }

    @Test fun concurrentWritersDoNotShareTempsOrRemoveEachOthersResults() {
        val target = File(folder.root, "poster")
        assertThrows(IOException::class.java) {
            publishValidatedFile(target) { first ->
                first.writeText("aborted")
                publishValidatedFile(target) { second ->
                    assertTrue(second != first)
                    second.writeText("success")
                }
                throw IOException("cancel")
            }
        }
        assertEquals("success", target.readText())
        assertEquals(listOf("poster"), folder.root.list()!!.toList())
    }

    @Test fun bothCachedAndStagedPackagesMustMatchChannel() {
        val file = folder.newFile("package.apk")
        val bytes = ByteArray(400_000) { it.toByte() }
        val release = AppRelease(version = "2.1.0", size = bytes.size.toLong(), sha256 = bytes.sha256Fingerprint())
        publishValidatedFile(file) {
            it.writeBytes(bytes)
            release.verifyApkBytes(it)
        }
        release.copy(sha256 = release.sha256.uppercase()).verifyApkBytes(file)
        release.copy(size = 0L).verifyApkBytes(file)
        for (incorrect in listOf(release.copy(size = 1), release.copy(sha256 = ""), release.copy(sha256 = "a".repeat(64)))) {
            assertThrows(IllegalStateException::class.java) { incorrect.verifyApkBytes(file) }
        }
        assertThrows(IllegalStateException::class.java) {
            publishValidatedFile(file) {
                it.writeBytes(bytes.reversedArray())
                release.verifyApkBytes(it)
            }
        }
        assertArrayEquals(bytes, file.readBytes())
        release.verifyIdentity("app", "app", "2.1.0")
        release.copy(variant = "debug").verifyIdentity("app.debug", "app.debug", "2.1.0-debug")
        for ((pkg, version) in listOf("other" to "2.1.0", "app" to "1.0.0", "app" to "2.1.0-debug", "app" to null)) {
            assertThrows(IllegalStateException::class.java) { release.verifyIdentity("app", pkg, version) }
        }
    }
}
