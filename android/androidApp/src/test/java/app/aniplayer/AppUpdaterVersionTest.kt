package app.aniplayer

import app.aniplayer.platform.isNewerVersion
import app.aniplayer.platform.parseVersionParts
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AppUpdaterVersionTest {
    @Test
    fun parsesVersionWithBuildSuffixes() {
        assertEquals(listOf(0, 4, 0), parseVersionParts("0.4.0"))
        assertEquals(listOf(0, 4, 0), parseVersionParts("0.4.0-debug"))
        assertEquals(listOf(1, 10, 2), parseVersionParts("1.10.2"))
        assertNull(parseVersionParts("abc"))
        assertNull(parseVersionParts(""))
        assertNull(parseVersionParts("1.2.x"))
        assertNull(parseVersionParts("9.2147483648.0"))
        assertFalse(isNewerVersion("9999999999999999.0", "1.0.0"))
    }

    @Test
    fun detectsStrictlyNewerVersions() {
        assertTrue(isNewerVersion("0.4.1", "0.4.0"))
        assertTrue(isNewerVersion("0.5.0", "0.4.9"))
        assertTrue(isNewerVersion("1.0.0", "0.99.99"))
        assertTrue(isNewerVersion("0.5.0-debug", "0.4.0"))
        // 补零位比较：0.4 与 0.4.0 视为相同版本。
        assertFalse(isNewerVersion("0.4", "0.4.0"))
        assertFalse(isNewerVersion("0.4.0", "0.4.0"))
        assertFalse(isNewerVersion("0.3.9", "0.4.0"))
        assertFalse(isNewerVersion("garbage", "0.4.0"))
    }
}
