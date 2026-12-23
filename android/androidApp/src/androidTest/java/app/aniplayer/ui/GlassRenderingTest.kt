package app.aniplayer.ui

import android.os.Build
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.*
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import app.aniplayer.ui.theme.*
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test

class GlassRenderingTest {
    @get:Rule val compose = createComposeRule()
    private var density = 1f

    @Composable private fun Fixture(sourceX: Float = 0f, secondPanel: Boolean = false) {
        AniPlayerTheme {
            density = LocalDensity.current.density
            val source = rememberGlassSource()
            Box(Modifier.size(320.dp, 420.dp).testTag("fixture")) {
                Box(Modifier.offset(x = sourceX.dp)) {
                    Canvas(Modifier.size(320.dp, 420.dp).recordGlassSource(source, enabled = true)) {
                        drawRect(Color.Red)
                        drawRect(Color.Blue, Offset(160.dp.toPx(), 0f), Size(size.width - 160.dp.toPx(), size.height))
                    }
                }
                CompositionLocalProvider(LocalGlassSource provides source) {
                    Box(Modifier.padding(start = 48.dp, top = 80.dp)) {
                        Box(Modifier.size(220.dp, 140.dp).liquidGlass(24.dp, enabled = true))
                    }
                    if (secondPanel) {
                        Box(Modifier.padding(start = 24.dp, top = 260.dp)) {
                            Box(Modifier.size(240.dp, 110.dp).liquidGlass(36.dp, enabled = true))
                        }
                    }
                }
            }
        }
    }
    private fun assertBoundary(y: Int, x: Int = 160) {
        compose.waitForIdle()
        val image = compose.onNodeWithTag("fixture").captureToImage()
        val pixels = image.toPixelMap()
        val left = pixels[((x - 12) * density).toInt(), (y * density).toInt()]
        val right = pixels[((x + 12) * density).toInt(), (y * density).toInt()]
        val seam = pixels[(x * density).toInt(), (y * density).toInt()]
        assertTrue("Left of the screen-space boundary stays red: $left", left.red > left.blue + 0.1f)
        assertTrue("Right of the boundary stays blue: $right", right.blue > right.red + 0.1f)
        assertTrue("The captured boundary is blurred, not merely tinted: $seam", minOf(seam.red, seam.blue) > seam.green + 0.06f)
        val context = androidx.test.platform.app.InstrumentationRegistry.getInstrumentation().targetContext
        java.io.File(context.getExternalFilesDir(null), "glass-fixture-$x-$y.png").outputStream().use {
            image.asAndroidBitmap().compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it)
        }
    }
    @Test fun backdropKeepsScreenCoordinates() {
        assumeTrue(Build.VERSION.SDK_INT >= 31)
        compose.setContent { Fixture() }
        assertBoundary(150)
    }
    @Test fun sharedSourceKeepsPanelsIndependentWhenContentMoves() {
        assumeTrue(Build.VERSION.SDK_INT >= 31)
        var x by mutableFloatStateOf(0f)
        compose.setContent { Fixture(sourceX = x, secondPanel = true) }
        assertBoundary(150); assertBoundary(315)
        compose.runOnUiThread { x = 20f }
        assertBoundary(150, 180); assertBoundary(315, 180)
    }
    @Test fun densityChangesKeepSamplingAligned() {
        assumeTrue(Build.VERSION.SDK_INT >= 31)
        var testDensity by mutableFloatStateOf(2f)
        compose.setContent {
            CompositionLocalProvider(LocalDensity provides androidx.compose.ui.unit.Density(testDensity)) {
                Fixture(secondPanel = true)
            }
        }
        assertBoundary(150); assertBoundary(315)
        compose.runOnUiThread { testDensity = 3f }
        assertBoundary(150); assertBoundary(315)
    }
    @Test fun disabledGlassDoesNotRecordContent() {
        lateinit var source: GlassBackdropSource
        var enabled by mutableStateOf(false)
        compose.setContent {
            AniPlayerTheme {
                source = rememberGlassSource()
                Canvas(Modifier.size(80.dp).recordGlassSource(source, enabled)) { drawRect(Color.Red) }
            }
        }
        compose.waitForIdle()
        assertEquals(androidx.compose.ui.unit.IntSize.Zero, source.layer.size)
        if (Build.VERSION.SDK_INT >= 31) {
            compose.runOnUiThread { enabled = true }
            compose.waitForIdle()
            assertTrue(source.layer.size.width > 0)
        }
    }
}
