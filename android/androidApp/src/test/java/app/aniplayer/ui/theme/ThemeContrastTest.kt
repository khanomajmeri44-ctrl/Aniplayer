package app.aniplayer.ui.theme

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import org.junit.Assert.assertTrue
import org.junit.Test

class ThemeContrastTest {
    @Test fun contentAccentsRemainReadableAcrossPresetsAndExtremeCustomColors() {
        val palettes = ThemePalette.entries.map { it.spec } + listOf(
            derivePaletteSpec("白", Color.White),
            derivePaletteSpec("黑", Color.Black),
            derivePaletteSpec("黄", Color.Yellow),
        )
        palettes.forEach { palette ->
            listOf(lightColors(palette), darkColors(palette)).forEach { scheme ->
                val surfaces = listOf(scheme.surface, scheme.surfaceVariant, scheme.surfaceContainerHighest)
                surfaces.forEach { surface ->
                    val a = scheme.secondary.luminance()
                    val b = surface.luminance()
                    val ratio = (maxOf(a, b) + .05f) / (minOf(a, b) + .05f)
                    assertTrue("${palette.name}: content accent contrast $ratio", ratio >= 4.5f)
                }
            }
        }
    }
}
