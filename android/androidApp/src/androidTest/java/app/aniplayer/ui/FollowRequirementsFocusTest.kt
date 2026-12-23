package app.aniplayer.ui

import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.playback.AndroidPlatformPlayer
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.ui.theme.AniPlayerTheme
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test

/**
 * 「追番提示词」文本域必须可聚焦：线上该卡片是用户编辑自动追番提示词的唯一入口。
 * 用 Compose 语义点击而不是坐标 `input tap`，避免坐标/动画时序把聚焦问题掩盖成环境失败。
 */
class FollowRequirementsFocusTest {
    @get:Rule val compose = createComposeRule()
    private val context = InstrumentationRegistry.getInstrumentation().targetContext
    private lateinit var server: GlassFixtureServer
    private lateinit var player: AndroidPlatformPlayer
    private lateinit var client: AniPlayerClient

    private var rootView: android.view.View? = null

    @Before fun setup() {
        server = GlassFixtureServer()
        player = AndroidPlatformPlayer(context, okhttp3.CookieJar.NO_COOKIES)
        client = AniPlayerClient(server.url, InMemorySecureCookieStore(), player, allowInsecureHttp = true)
        client.authStore.restoreSession()
        compose.setContent {
            rootView = androidx.compose.ui.platform.LocalView.current
            AniPlayerTheme { AniPlayerApp(client, player, { client }) }
        }
        compose.waitUntil(15_000) { compose.onAllNodesWithText("测试番剧 1").fetchSemanticsNodes().isNotEmpty() }
        compose.waitUntil(15_000) { compose.onAllNodesWithTag("launch-splash").fetchSemanticsNodes().isEmpty() }
    }

    @After fun cleanup() {
        client.close()
        server.close()
    }

    @Test
    fun followRequirementsFieldAcceptsFocus() {
        compose.onNode(hasText("我的") and SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Tab))
            .performClick()
        compose.waitUntil(15_000) { compose.onAllNodesWithText("设置", useUnmergedTree = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("设置", useUnmergedTree = true).performClick()

        compose.waitUntil(15_000) {
            compose.onAllNodesWithTag("settings-group-追番提示词").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithTag("settings-group-追番提示词").performClick()
        // 展开动画（animateContentSize 200ms）结束后再找输入框。
        compose.waitForIdle()

        compose.waitUntil(10_000) { compose.onAllNodes(hasSetTextAction()).fetchSemanticsNodes().isNotEmpty() }
        val field = compose.onAllNodes(hasSetTextAction()).onFirst()
        field.performClick()
        compose.waitForIdle()
        field.assertIsFocused()

        // 焦点之外再确认软键盘确实弹出（真实用户输入的前提）。
        val view = compose.runOnIdle { rootView } ?: error("no root view")
        compose.waitUntil(6_000) {
            var visible = false
            compose.runOnUiThread {
                val insets = androidx.core.view.ViewCompat.getRootWindowInsets(view)
                visible = insets?.isVisible(androidx.core.view.WindowInsetsCompat.Type.ime()) == true
            }
            visible
        }
    }
}
