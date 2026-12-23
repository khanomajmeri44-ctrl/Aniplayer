package app.aniplayer.ui

import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.MainActivity
import app.aniplayer.config.ServerAddressStore
import app.aniplayer.shared.network.AniPlayerApi
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File

/** Opt-in normal QR login, without exporting cookies or injecting authentication.
 * Restores the development server even when authorization fails or times out.
 * This is session setup only, never playback acceptance evidence.
 */
class ProductionLoginUiTest {
    @Test fun authorizeThroughNormalQrUi() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        assumeTrue(args.getString("productionLogin") == "true")
        val context = instrumentation.targetContext
        val base = AniPlayerApi.normalizeServerAddress(requireNotNull(args.getString("productionBase")), true)
        val restore = AniPlayerApi.normalizeServerAddress(requireNotNull(args.getString("restoreBase")), true)
        val output = File(context.getExternalFilesDir(null), "production-login").apply { mkdirs() }
        val stop = File(context.filesDir, "stop-production-login")
        stop.delete()
        fun find(text: String): AccessibilityNodeInfo? {
            fun visit(node: AccessibilityNodeInfo): AccessibilityNodeInfo? {
                if (node.isVisibleToUser && node.text?.toString() == text) return node
                for (index in 0 until node.childCount) {
                    node.getChild(index)?.let { visit(it) }?.let { return it }
                }
                return null
            }
            return instrumentation.uiAutomation.rootInActiveWindow?.let(::visit)
        }
        ServerAddressStore(context).save(base)
        var activity: ActivityScenario<MainActivity>? = null
        try {
            activity = ActivityScenario.launch(Intent(context, MainActivity::class.java))
            val deadline = SystemClock.elapsedRealtime() + 60_000
            while (find("通过其他设备扫码登录") == null) {
                check(SystemClock.elapsedRealtime() < deadline) { "Normal login button unavailable" }
                SystemClock.sleep(100)
            }
            val button = generateSequence(find("通过其他设备扫码登录")) { it.parent }.first { it.isClickable }
            check(button.performAction(AccessibilityNodeInfo.ACTION_CLICK))
            SystemClock.sleep(2_500)
            instrumentation.uiAutomation.takeScreenshot()?.let { bitmap ->
                File(output, "emulator-qr-login.png").outputStream().use {
                    bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)
                }
                bitmap.recycle()
            }
            android.util.Log.i("AniProductionUi", "normal_login_qr_ready")
            val holdDeadline = SystemClock.elapsedRealtime() + 300_000
            while (!stop.exists() && SystemClock.elapsedRealtime() < holdDeadline) SystemClock.sleep(250)
        } finally {
            try {
                check(context.getSharedPreferences("server_address", Context.MODE_PRIVATE)
                    .edit().putString("base_url", restore).commit())
            } finally {
                try { activity?.close() } finally { stop.delete() }
            }
        }
    }
}
