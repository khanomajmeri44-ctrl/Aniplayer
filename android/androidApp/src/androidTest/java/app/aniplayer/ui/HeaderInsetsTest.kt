package app.aniplayer.ui

import android.graphics.Rect
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material3.Text
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.DeviceConfigurationOverride
import androidx.compose.ui.test.WindowInsets
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.core.graphics.Insets
import androidx.core.view.DisplayCutoutCompat
import androidx.core.view.WindowInsetsCompat
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.ui.theme.AniPlayerTheme
import app.aniplayer.ui.theme.GlassPage
import app.aniplayer.ui.theme.ThemeState
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

/** The cutout and status bar may change independently as a player exits fullscreen. */
class HeaderInsetsTest {
    @get:Rule val compose = createComposeRule()

    private fun checkHeader(glass: Boolean, bar: Int, cutout: Int, left: Int) {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val prefs = ThemePreferenceSnapshot(context)
        val previous = ThemeState.liquidGlass
        val top = maxOf(bar, cutout)
        try {
            ThemeState.setLiquidGlass(glass, context)
            val insets = WindowInsetsCompat.Builder()
                .setInsets(WindowInsetsCompat.Type.statusBars(), Insets.of(0, bar, 0, 0))
                .setDisplayCutout(DisplayCutoutCompat(Rect(left, cutout, 0, 0), emptyList()))
                .setInsets(WindowInsetsCompat.Type.displayCutout(), Insets.of(left, cutout, 0, 0))
                .build()
            // Recreating the override during a remeasure can re-dispatch the same insets continuously.
            val config = DeviceConfigurationOverride.WindowInsets(insets)
            compose.setContent {
                DeviceConfigurationOverride(config) {
                    AniPlayerTheme {
                        GlassPage(header = {
                            // Real headers and Material top bars may also consume status bars.
                            Box(Modifier.fillMaxWidth().statusBarsPadding()) {
                                Text("Header", Modifier.testTag("top-content"))
                            }
                        }) {}
                    }
                }
            }
            val bounds = compose.onNodeWithTag("top-content").fetchSemanticsNode().boundsInRoot
            assertEquals("top union, consumed once", top.toFloat(), bounds.top, 1f)
            assertEquals("horizontal cutout", left.toFloat(), bounds.left, 1f)
        } finally {
            ThemeState.setLiquidGlass(previous, context)
            prefs.restore()
        }
    }

    @Test fun glassDuringStatusBarTransition() = checkHeader(true, 0, 130, 0)
    @Test fun nonGlassHeaderWithTallCutout() = checkHeader(false, 62, 124, 0)
    @Test fun sideCutoutWithNormalBar() = checkHeader(true, 81, 0, 45)
    @Test fun barLargerThanCutoutIsNotDoubleCounted() = checkHeader(false, 97, 56, 0)
}
