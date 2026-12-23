package app.aniplayer.ui

import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.junit4.v2.createComposeRule
import app.aniplayer.shared.model.DanmakuComment
import app.aniplayer.shared.model.DanmakuSettings
import java.util.concurrent.atomic.AtomicInteger
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

/** Drawing observability on a local fixture, never a production/startup measurement. */
class DanmakuDrawReadinessTest {
    @get:Rule val compose = createComposeRule()
    @Test fun callbackRequiresAnActuallyDrawnComment() {
        val draws = AtomicInteger()
        compose.setContent {
            DanmakuOverlay(listOf(DanmakuComment(time = 0.0, mode = "top", text = "绘制测试")),
                0.0, false, 1f, true, DanmakuSettings(), Modifier.fillMaxSize(),
                onCommentDrawn = { draws.incrementAndGet() })
        }
        compose.waitUntil(5000) { draws.get() > 0 }
    }
    @Test fun futureCommentDoesNotEmitVisibleMarker() {
        val draws = AtomicInteger()
        compose.setContent {
            DanmakuOverlay(listOf(DanmakuComment(time = 60.0, mode = "top", text = "未来")),
                0.0, false, 1f, true, DanmakuSettings(), Modifier.fillMaxSize(),
                onCommentDrawn = { draws.incrementAndGet() })
        }
        compose.waitForIdle()
        assertEquals(0, draws.get())
    }
    @Test fun disabledCommentKindsDoNotEmitVisibleMarker() {
        val draws = AtomicInteger()
        compose.setContent {
            DanmakuOverlay(listOf(DanmakuComment(time = 0.0, mode = "top", text = "已隐藏")),
                0.0, false, 1f, true, DanmakuSettings(showFixed = false, showScrolling = false), Modifier.fillMaxSize(),
                onCommentDrawn = { draws.incrementAndGet() })
        }
        compose.waitForIdle()
        assertEquals(0, draws.get())
    }
}
