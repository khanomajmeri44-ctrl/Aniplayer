package app.aniplayer.platform

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ImmersiveModeTest {

    @Test
    fun playerActiveAlwaysUsesWhiteStatusBarIconsOnPureBlackTopArea() {
        assertFalse(shouldUseLightStatusBars(isDarkTheme = false, playerActive = true))
        assertFalse(shouldUseLightStatusBars(isDarkTheme = true, playerActive = true))
    }

    @Test
    fun nonPlayerPagesFollowThemeBrightness() {
        assertTrue(shouldUseLightStatusBars(isDarkTheme = false, playerActive = false))
        assertFalse(shouldUseLightStatusBars(isDarkTheme = true, playerActive = false))
    }
}
