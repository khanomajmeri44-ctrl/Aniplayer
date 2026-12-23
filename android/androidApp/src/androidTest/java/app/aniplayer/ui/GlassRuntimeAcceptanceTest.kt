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
import app.aniplayer.ui.theme.ThemeState
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File

/** Real Choreographer/IME checks without Compose's virtual animation clock. QA devices only. */
class GlassRuntimeAcceptanceTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val automation get() = instrumentation.uiAutomation
    private val context get() = instrumentation.targetContext

    @Before fun grantNotificationPermission() {
        // A fresh connected-test install would otherwise show the permission dialog
        // over the fixture UI this test is measuring.
        automation.executeShellCommand("pm grant ${context.packageName} android.permission.POST_NOTIFICATIONS").close()
    }

    private fun shell(command: String) = ParcelFileDescriptor.AutoCloseInputStream(
        automation.executeShellCommand(command)
    ).bufferedReader().use { it.readText() }

    // Both the icon and label can identify the same navigation control.
    private fun clickableAncestor(start: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        var node = start
        while (!node.isClickable) node = node.parent ?: return null
        return node.takeIf { it.isEnabled && it.isVisibleToUser && it.packageName == context.packageName }
    }

    // Readiness can be signalled by several cards (continue watching and
    // library). Only clicks need an unambiguous target in the active app.
    private fun awaitVisible(label: String, forClick: Boolean = false, matches: (AccessibilityNodeInfo) -> Boolean = {
        it.text?.toString() == label || it.contentDescription?.toString() == label
    }): AccessibilityNodeInfo {
        val deadline = SystemClock.uptimeMillis() + 15_000
        var lastCount = 0
        while (SystemClock.uptimeMillis() < deadline) {
            val nodes = mutableSetOf<AccessibilityNodeInfo>()
            fun visit(node: AccessibilityNodeInfo?) {
                if (node == null) return
                if (node.isVisibleToUser && node.packageName == context.packageName && matches(node)) {
                    if (forClick) clickableAncestor(node)?.let(nodes::add) else nodes += node
                }
                repeat(node.childCount) { visit(node.getChild(it)) }
            }
            visit(automation.rootInActiveWindow)
            lastCount = nodes.size
            if (nodes.size == 1 || (!forClick && nodes.isNotEmpty())) return nodes.first()
            SystemClock.sleep(100)
        }
        error("Unexpected visible targets for $label (forClick=$forClick, count=$lastCount)")
    }

    private fun click(target: AccessibilityNodeInfo) {
        assertTrue(target.performAction(AccessibilityNodeInfo.ACTION_CLICK))
        SystemClock.sleep(350)
    }

    private fun screenshot(name: String) {
        automation.takeScreenshot().let { bitmap ->
            File(context.getExternalFilesDir(null), "runtime-$name.png").outputStream().use {
                bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)
            }
            bitmap.recycle()
        }
    }
    @Test fun realFramesKeyboardAndRotation() {
        val server = GlassFixtureServer()
        val addresses = ServerAddressStore(context)
        val oldAddress = addresses.load()
        val oldGlass = ThemeState.liquidGlass
        addresses.save(server.url)
        ThemeState.setLiquidGlass(true, context)
        try {
            ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                awaitVisible("测试番剧 1"); SystemClock.sleep(1800)
                val bounds = Rect().also { automation.rootInActiveWindow.getBoundsInScreen(it) }
                fun measure(name: String) {
                    SystemClock.sleep(1000)
                    shell("dumpsys gfxinfo ${context.packageName} reset")
                    repeat(4) {
                        shell("input swipe ${bounds.centerX()} ${bounds.height() * 3 / 4} ${bounds.centerX()} ${bounds.height() * 2 / 5} 450")
                        shell("input swipe ${bounds.centerX()} ${bounds.height() * 2 / 5} ${bounds.centerX()} ${bounds.height() * 3 / 4} 450")
                    }
                    SystemClock.sleep(500)
                    File(context.getExternalFilesDir(null), "runtime-metrics-$name.txt")
                        .writeText(shell("dumpsys gfxinfo ${context.packageName} framestats"))
                    screenshot(name)
                }
                measure("glass-on")
                SystemClock.sleep(1000)
                shell("dumpsys gfxinfo ${context.packageName} reset")
                SystemClock.sleep(2000)
                File(context.getExternalFilesDir(null), "runtime-static-glass-on.txt")
                    .writeText(shell("dumpsys gfxinfo ${context.packageName} framestats"))
                scenario.onActivity { ThemeState.setLiquidGlass(false, it) }
                measure("glass-off")
                scenario.onActivity { ThemeState.setLiquidGlass(true, it) }
                click(awaitVisible("小寻", forClick = true))
                // Focus the editable control, regardless of thread state or placeholder text.
                click(awaitVisible("agent composer", forClick = true) { it.isEditable && it.isEnabled })
                SystemClock.sleep(1500)
                screenshot("keyboard")
                // IME visibility is checked through actual window insets, not just focus.
                scenario.onActivity {
                    assertTrue("Keyboard must be visible", androidx.core.view.ViewCompat.getRootWindowInsets(it.window.decorView)
                        ?.isVisible(androidx.core.view.WindowInsetsCompat.Type.ime()) == true)
                }
                shell("input keyevent 4")
                automation.setRotation(android.app.UiAutomation.ROTATION_FREEZE_90)
                SystemClock.sleep(1500)
                screenshot("landscape")
                automation.setRotation(android.app.UiAutomation.ROTATION_FREEZE_0)
                SystemClock.sleep(750)
                screenshot("portrait-restored")
            }
        } finally {
            automation.setRotation(android.app.UiAutomation.ROTATION_UNFREEZE)
            addresses.save(oldAddress.orEmpty())
            ThemeState.setLiquidGlass(oldGlass, context)
            server.close()
        }
    }
}
