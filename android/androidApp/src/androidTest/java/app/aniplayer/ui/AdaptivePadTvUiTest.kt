package app.aniplayer.ui

import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.Explore
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.VideoLibrary
import androidx.compose.material.icons.outlined.Explore
import androidx.compose.material.icons.outlined.Person
import androidx.compose.material.icons.outlined.VideoLibrary
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.DeviceConfigurationOverride
import androidx.compose.ui.test.WindowInsets
import androidx.compose.ui.test.WindowSize
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.then
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.core.graphics.Insets
import androidx.core.view.WindowInsetsCompat
import app.aniplayer.ui.components.AdaptiveNavItem
import app.aniplayer.ui.components.AdaptiveSideNavigation
import app.aniplayer.ui.components.AgentSparkle
import app.aniplayer.ui.theme.AniPlayerTheme
import app.aniplayer.ui.theme.LocalAdaptiveLayout
import app.aniplayer.ui.theme.resolveAdaptiveLayoutSpec
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

/** Pad 与 Android TV 分辨率下的自适应侧边导航栏与双栏登录 UI 回归验证。 */
class AdaptivePadTvUiTest {
    @get:Rule
    val compose = createComposeRule()

    private fun sampleNavItems() = listOf(
        AdaptiveNavItem(0, "片库", Icons.Outlined.VideoLibrary, Icons.Default.VideoLibrary),
        AdaptiveNavItem(1, "发现", Icons.Outlined.Explore, Icons.Default.Explore),
        AdaptiveNavItem(2, "小寻", AgentSparkle, AgentSparkle),
        AdaptiveNavItem(3, "任务", Icons.Default.Download, Icons.Default.Download, attentionCount = 2),
        AdaptiveNavItem(4, "我的", Icons.Outlined.Person, Icons.Default.Person),
    )

    @Test
    fun tvResolutionRendersExpandedSidebarAndSwitchesTabs() {
        var selected by mutableIntStateOf(0)
        val tvSpec = resolveAdaptiveLayoutSpec(widthDp = 960, heightDp = 540)
        compose.setContent {
            AniPlayerTheme {
                CompositionLocalProvider(LocalAdaptiveLayout provides tvSpec) {
                    AdaptiveSideNavigation(
                        spec = tvSpec,
                        items = sampleNavItems(),
                        selectedIndex = selected,
                        onSelect = { selected = it },
                    )
                }
            }
        }
        compose.onNodeWithTag("tv-nav-sidebar").assertIsDisplayed()
        compose.onNodeWithText("TV 大屏模式").assertIsDisplayed()
        compose.onNodeWithTag("tasks-attention", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithTag("side-nav-1").performClick()
        compose.runOnIdle { assertEquals(1, selected) }
    }

    @Test
    fun padResolutionRendersNavRail() {
        val padSpec = resolveAdaptiveLayoutSpec(widthDp = 800, heightDp = 1280)
        compose.setContent {
            AniPlayerTheme {
                CompositionLocalProvider(LocalAdaptiveLayout provides padSpec) {
                    AdaptiveSideNavigation(
                        spec = padSpec,
                        items = sampleNavItems(),
                        selectedIndex = 0,
                        onSelect = {},
                    )
                }
            }
        }
        compose.onNodeWithTag("pad-nav-rail").assertIsDisplayed()
        compose.onNodeWithText("片库").assertIsDisplayed()
    }

    private fun renderLogin(
        width: Int,
        height: Int,
        bars: Insets = Insets.NONE,
        onQrLogin: () -> Unit = {},
    ) {
        compose.setContent {
            // 用实际窗口约束驱动自适应布局。缩放窗口时，宿主手机的刘海和导航栏
            // 像素不会随密度缩放，不应套用到全屏电视或平板的可用区域。
            val window = DeviceConfigurationOverride.WindowSize(DpSize(width.dp, height.dp))
            val insets = DeviceConfigurationOverride.WindowInsets(
                WindowInsetsCompat.Builder().setInsets(WindowInsetsCompat.Type.systemBars(), bars).build(),
            )
            DeviceConfigurationOverride(insets then window) {
                AniPlayerTheme {
                    LoginScreen(
                        submitting = false,
                        initialServerUrl = "https://example.invalid/",
                        initialUsername = "",
                        error = null,
                        onSubmit = { _, _, _, _ -> },
                        onQrLogin = onQrLogin,
                    )
                }
            }
        }
    }

    private fun checkWideLogin(width: Int, height: Int) {
        renderLogin(width, height)
        compose.onNodeWithTag("login-two-pane").assertIsDisplayed()
        val qr = compose.onNodeWithText("通过其他设备扫码登录").assertIsDisplayed()
        val server = compose.onNodeWithTag("login-server").assertIsDisplayed()
        assertTrue(qr.fetchSemanticsNode().boundsInRoot.right <= server.fetchSemanticsNode().boundsInRoot.left)
        compose.onNodeWithTag("login-submit").assertIsDisplayed()
    }

    @Test fun tvLoginUsesTwoPaneLayoutWithQuickQr() = checkWideLogin(960, 540)
    @Test fun padLoginAtWidthThresholdUsesTwoPanes() = checkWideLogin(800, 1280)

    @Test fun wideWindowWithSystemBarsCanScrollEachPane() {
        var qrClicks = 0
        renderLogin(960, 540, bars = Insets.of(0, 100, 0, 100)) { qrClicks++ }
        compose.onNodeWithTag("login-two-pane").assertIsDisplayed()
        compose.onNodeWithTag("login-submit").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("通过其他设备扫码登录").performScrollTo().assertIsDisplayed().performClick()
        compose.runOnIdle { assertEquals(1, qrClicks) }
    }

    @Test fun narrowedWindowKeepsBothLoginActionsReachable() {
        renderLogin(799, 540)
        compose.onNodeWithTag("login-two-pane").assertDoesNotExist()
        compose.onNodeWithTag("login-server").performScrollTo().assertIsDisplayed()
        compose.onNodeWithTag("login-submit").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("通过其他设备扫码登录").performScrollTo().assertIsDisplayed()
    }
}
