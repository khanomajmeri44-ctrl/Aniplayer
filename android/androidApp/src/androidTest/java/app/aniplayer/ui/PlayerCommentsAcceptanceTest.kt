package app.aniplayer.ui

import android.content.res.Configuration
import android.graphics.Bitmap
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.CatalogBangumiTv
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.CatalogSubject
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.shared.store.WatchRoomViewState
import app.aniplayer.ui.screens.ModernPlayerOverlay
import app.aniplayer.ui.screens.PortraitComments
import app.aniplayer.ui.screens.PortraitDetailSection
import app.aniplayer.ui.screens.SheetPanel
import app.aniplayer.ui.theme.AniPlayerTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import java.io.File

class PlayerCommentsAcceptanceTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var fixture: PlayerCommentsFixture
    private lateinit var client: AniPlayerClient
    private var originalScale = 1f
    private lateinit var originalPreferences: ThemePreferenceSnapshot
    private val item = CatalogItem(id = 42, title = "本地番剧", bangumiTv = CatalogBangumiTv(CatalogSubject(id = 900, summary = "保留真实简介入口和选集框架。")))

    @Before fun setup() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        originalPreferences = ThemePreferenceSnapshot(context)
        originalScale = app.aniplayer.ui.theme.ThemeState.uiFontScale
        InstrumentationRegistry.getArguments().getString("redesignScale")?.toFloatOrNull()?.let {
            app.aniplayer.ui.theme.ThemeState.applyUiFontScale(context, it)
        }
        fixture = PlayerCommentsFixture()
        client = AniPlayerClient(fixture.url, InMemorySecureCookieStore(), CommentsFixturePlayer(), allowInsecureHttp = true)
    }
    @After fun cleanup() {
        client.close(); fixture.close()
        app.aniplayer.ui.theme.ThemeState.applyUiFontScale(InstrumentationRegistry.getInstrumentation().targetContext, originalScale)
        originalPreferences.restore()
    }

    private fun await(text: String) {
        compose.waitUntil(15_000) { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }
    }

    private fun screenshot(name: String) {
        compose.waitForIdle()
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val folder = File(context.getExternalFilesDir(null), "android-ui-player").apply { mkdirs() }
        val bitmap = InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot()
        File(folder, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        bitmap.recycle()
    }

    @Test
    fun commentsUseProviderEpisodeWhileDisplayingMappedNumberAndRetainRichImages() {
        var dark by mutableStateOf(false)
        var count = 0
        compose.setContent {
            val config = Configuration(LocalConfiguration.current).apply {
                uiMode = (uiMode and Configuration.UI_MODE_NIGHT_MASK.inv()) or if (dark) Configuration.UI_MODE_NIGHT_YES else Configuration.UI_MODE_NIGHT_NO
            }
            CompositionLocalProvider(LocalConfiguration provides config) {
                AniPlayerTheme { androidx.compose.material3.Surface(modifier = Modifier.fillMaxSize().safeDrawingPadding(), color = androidx.compose.material3.MaterialTheme.colorScheme.background) { PortraitComments(client, 42, 21.0, item, displayEpisode = 6.0, onCommentCount = { count = it }) } }
            }
        }
        await("纸飞机")
        compose.onNodeWithText("第 6 集 · 剧集讨论").assertExists()
        compose.onNodeWithText("Bangumi").assertExists()
        assertEquals(3, count)
        assertTrue(fixture.requestedEpisodes.contains(211))
        assertFalse(fixture.requestedEpisodes.contains(6))
        compose.onNodeWithText("回复 纸飞机：这一集的氛围很喜欢。").assertExists()
        screenshot("01-comments-light")
        compose.runOnIdle { dark = true }
        screenshot("02-comments-dark")
        compose.onNodeWithContentDescription("评论图片").performScrollTo().performClick()
        compose.waitUntil { compose.onAllNodesWithContentDescription("评论图片").fetchSemanticsNodes().size == 2 }
        screenshot("03-comments-image-viewer")
    }

    @Test
    fun switchingEpisodesDiscardsOldReplyAndDeletesWhileNewPostUsesNewProviderTarget() {
        var episode by mutableStateOf(21.0)
        compose.setContent { AniPlayerTheme { androidx.compose.material3.Surface(modifier = Modifier.fillMaxSize().safeDrawingPadding(), color = androidx.compose.material3.MaterialTheme.colorScheme.background) { PortraitComments(client, 42, episode, item, displayEpisode = if (episode == 21.0) 6.0 else 7.0) } } }
        await("纸飞机")
        compose.onAllNodesWithText("回复")[0].performClick()
        compose.onNode(hasSetTextAction()).performTextReplacement("旧集草稿")
        compose.onNodeWithText("删除").performClick()
        compose.onNodeWithText("删除吐槽").assertExists()
        compose.runOnIdle { episode = 22.0 }
        await("新集评论 1")
        compose.onNodeWithText("删除吐槽").assertDoesNotExist()
        compose.onNodeWithText("回复 纸飞机").assertDoesNotExist()
        compose.onNodeWithText("旧集草稿").assertDoesNotExist()
        compose.onNode(hasSetTextAction()).performTextReplacement("新集的本地测试草稿")
        compose.onNodeWithContentDescription("发表本集吐槽").performClick()
        compose.waitUntil { fixture.posted.isNotEmpty() }
        assertEquals(221, fixture.posted.single().first)
        assertEquals("新集的本地测试草稿", fixture.posted.single().second)
        assertTrue(fixture.deleted.isEmpty())
    }

    @Test
    fun replacingTheAccountDropsDraftAndConfirmationOnTheSameEpisode() {
        compose.setContent {
            AniPlayerTheme {
                androidx.compose.material3.Surface(Modifier.fillMaxSize().safeDrawingPadding()) {
                    PortraitComments(client, 42, 21.0, item)
                }
            }
        }
        await("纸飞机")
        compose.onNode(hasSetTextAction()).performTextReplacement("仅属于原账号")
        compose.onNodeWithText("删除").performClick()
        compose.onNodeWithText("删除吐槽").assertExists()
        fixture.owner = "other"
        client.restoreSession()
        compose.waitUntil(15_000) { fixture.requestedEpisodes.size == 2 }
        await("纸飞机")
        compose.onNodeWithText("删除吐槽").assertDoesNotExist()
        compose.onNodeWithText("仅属于原账号").assertDoesNotExist()
        assertTrue(fixture.deleted.isEmpty() && fixture.posted.isEmpty())
        assertEquals(listOf("qa", "qa", "other", "other"), fixture.owners.toList())
    }

    @Test
    fun deleteStillRequiresConfirmationAndUsesCurrentOwnedComment() {
        compose.setContent { AniPlayerTheme { androidx.compose.material3.Surface(modifier = Modifier.fillMaxSize().safeDrawingPadding(), color = androidx.compose.material3.MaterialTheme.colorScheme.background) { PortraitComments(client, 42, 21.0, item) } } }
        await("我的昵称")
        compose.onNodeWithText("删除").performClick()
        assertTrue(fixture.deleted.isEmpty())
        compose.onNodeWithText("取消").performClick()
        assertTrue(fixture.deleted.isEmpty())
        compose.onNodeWithText("删除").performClick()
        compose.onAllNodesWithText("删除").onLast().performClick()
        compose.waitUntil { fixture.deleted.isNotEmpty() }
        assertEquals(211 to 3L, fixture.deleted.single())
    }

    @Test
    fun unboundReadOnlyAndRetryStatesRemainReachable() {
        fixture.bound = false
        fixture.failComments = true
        compose.setContent { AniPlayerTheme { androidx.compose.material3.Surface(modifier = Modifier.fillMaxSize().safeDrawingPadding(), color = androidx.compose.material3.MaterialTheme.colorScheme.background) { PortraitComments(client, 42, 21.0, item) } } }
        await("重新加载")
        assertTrue(compose.onAllNodes(hasSetTextAction()).fetchSemanticsNodes().isEmpty())
        fixture.failComments = false
        compose.onNodeWithText("重新加载").performClick()
        await("纸飞机")
        compose.onNodeWithText("在「我的」绑定 Bangumi 账号后，可发表和回复本集吐槽。").assertExists()
        assertTrue(compose.onAllNodes(hasSetTextAction()).fetchSemanticsNodes().isEmpty())
    }

    @Test
    fun portraitPagerHasThreeTabsAndRetainsDraftReplyAcrossTabSwitches() {
        val ready = ready()
        val catalog = EpisodeCatalog(items = listOf(EpisodeMedia(episode = 83.0, name = "本地剧集", playable = true, officialEpisode = 21.0, displayEpisode = 6.0)))
        compose.setContent {
            AniPlayerTheme {
                val view = androidx.compose.ui.platform.LocalView.current
                androidx.compose.runtime.DisposableEffect(view) {
                    var host = view.context
                    while (host is android.content.ContextWrapper && host !is android.app.Activity) host = host.baseContext
                    val activity = host as android.app.Activity
                    app.aniplayer.platform.PlayerImmersive.enter(activity, view, false)
                    onDispose { app.aniplayer.platform.PlayerImmersive.exit(activity, view) }
                }
                Column(Modifier.fillMaxSize().background(androidx.compose.material3.MaterialTheme.colorScheme.background)
                    .navigationBarsPadding()) {
                    Box(Modifier.fillMaxWidth().height(220.dp).background(Color(0xff14212d))) {
                        androidx.compose.foundation.Image(
                            painter = androidx.compose.ui.res.painterResource(app.aniplayer.R.drawable.login_hero),
                            contentDescription = null,
                            contentScale = androidx.compose.ui.layout.ContentScale.Crop,
                            modifier = Modifier.fillMaxSize(),
                        )
                        ModernPlayerOverlay(ready, client, null, false, null, 6.0, WatchRoomViewState(), "1080P", {}, {}, {}, {}, {}, onScrubbingChanged = {})
                    }
                    PortraitDetailSection(client, ready, catalog, emptyMap(), item, false, false, emptyList(), true, false, {}, {}, {})
                }
            }
        }
        // The intro can contain an episode shortcut with the same text as
        // the pager. Verify the navigation controls independently of content.
        val isTab = SemanticsMatcher.expectValue(
            androidx.compose.ui.semantics.SemanticsProperties.Role, androidx.compose.ui.semantics.Role.Tab,
        )
        fun tab(label: String) = compose.onNode(isTab and hasText(label))
        compose.onAllNodes(isTab).assertCountEquals(3)
        tab("简介").assertIsSelected()
        tab("选集").assertIsNotSelected()
        tab("评论").assertIsNotSelected()
        compose.onNodeWithText("弹幕").assertDoesNotExist()
        assertTrue(fixture.requestedEpisodes.isEmpty())
        tab("评论").performClick()
        await("评论 · 3")
        await("纸飞机")
        screenshot("00-player-comments-page")
        compose.onAllNodesWithText("回复")[0].performClick()
        compose.onNode(hasSetTextAction()).performTextReplacement("切标签保留的草稿")
        screenshot("04-player-comments-keyboard")
        tab("简介").performClick()
        tab("简介").assertIsSelected()
        tab("评论 · 3").performClick()
        tab("评论 · 3").assertIsSelected()
        compose.onNodeWithText("切标签保留的草稿").assertExists()
        compose.onNodeWithText("回复 纸飞机").assertExists()
    }

    @Test
    fun fullscreenControlsAvoidPhysicalCutoutWhenStatusBarIsHidden() {
        lateinit var host: android.app.Activity
        compose.setContent {
            AniPlayerTheme {
                val view = androidx.compose.ui.platform.LocalView.current
                androidx.compose.runtime.DisposableEffect(view) {
                    var context = view.context
                    while (context is android.content.ContextWrapper && context !is android.app.Activity) context = context.baseContext
                    host = context as android.app.Activity
                    app.aniplayer.platform.PlayerImmersive.enter(host, view, true)
                    onDispose { app.aniplayer.platform.PlayerImmersive.exit(host, view) }
                }
                Box(Modifier.fillMaxSize().background(Color.Black)) {
                    ModernPlayerOverlay(ready(), client, null, true, null, 6.0, WatchRoomViewState(), "1080P", {}, {}, {}, {}, {}, onScrubbingChanged = {})
                }
            }
        }
        compose.waitForIdle()
        var cutout = androidx.core.graphics.Insets.NONE
        compose.runOnUiThread {
            val insets = androidx.core.view.ViewCompat.getRootWindowInsets(host.window.decorView)!!
            assertTrue("Fullscreen hides status bar", !insets.isVisible(androidx.core.view.WindowInsetsCompat.Type.statusBars()))
            cutout = insets.getInsets(androidx.core.view.WindowInsetsCompat.Type.displayCutout())
            org.junit.Assume.assumeTrue("Requires a device with a physical cutout inset", cutout.top + cutout.left + cutout.right > 0)
        }
        val button = compose.onNodeWithContentDescription("返回").fetchSemanticsNode().boundsInWindow
        assertTrue("Back control clears cutout top", button.top >= cutout.top)
        assertTrue("Back control clears cutout left", button.left >= cutout.left)
        screenshot("fullscreen-cutout-controls")
    }

    @Test
    fun videoOverlayKeepsPlaybackSettingsAndFullscreenCallbacks() {
        var panel: SheetPanel? = null
        var fullscreen = false
        compose.setContent {
            AniPlayerTheme {
                Box(Modifier.fillMaxWidth().height(240.dp).background(Color.Black)) {
                    ModernPlayerOverlay(ready(), client, null, false, null, 6.0, WatchRoomViewState(), "1080P", {}, { fullscreen = true }, {}, { panel = it }, {}, onScrubbingChanged = {})
                }
            }
        }
        compose.onNodeWithContentDescription("播放设置").performClick()
        assertEquals(SheetPanel.QUICK_SETTINGS, panel)
        compose.onNodeWithContentDescription("全屏播放").performClick()
        assertTrue(fullscreen)
    }

    private fun ready() = PlaybackViewState.Ready(
        request = PlaybackRequest(42, 83.0, 0, "本地番剧"),
        source = PlaybackSource("${fixture.url}never-played.mp4", 0.0, 1200.0, false),
        positionSeconds = 20.0, durationSeconds = 1200.0,
        playing = true, buffering = false, volume = 1f, muted = false,
    )
}
