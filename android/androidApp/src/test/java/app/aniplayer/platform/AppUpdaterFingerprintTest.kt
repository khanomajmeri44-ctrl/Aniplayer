package app.aniplayer.platform

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

/** MOB-S1(2026-11-30 审查): 签名比对指纹必须是密码学摘要, 不接受 32 位 hashCode 碰撞空间。 */
class AppUpdaterFingerprintTest {
    @Test
    fun `fingerprint matches sha256 known vector for empty input`() {
        val empty = ByteArray(0)
        assertEquals("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", empty.sha256Fingerprint())
    }

    @Test
    fun `fingerprint is deterministic and distinguishes near-identical certificates`() {
        val a = ByteArray(257) { (it % 251).toByte() }
        val b = a.copyOf().also { it[256] = (it[256] + 1).toByte() }
        assertEquals(a.sha256Fingerprint(), a.sha256Fingerprint())
        assertNotEquals(a.sha256Fingerprint(), b.sha256Fingerprint())
        assertEquals(64, a.sha256Fingerprint().length)
    }
}
