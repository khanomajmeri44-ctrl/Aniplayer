package app.aniplayer.ui

import android.content.res.Configuration
import android.graphics.Bitmap
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.playback.AndroidPlatformPlayer
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.ui.theme.*
import org.junit.*
import java.io.File

class GlassAppAcceptanceTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val strictMode = StrictModeRule()
    private val context = InstrumentationRegistry.getInstrumentation().targetContext
    private lateinit var server: GlassFixtureServer
    private lateinit var player: AndroidPlatformPlayer
    private lateinit var client: AniPlayerClient
    private lateinit var renderedView: android.view.View
    private var dark by mutableStateOf(false)
    private var oldGlass = false
    private var oldPalette = ThemePalette.BLUE.spec
    private var oldCustom = false
    private var oldFontScale = 1f
    private lateinit var oldPreferences: ThemePreferenceSnapshot

    @Before fun setup() {
        oldPreferences = ThemePreferenceSnapshot(context)
        oldCustom = context.getSharedPreferences("theme_palette", android.content.Context.MODE_PRIVATE).contains("custom_colors")
        oldGlass = ThemeState.liquidGlass; oldPalette = ThemeState.palette; oldFontScale = ThemeState.uiFontScale
        val requestedScale = InstrumentationRegistry.getArguments().getString("redesignScale")?.toFloatOrNull()
        ThemeState.applyUiFontScale(context, requestedScale ?: 1f)
        ThemeState.select(ThemePalette.BLUE, context)
        server = GlassFixtureServer()
        player = AndroidPlatformPlayer(context, okhttp3.CookieJar.NO_COOKIES)
        client = AniPlayerClient(server.url, InMemorySecureCookieStore(), player, allowInsecureHttp = true)
        ThemeState.setLiquidGlass(true, context)
        client.authStore.restoreSession()
        compose.setContent {
            renderedView = androidx.compose.ui.platform.LocalView.current
            val configuration = Configuration(LocalConfiguration.current).apply {
                uiMode = (uiMode and Configuration.UI_MODE_NIGHT_MASK.inv()) or
                    if (dark) Configuration.UI_MODE_NIGHT_YES else Configuration.UI_MODE_NIGHT_NO
            }
            CompositionLocalProvider(LocalConfiguration provides configuration) {
                AniPlayerTheme { AniPlayerApp(client, player, { client }) }
            }
        }
    }
    @After fun cleanup() {
        client.close(); server.close()
        ThemeState.setLiquidGlass(oldGlass, context); run {
            val preset = ThemePalette.entries.firstOrNull { it.spec == oldPalette }
            if (!oldCustom && preset != null) ThemeState.select(preset, context) else ThemeState.applyCustom(oldPalette, context)
        }
        ThemeState.applyUiFontScale(context, oldFontScale)
        oldPreferences.restore()
    }
    private fun awaitText(text: String, substring: Boolean = false) {
        compose.waitUntil(15_000) { compose.onAllNodesWithText(text, substring).fetchSemanticsNodes().isNotEmpty() }
    }
    private fun tab(label: String) {
        compose.onNode(hasText(label) and SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Tab)).performClick()
        compose.waitForIdle()
    }
    private fun screenshot(name: String) {
        compose.waitForIdle()
        compose.onRoot().captureToImage() // Wait for a rendered frame before the hardware screenshot.
        compose.runOnIdle {
            val insets = androidx.core.view.ViewCompat.getRootWindowInsets(renderedView)
            println("SCREENSHOT $name windowStatus=${insets?.isVisible(androidx.core.view.WindowInsetsCompat.Type.statusBars())} top=${insets?.getInsets(androidx.core.view.WindowInsetsCompat.Type.statusBars())?.top}")
        }
        // Compose idleness does not wait for Window/SystemUI transitions.
        android.os.SystemClock.sleep(500)
        compose.waitForIdle()
        val dir = File(context.getExternalFilesDir(null), "glass-acceptance").apply { mkdirs() }
        val bitmap = InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot()
        File(dir, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        bitmap.recycle()
    }
    private fun shell(command: String): String = android.os.ParcelFileDescriptor.AutoCloseInputStream(
        InstrumentationRegistry.getInstrumentation().uiAutomation.executeShellCommand(command)
    ).bufferedReader().use { it.readText() }
    private fun scrollMetrics(name: String) {
        shell("dumpsys gfxinfo ${context.packageName} reset")
        repeat(4) {
            compose.onAllNodes(hasScrollAction()).onFirst().performTouchInput { swipeUp(durationMillis = 450) }
            compose.onAllNodes(hasScrollAction()).onFirst().performTouchInput { swipeDown(durationMillis = 450) }
        }
        compose.waitForIdle()
        File(context.getExternalFilesDir(null), "glass-metrics-$name.txt")
            .writeText(shell("dumpsys gfxinfo ${context.packageName} framestats"))
    }
    @Test fun mainPagesThemeAndHistory() {
        awaitText("测试番剧 1")
        compose.waitUntil(15_000) { compose.onAllNodesWithTag("launch-splash").fetchSemanticsNodes().isEmpty() }
        screenshot("01-library-light")
        // Work 4 has no duplicate resume card. Center its actual text in the
        // usable body; lazy scroll-to bounds alone include both floating layers.
        val grid = compose.onNode(SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange))
        grid.performScrollToNode(hasText("测试番剧 4"))
        val target = compose.onNodeWithText("测试番剧 4", useUnmergedTree = true)
        // The sort label depends on the viewer's saved preference.
        val headerBounds = compose.onNodeWithContentDescription("排序方式", useUnmergedTree = true)
            .assertIsDisplayed().fetchSemanticsNode().boundsInRoot
        val dockBounds = compose.onNode(hasText("片库") and SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Tab)).fetchSemanticsNode().boundsInRoot
        repeat(4) {
            val targetBounds = target.fetchSemanticsNode().boundsInRoot
            val gridBounds = grid.fetchSemanticsNode().boundsInRoot
            val desired = (headerBounds.bottom + dockBounds.top) / 2
            val shift = (desired - targetBounds.center.y).coerceIn(-gridBounds.height * .18f, gridBounds.height * .18f)
            if (kotlin.math.abs(shift) > 4f) grid.performTouchInput {
                val start = androidx.compose.ui.geometry.Offset(width / 2f, desired - gridBounds.top)
                swipe(start, start + androidx.compose.ui.geometry.Offset(0f, shift), durationMillis = 350)
            }
        }
        val targetBounds = target.fetchSemanticsNode().boundsInRoot
        Assert.assertTrue("Library target below floating header", targetBounds.top >= headerBounds.bottom)
        Assert.assertTrue("Library target above floating Dock", targetBounds.bottom <= dockBounds.top)
        screenshot("01-library-target-unobscured")
        target.assertIsDisplayed().performClick()
        awaitText("第 1 集", substring = true)
        screenshot("02-detail")
        compose.onNodeWithContentDescription("返回").performClick()
        tab("发现"); awaitText("新番推荐 1"); screenshot("03-discover")
        tab("任务"); awaitText("缓存番剧 1"); screenshot("04-tasks")
        compose.onNodeWithTag("tasks-attention", useUnmergedTree = true).assertExists()
        compose.onAllNodesWithText("取消").onFirst().performClick()
        awaitText("已请求取消：缓存番剧 1")
        val feedback = compose.onNodeWithText("已请求取消：缓存番剧 1").fetchSemanticsNode().boundsInRoot
        val heading = compose.onNodeWithText("后台任务").fetchSemanticsNode().boundsInRoot
        Assert.assertTrue("Cancellation feedback is below the header", feedback.top >= heading.bottom)
        tab("小寻"); awaitText("今天，想看什么故事？"); screenshot("05-agent")
        compose.onNodeWithContentDescription("历史会话").performClick()
        awaitText("历史记录 0"); screenshot("06-history-sheet")
        compose.onNodeWithText("历史记录 0").performClick()
        compose.waitUntil(15_000) { compose.onAllNodesWithText("第 39 条消息", substring = true).fetchSemanticsNodes().isNotEmpty() }
        screenshot("07-agent-long-history")
        compose.onAllNodes(hasScrollAction()).onFirst().performTouchInput { swipeDown() }
        screenshot("08-agent-scrolled")
        compose.onNode(hasSetTextAction()).performClick().performTextInput("键盘避让检查")
        compose.onNodeWithContentDescription("发送").assertIsDisplayed()
        screenshot("14-agent-keyboard")
        shell("input keyevent 4")
        compose.onNode(hasSetTextAction()).performTextClearance()
        tab("我的"); awaitText("账户"); screenshot("09-account")
        compose.onNodeWithText("设置", useUnmergedTree = true).performClick()
        awaitText("主题外观"); screenshot("10-settings")
        compose.runOnUiThread { dark = true; ThemeState.select(ThemePalette.VIOLET, context) }
        tab("片库"); awaitText("测试番剧 1"); screenshot("11-library-dark-violet")
        compose.runOnUiThread { ThemeState.setLiquidGlass(false, context); ThemeState.init(context) }
        Assert.assertFalse(ThemeState.liquidGlass)
        screenshot("12-glass-disabled")
        compose.runOnUiThread { ThemeState.setLiquidGlass(true, context); dark = false; ThemeState.applyCustom(derivePaletteSpec("QA custom", androidx.compose.ui.graphics.Color(0xFF187F8B)), context) }
        screenshot("13-custom-palette")
        scrollMetrics("glass-on")
        compose.runOnUiThread { ThemeState.setLiquidGlass(false, context) }
        scrollMetrics("glass-off")
    }

    @Test fun discoverErrorRemainsBelowFloatingHeader() {
        awaitText("测试番剧 1")
        compose.waitUntil(15_000) { compose.onAllNodesWithTag("launch-splash").fetchSemanticsNodes().isEmpty() }
        server.failDiscover = true
        tab("发现")
        compose.waitUntil(15_000) {
            compose.onAllNodesWithText("Fixture endpoint unavailable", substring = true).fetchSemanticsNodes().isNotEmpty()
        }
        val error = compose.onNodeWithText("Fixture endpoint unavailable", substring = true).fetchSemanticsNode().boundsInRoot
        val search = compose.onNodeWithText("搜索", useUnmergedTree = true).fetchSemanticsNode().boundsInRoot
        Assert.assertTrue("Error banner is below search", error.top >= search.bottom)
        screenshot("15-discover-error")
    }
}
