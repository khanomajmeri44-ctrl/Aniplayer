package app.aniplayer.ui

import android.content.Context
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.ui.theme.ThemeState
import app.aniplayer.ui.theme.derivePaletteSpec
import androidx.compose.ui.graphics.Color
import org.junit.Assert.assertEquals
import org.junit.Test

class ThemePreferencesTest {
    @Test fun customPaletteStartupAlsoRestoresUiFontScale() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val prefs = context.getSharedPreferences("theme_palette", Context.MODE_PRIVATE)
        val previous = prefs.all.toMap()
        val oldPalette = ThemeState.palette
        val oldScale = ThemeState.uiFontScale
        val oldFont = ThemeState.uiFontId
        try {
            ThemeState.applyCustom(derivePaletteSpec("本地自定义主题", Color(0xff187f8b)), context)
            ThemeState.applyUiFontScale(context, 0.85f)
            prefs.edit().putFloat("ui_font_scale", 1.3f).putString("ui_font", "default").commit()
            ThemeState.init(context)
            assertEquals(1.3f, ThemeState.uiFontScale, 0.001f)
            assertEquals("default", ThemeState.uiFontId)
        } finally {
            ThemeState.applyCustom(oldPalette, context)
            ThemeState.applyUiFont(context, oldFont, null)
            ThemeState.applyUiFontScale(context, oldScale)
            prefs.edit().clear().apply {
                previous.forEach { (key, value) -> when (value) {
                    is String -> putString(key, value)
                    is Boolean -> putBoolean(key, value)
                    is Int -> putInt(key, value)
                    is Long -> putLong(key, value)
                    is Float -> putFloat(key, value)
                } }
            }.commit()
        }
    }
}
