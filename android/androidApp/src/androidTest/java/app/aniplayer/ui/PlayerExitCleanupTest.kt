package app.aniplayer.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.performClick
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.playback.AndroidPlatformPlayer
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.ui.theme.AniPlayerTheme
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test

/**
 * 播放器被外部导航替换（通知深链跳详情）时，播放会话必须被收掉：
 * 否则 ExoPlayer 会在详情页继续出声，且没有停止入口。
 */
class PlayerExitCleanupTest {
    @get:Rule val compose = createComposeRule()
    private val context = InstrumentationRegistry.getInstrumentation().targetContext
    private lateinit var server: GlassFixtureServer
    private lateinit var player: AndroidPlatformPlayer
    private lateinit var client: AniPlayerClient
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

    @Test
    fun deepLinkWhilePlayingClosesPlaybackSession() {
        // 片库「继续观看」卡片直达播放器（fixture 的 watch-progress 提供 3 条）。
        compose.waitUntil(15_000) {
            compose.onAllNodes(hasContentDescription("继续观看", substring = true)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onAllNodes(hasContentDescription("继续观看", substring = true)).onFirst().performClick()

        // fixture 没有播放源，播放器停在错误态——但会话（ExoPlayer）已经建立。
        compose.waitUntil(15_000) {
            compose.onAllNodesWithText("重新加载").fetchSemanticsNodes().isNotEmpty() ||
                compose.onAllNodesWithText("返回选集").fetchSemanticsNodes().isNotEmpty()
        }
        assertTrue(
            "进入播放器后应存在播放会话",
            client.playbackStore.state.value !is PlaybackViewState.Idle,
        )

        // 通知深链：直接切到详情页（不经过播放器的返回按钮）。
        compose.runOnUiThread { pendingDetail = 1 }
        compose.waitUntil(15_000) {
            compose.onAllNodesWithText("第 1 集", substring = true).fetchSemanticsNodes().isNotEmpty()
        }
        compose.waitUntil(8_000) { client.playbackStore.state.value is PlaybackViewState.Idle }
        assertTrue(
            "播放器被外部导航替换后播放会话必须关闭",
            client.playbackStore.state.value is PlaybackViewState.Idle,
        )
    }
}
