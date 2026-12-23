package app.aniplayer.ui

import android.view.KeyEvent
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.ui.screens.player.PlayerAdaptiveSheetHost
import app.aniplayer.ui.screens.player.SheetPanel
import app.aniplayer.ui.theme.AniPlayerTheme
import app.aniplayer.ui.theme.LocalAdaptiveLayout
import app.aniplayer.ui.theme.resolveAdaptiveLayoutSpec
import org.junit.Rule
import org.junit.Test

class PlayerTvDrawerTest {
    @get:Rule val compose = createComposeRule()

    @Test
    fun drawerTakesRemoteFocusAndClosesWithEscape() {
        var sheet by mutableStateOf(SheetPanel.NONE)
        val tv = resolveAdaptiveLayoutSpec(widthDp = 960, heightDp = 540)
        compose.setContent {
            AniPlayerTheme {
                CompositionLocalProvider(LocalAdaptiveLayout provides tv) {
                    Box(Modifier.fillMaxSize()) {
                        Button(onClick = { sheet = SheetPanel.EPISODES }) { Text("打开剧集") }
                    }
                    PlayerAdaptiveSheetHost(sheet, isLandscape = true, onDismiss = { sheet = SheetPanel.NONE }) {
                        Button(onClick = {}) { Text("测试剧集") }
                    }
                }
            }
        }

        val instrumentation = InstrumentationRegistry.getInstrumentation()
        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_DPAD_DOWN)
        val openButton = compose.onNodeWithText("打开剧集")
        openButton.performSemanticsAction(SemanticsActions.RequestFocus)
        openButton.assertIsFocused()
        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_DPAD_CENTER)
        compose.onNodeWithContentDescription("关闭播放面板").assertIsFocused()
        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_DPAD_DOWN)
        compose.onNodeWithText("测试剧集").assertIsFocused()
        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_ESCAPE)
        compose.onNodeWithText("测试剧集").assertDoesNotExist()
    }
}
