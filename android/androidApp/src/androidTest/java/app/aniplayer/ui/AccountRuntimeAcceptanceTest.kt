package app.aniplayer.ui

import android.graphics.Bitmap
import android.graphics.Rect
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.MainActivity
import app.aniplayer.config.ServerAddressStore
import app.aniplayer.ui.theme.ThemePalette
import app.aniplayer.ui.theme.ThemeState
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File

/** Real edge-to-edge host/IME, local drafts only; no bind, save or external operation. */
class AccountRuntimeAcceptanceTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val automation get() = instrumentation.uiAutomation
    private val context get() = instrumentation.targetContext

    @Before fun grantNotificationPermission() {
        // The first launch after a fresh install shows this dialog over the
        // library/account UI, making every accessibility lookup below fail.
        automation.executeShellCommand("pm grant ${context.packageName} android.permission.POST_NOTIFICATIONS").close()
    }

    private var imeBottom = 0
    private fun shell(command: String) = ParcelFileDescriptor.AutoCloseInputStream(automation.executeShellCommand(command))
        .bufferedReader().use { it.readText() }
    private fun find(node: AccessibilityNodeInfo?, label: String): AccessibilityNodeInfo? {
        if (node == null) return null
        if (node.text?.toString() == label || node.contentDescription?.toString() == label) return node
        repeat(node.childCount) { find(node.getChild(it), label)?.let { return it } }
        return null
    }
    private fun keyboardTop(): Int = context.resources.displayMetrics.heightPixels - imeBottom
    private fun reach(label: String): AccessibilityNodeInfo {
        // Let tab changes populate accessibility before sending a swipe. After a
        // swipe the content can still be moving even when a label is visible.
        val firstScroll = SystemClock.uptimeMillis() + 750
        var previous: Rect? = null
        repeat(40) {
            val root = automation.rootInActiveWindow
            fun bounds(node: AccessibilityNodeInfo?) = Rect().also { node?.getBoundsInScreen(it) }
            val headerBottom = maxOf(bounds(find(root, "账户")).bottom, bounds(find(root, "设置")).bottom)
                .takeIf { it > 0 } ?: (context.resources.displayMetrics.density * 168).toInt()
            // A content heading can share a navigation label. Use the bottom
            // controls' own bounds and never count content behind the dock.
            val dockTop = if (imeBottom == 0) {
                listOf("片库", "发现", "小寻", "任务").mapNotNull { title ->
                    var tab = find(root, title) ?: return@mapNotNull null
                    while (!tab.isClickable) tab = tab.parent ?: return@mapNotNull null
                    bounds(tab).top.takeIf { tab.isVisibleToUser && it > keyboardTop() / 2 }
                }.minOrNull()
            } else null
            val bodyBottom = minOf(dockTop ?: keyboardTop(), keyboardTop())
            val isNavigation = label in setOf("我的", "设置", "账户")
            val node = find(root, label)
            val nodeBounds = bounds(node)
            val lower = if (isNavigation) 0 else headerBottom
            val upper = if (isNavigation) keyboardTop() else bodyBottom
            if (node != null && node.packageName == context.packageName && node.isVisibleToUser &&
                !nodeBounds.isEmpty && nodeBounds.top >= lower && nodeBounds.bottom <= upper
            ) {
                if (previous == nodeBounds) return node
                previous = nodeBounds
                SystemClock.sleep(120)
                return@repeat
            }
            previous = null
            if (SystemClock.uptimeMillis() < firstScroll) {
                SystemClock.sleep(100)
                return@repeat
            }
            // Fine physical scrolling avoids AX's page-sized leap over a binding
            // at enlarged fonts; left gutter avoids nested text-field scrolling.
            val span = (bodyBottom - headerBottom).coerceAtLeast(100)
            val downward = nodeBounds.height() > 0 && nodeBounds.top < headerBottom
            val start = headerBottom + (span * if (downward) .40f else .70f).toInt()
            val end = headerBottom + (span * if (downward) .65f else .45f).toInt()
            val x = (context.resources.displayMetrics.density * 8).toInt()
            shell("input swipe $x $start $x $end 300")
            SystemClock.sleep(200)
        }
        capture("unreachable-action"); error("Not reachable above IME: $label")
    }
    private fun click(label: String) {
        var node = reach(label)
        val labelBounds = Rect().also(node::getBoundsInScreen)
        while (!node.isClickable && node.parent != null) node = node.parent
        val bounds = Rect().also(node::getBoundsInScreen)
        println("QA click $label: visibleLabel=$labelBounds clickableParent=$bounds viewportBottom=${keyboardTop()}")
        if (label == "邮箱地址") capture("email-before-click")
        shell("input tap ${bounds.centerX()} ${bounds.centerY()}")
        SystemClock.sleep(500)
    }
    private fun capture(name: String) {
        val dir = File(context.getExternalFilesDir(null), "account-runtime").apply { mkdirs() }
        automation.takeScreenshot().let { bitmap ->
            File(dir, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
            bitmap.recycle()
        }
    }
    private fun awaitBottomKeyboard(scenario: ActivityScenario<MainActivity>, name: String) {
        val deadline = SystemClock.uptimeMillis() + 5000
        var visible = false
        var stable = 0
        // During IME animation the first non-zero inset is only a fraction
        // of the area that must stay clear for the bottom actions.
        while (stable < 2 && SystemClock.uptimeMillis() < deadline) {
            val previous = imeBottom
            scenario.onActivity {
                val insets = androidx.core.view.ViewCompat.getRootWindowInsets(it.window.decorView)
                visible = insets?.isVisible(androidx.core.view.WindowInsetsCompat.Type.ime()) == true
                imeBottom = insets?.getInsets(androidx.core.view.WindowInsetsCompat.Type.ime())?.bottom ?: 0
            }
            stable = if (visible && imeBottom > 0 && previous == imeBottom) stable + 1 else 0
            if (stable < 2) SystemClock.sleep(100)
        }
        assertTrue("$name keyboard inset stabilized", stable == 2)
        assertTrue("$name IME visible", visible)
        assertTrue("$name bottom keyboard has a measurable viewport", imeBottom > 0)
        scenario.onActivity {
            assertTrue("Status bar stays visible with $name IME", androidx.core.view.ViewCompat.getRootWindowInsets(it.window.decorView)!!
                .isVisible(androidx.core.view.WindowInsetsCompat.Type.statusBars()))
        }
    }
    @Test fun statusBarFollowsPlayerOrientationAndWindowFocus() {
        val server = GlassFixtureServer()
        val addresses = ServerAddressStore(context)
        val oldAddress = addresses.load()
        addresses.save(server.url)
        try {
            ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                SystemClock.sleep(1800)
                fun assertBars(statusVisible: Boolean, navigationVisible: Boolean) {
                    SystemClock.sleep(700)
                    scenario.onActivity { activity ->
                        val insets = androidx.core.view.ViewCompat.getRootWindowInsets(activity.window.decorView)
                        org.junit.Assert.assertNotNull("Actual host window insets", insets)
                        org.junit.Assert.assertEquals("Status bar visibility", statusVisible,
                            insets!!.isVisible(androidx.core.view.WindowInsetsCompat.Type.statusBars()))
                        org.junit.Assert.assertEquals("Navigation bar visibility", navigationVisible,
                            insets.isVisible(androidx.core.view.WindowInsetsCompat.Type.navigationBars()))
                        if (!statusVisible) org.junit.Assert.assertEquals("No residual status-bar padding", 0,
                            insets.getInsets(androidx.core.view.WindowInsetsCompat.Type.statusBars()).top)
                        val dark = activity.resources.configuration.uiMode and android.content.res.Configuration.UI_MODE_NIGHT_MASK ==
                            android.content.res.Configuration.UI_MODE_NIGHT_YES
                        org.junit.Assert.assertEquals("Status icon appearance follows page background",
                            !dark && !app.aniplayer.platform.PlayerImmersive.active,
                            androidx.core.view.WindowCompat.getInsetsController(activity.window, activity.window.decorView).isAppearanceLightStatusBars)
                    }
                }
                assertBars(statusVisible = true, navigationVisible = true)
                scenario.onActivity { activity ->
                    app.aniplayer.platform.PlayerImmersive.enter(activity, activity.window.decorView, false)
                }
                assertBars(statusVisible = true, navigationVisible = true)
                scenario.onActivity { activity ->
                    org.junit.Assert.assertFalse("White status icons against portrait video",
                        androidx.core.view.WindowCompat.getInsetsController(activity.window, activity.window.decorView).isAppearanceLightStatusBars)
                    app.aniplayer.platform.PlayerImmersive.enter(activity, activity.window.decorView, true)
                }
                assertBars(statusVisible = false, navigationVisible = false)
                scenario.onActivity { activity ->
                    app.aniplayer.platform.PlayerImmersive.exit(activity, activity.window.decorView)
                }
                assertBars(statusVisible = true, navigationVisible = true)
                scenario.onActivity { activity ->
                    androidx.core.view.WindowCompat.getInsetsController(activity.window, activity.window.decorView)
                        .hide(androidx.core.view.WindowInsetsCompat.Type.statusBars())
                }
                assertBars(statusVisible = false, navigationVisible = true)
                scenario.onActivity { it.onWindowFocusChanged(true) }
                assertBars(statusVisible = true, navigationVisible = true)
                capture("status-blended-after-player-and-focus")
            }
        } finally {
            addresses.save(oldAddress.orEmpty())
            server.close()
        }
    }
    @Test fun blendedStatusBarProtectsLibraryAndDetailFromTallCutout() {
        val server = GlassFixtureServer()
        val addresses = ServerAddressStore(context)
        val oldAddress = addresses.load()
        val oldPreferences = ThemePreferenceSnapshot(context)
        val oldGlass = ThemeState.liquidGlass
        addresses.save(server.url)
        ThemeState.setLiquidGlass(true, context)
        try {
            ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                SystemClock.sleep(1800)
                var safeTop = 0
                scenario.onActivity {
                    val insets = androidx.core.view.ViewCompat.getRootWindowInsets(it.window.decorView)!!
                    assertTrue("Status bar visible on cutout device",
                        insets.isVisible(androidx.core.view.WindowInsetsCompat.Type.statusBars()))
                    safeTop = insets.getInsets(androidx.core.view.WindowInsetsCompat.Type.displayCutout()).top
                    org.junit.Assume.assumeTrue("Requires a device with a tall cutout", safeTop > 0)
                }
                fun assertSafe(label: String) {
                    val deadline = SystemClock.uptimeMillis() + 10_000
                    var node: AccessibilityNodeInfo? = null
                    while (node == null && SystemClock.uptimeMillis() < deadline) {
                        node = find(automation.rootInActiveWindow, label)
                        if (node == null) SystemClock.sleep(100)
                    }
                    val bounds = Rect().also { (node ?: error("Missing $label")).getBoundsInScreen(it) }
                    assertTrue("$label below physical cutout: $bounds safeTop=$safeTop", bounds.top >= safeTop)
                }
                capture("cutout-library-before-check")
                assertSafe("片库")
                scenario.onActivity { activity ->
                    // Preserve the launch intent's filter fields: MainActivity
                    // replaces its intent, which ActivityScenario matches for lifecycle events.
                    instrumentation.callActivityOnNewIntent(activity, android.content.Intent(activity.intent)
                        .putExtra(app.aniplayer.platform.EpisodeReleaseNotifier.EXTRA_OPEN_BANGUMI_ID, 4))
                }
                SystemClock.sleep(700)
                assertSafe("测试番剧 4")
                assertSafe("返回")
                capture("cutout-detail-safe")
            }
        } finally {
            addresses.save(oldAddress.orEmpty())
            ThemeState.setLiquidGlass(oldGlass, context)
            oldPreferences.restore()
            server.close()
        }
    }
    @Test fun accountEmailAndFollowDraftActionsStayAboveRealKeyboard() {
        val server = GlassFixtureServer().apply { boundBangumi = true }
        val addresses = ServerAddressStore(context)
        val oldAddress = addresses.load()
        val oldPalette = ThemeState.palette
        val oldCustom = context.getSharedPreferences("theme_palette", android.content.Context.MODE_PRIVATE).contains("custom_colors")
        val oldScale = ThemeState.uiFontScale
        val oldGlass = ThemeState.liquidGlass
        val oldPreferences = ThemePreferenceSnapshot(context)
        addresses.save(server.url)
        ThemeState.select(ThemePalette.BLUE, context)
        ThemeState.applyUiFontScale(context, InstrumentationRegistry.getArguments().getString("redesignScale")?.toFloatOrNull() ?: 1f)
        ThemeState.setLiquidGlass(true, context)
        try {
            // ActivityScenario waits for idle, beyond the 1.2s splash. Capture real frames
            // concurrently during launch rather than mislabeling the already shown library.
            val startupFrames = Thread {
                repeat(20) { frame ->
                    SystemClock.sleep(100)
                    capture("startup-frame-$frame")
                }
            }.apply { start() }
            ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                startupFrames.join()
                SystemClock.sleep(2000)
                click("我的")
                reach("清风"); capture("bound-bangumi-avatar")
                click("邮箱地址")
                awaitBottomKeyboard(scenario, "Email")
                capture("email-keyboard-before-scroll")
                reach("确认绑定"); capture("email-action-above-keyboard")
                shell("input keyevent 4"); SystemClock.sleep(350); imeBottom = 0
                click("设置"); click("追番提示词")
                // The expanded footer gives a stable scroll target; page-sized
                // AX jumps can skip the entire input at combined large fonts.
                reach("恢复默认")
                SystemClock.sleep(500)
                capture("follow-input-before-focus")
                fun edit(node: AccessibilityNodeInfo?): AccessibilityNodeInfo? {
                    if (node == null) return null
                    if (node.isEditable) return node
                    repeat(node.childCount) { edit(node.getChild(it))?.let { return it } }
                    return null
                }
                val field = edit(automation.rootInActiveWindow)
                val input = field ?: error("Follow requirements input missing")
                val inputBounds = Rect().also(input::getBoundsInScreen)
                println("QA follow input actualBounds=$inputBounds")
                shell("input tap ${inputBounds.centerX()} ${inputBounds.centerY()}")
                capture("follow-after-focus")
                awaitBottomKeyboard(scenario, "Follow")
                capture("follow-keyboard-before-scroll")
                reach("保存"); capture("follow-action-above-keyboard")
                shell("input keyevent 4")
            }
        } finally {
            shell("input keyevent 4")
            addresses.save(oldAddress.orEmpty())
            val preset = ThemePalette.entries.firstOrNull { it.spec == oldPalette }
            if (!oldCustom && preset != null) ThemeState.select(preset, context) else ThemeState.applyCustom(oldPalette, context)
            ThemeState.applyUiFontScale(context, oldScale)
            ThemeState.setLiquidGlass(oldGlass, context)
            oldPreferences.restore()
            server.close()
        }
    }
}
