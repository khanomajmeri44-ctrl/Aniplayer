package app.aniplayer.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.playback.AndroidPlatformPlayer
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.ui.theme.AniPlayerTheme
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test

/** 页面切换（Tab / 详情往返）不得重置用户在本页留下的可保存状态。 */
class TabStatePersistenceTest {
    @get:Rule val compose = createComposeRule()
    private val context = InstrumentationRegistry.getInstrumentation().targetContext
    private lateinit var server: GlassFixtureServer
    private lateinit var player: AndroidPlatformPlayer
    private lateinit var client: AniPlayerClient

    /** 模拟通知深链：置为 >0 后 App 自动打开对应番剧详情。 */
    private var pendingDetail by mutableStateOf(0)

    @Before fun setup() {
        server = GlassFixtureServer()
        player = AndroidPlatformPlayer(context, okhttp3.CookieJar.NO_COOKIES)
        client = AniPlayerClient(server.url, InMemorySecureCookieStore(), player, allowInsecureHttp = true)
        client.authStore.restoreSession()
        compose.setContent {
            AniPlayerTheme {
                AniPlayerApp(
                    client,
                    player,
                    { client },
                    pendingDetailId = pendingDetail,
                    onConsumeDetailNavigation = { pendingDetail = 0 },
                )
            }
        }
        compose.waitUntil(15_000) { compose.onAllNodesWithText("测试番剧 1").fetchSemanticsNodes().isNotEmpty() }
        compose.waitUntil(15_000) { compose.onAllNodesWithTag("launch-splash").fetchSemanticsNodes().isEmpty() }
    }

    @After fun cleanup() {
        client.close()
        server.close()
    }

    private fun tab(label: String) {
        compose.onNode(hasText(label) and SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Tab)).performClick()
        compose.waitForIdle()
    }

    private fun tabSelected(label: String): Boolean =
        compose.onAllNodes(hasText(label) and isSelected()).fetchSemanticsNodes().isNotEmpty()

    @Test
    fun taskFilterSurvivesTabSwitch() {
        tab("任务")
        compose.waitUntil(15_000) {
            compose.onAllNodesWithText("需关注", substring = true).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(hasText("需关注", substring = true)).performClick()
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText("需关注", substring = true) and isSelected()).fetchSemanticsNodes().isNotEmpty()
        }

        tab("片库")
        compose.waitUntil(15_000) { compose.onAllNodesWithText("测试番剧 1").fetchSemanticsNodes().isNotEmpty() }
        tab("任务")
        compose.waitUntil(15_000) {
            compose.onAllNodesWithText("需关注", substring = true).fetchSemanticsNodes().isNotEmpty()
        }
        assertTrue(
            "切回任务页后应保留先前选择的筛选",
            compose.onAllNodes(hasText("需关注", substring = true) and isSelected()).fetchSemanticsNodes().isNotEmpty(),
        )
    }

    @Test
    fun bottomTabSurvivesDetailRoundTrip() {
        tab("发现")
        compose.waitUntil(15_000) { compose.onAllNodesWithText("新番推荐 1").fetchSemanticsNodes().isNotEmpty() }
        // 通知深链打开详情页（与从片库点开走同一个 BROWSER -> DETAIL -> BROWSER 切换）。
        compose.runOnUiThread { pendingDetail = 1 }
        compose.waitUntil(15_000) {
            compose.onAllNodesWithText("第 1 集", substring = true).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("返回").performClick()
        compose.waitUntil(15_000) { compose.onAllNodesWithText("新番推荐 1").fetchSemanticsNodes().isNotEmpty() }
        assertTrue("从详情返回后底部 Tab 应保持在发现页", tabSelected("发现"))
    }
}
