package app.aniplayer.ui

import android.content.res.Configuration
import android.graphics.Bitmap
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.ui.theme.*
import org.junit.*
import java.io.File

/** Local login form: rendered evidence without contacting any server. */
class AndroidRedesignVisualTest {
    @get:Rule val compose = createComposeRule()
    private val context = InstrumentationRegistry.getInstrumentation().targetContext
    private val oldPalette = ThemeState.palette
    private val oldCustom = context.getSharedPreferences("theme_palette", android.content.Context.MODE_PRIVATE).contains("custom_colors")
    private val oldScale = ThemeState.uiFontScale
    private val oldPreferences = ThemePreferenceSnapshot(context)
    @After fun cleanup() {
        run {
            val preset = ThemePalette.entries.firstOrNull { it.spec == oldPalette }
            if (!oldCustom && preset != null) ThemeState.select(preset, context) else ThemeState.applyCustom(oldPalette, context)
        }
        ThemeState.applyUiFontScale(context, oldScale)
        oldPreferences.restore()
    }
    private fun render(name: String, dark: Boolean = false, enlarged: Boolean = false) {
        ThemeState.select(ThemePalette.BLUE, context)
        if (enlarged) ThemeState.applyUiFontScale(context, 1.3f)
        compose.setContent {
            val config = Configuration(LocalConfiguration.current).apply {
                uiMode = (uiMode and Configuration.UI_MODE_NIGHT_MASK.inv()) or
                    if (dark) Configuration.UI_MODE_NIGHT_YES else Configuration.UI_MODE_NIGHT_NO
            }
            CompositionLocalProvider(LocalConfiguration provides config) {
                AniPlayerTheme {
                    LoginScreen(false, "http://127.0.0.1/", "", null,
                        onSubmit = { _, _, _, _ -> }, onQrLogin = {}, onEmailCode = { _, _ -> }, onEmailLogin = { _, _, _ -> })
                }
            }
        }
        compose.onNodeWithTag("login-submit").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("通过其他设备扫码登录").performScrollTo().assertIsDisplayed()
        compose.onNodeWithTag("login-server").performScrollTo().assertIsDisplayed()
        capture(name)
    }
    private fun capture(name: String) {
        compose.waitForIdle()
        val bitmap = InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot()
        val directory = File(context.getExternalFilesDir(null), "android-redesign").apply { mkdirs() }
        File(directory, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        bitmap.recycle()
    }
    @Test fun loginLight() = render("login-light")
    @Test fun loginDark() = render("login-dark", dark = true)
    @Test fun loginEnlargedAndKeyboard() {
        render("login-enlarged", enlarged = true)
        compose.onNodeWithTag("login-username").performClick().performTextInput("大字号输入")
        compose.onNodeWithTag("login-submit").performScrollTo().assertIsDisplayed()
        capture("login-enlarged-keyboard")
    }
}
