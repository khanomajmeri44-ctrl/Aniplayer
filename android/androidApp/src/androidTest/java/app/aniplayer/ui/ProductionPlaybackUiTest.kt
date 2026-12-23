package app.aniplayer.ui

import android.content.Intent
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Rect
import android.os.Bundle
import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.MainActivity
import app.aniplayer.config.ServerAddressStore
import app.aniplayer.shared.network.AniPlayerApi
import app.aniplayer.shared.platform.AndroidSecureCookieStore
import kotlinx.coroutines.runBlocking
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import org.json.JSONArray
import org.json.JSONObject

/** Opt-in actual UI setup, NEVER a playback/latency acceptance assertion.
 * Uses existing normal host credentials; does not write server history/cache.
 * The operator captures the real episode touch separately with the strict gate.
 */
class ProductionPlaybackUiTest {
    @Test fun openRealDetailForExternalColdMeasurement() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        assumeTrue("Explicit production UI request required", args.getString("productionUi") == "true")
        val context = instrumentation.targetContext
        val addresses = ServerAddressStore(context)
        val base = AniPlayerApi.normalizeServerAddress(requireNotNull(args.getString("productionBase")), true)
        val restore = AniPlayerApi.normalizeServerAddress(requireNotNull(args.getString("restoreBase")), true)
        val title = requireNotNull(args.getString("title"))
        val stop = File(context.filesDir, "stop-production-ui")
        stop.delete() // This device-only test sentinel never addresses production files.
        val output = File(context.getExternalFilesDir(null), "production-ui").apply { mkdirs() }
        fun nodes(predicate: (AccessibilityNodeInfo) -> Boolean): List<AccessibilityNodeInfo> {
            val found = mutableListOf<AccessibilityNodeInfo>()
            fun visit(node: AccessibilityNodeInfo) {
                if (node.isVisibleToUser && predicate(node)) found += node
                for (index in 0 until node.childCount) node.getChild(index)?.let(::visit)
            }
            instrumentation.uiAutomation.rootInActiveWindow?.let(::visit)
            return found
        }
        fun waitUntil(condition: () -> Boolean) {
            val deadline = SystemClock.elapsedRealtime() + 60_000
            while (!condition()) {
                check(SystemClock.elapsedRealtime() < deadline) { "Normal production UI did not become ready" }
                SystemClock.sleep(100)
            }
        }
        addresses.save(base)
        var activity: ActivityScenario<MainActivity>? = null
        try {
            args.getString("progressIds")?.split(',')?.map(String::toInt)?.toSet()?.let { ids ->
                val api = AniPlayerApi(base, AndroidSecureCookieStore(context), allowInsecureHttp = true)
                try {
                    val rows = runBlocking { api.initialize(); api.watchProgress() }.items.values.filter { it.bangumiId in ids }
                    File(output, "selected-progress-before.json").writeText(JSONArray(rows.map {
                        JSONObject(mapOf("bangumi_id" to it.bangumiId, "episode" to it.episode,
                            "file" to it.file, "position" to it.position, "duration" to it.duration,
                            "completed" to it.completed, "updated_at" to it.updatedAt))
                    }).toString(2))
                } finally { api.close() }
            }
            activity = ActivityScenario.launch(Intent(context, MainActivity::class.java))
            waitUntil { nodes { it.className?.toString() == "android.widget.EditText" }.isNotEmpty() }
            val query = nodes { it.className?.toString() == "android.widget.EditText" }.first()
            check(query.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, Bundle().apply {
                putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, title)
            })) { "Normal library search text action failed" }
            fun covers(): List<AccessibilityNodeInfo> {
                // Resume-card descendants can omit their merged ancestor's label.
                // Require a visible catalog heading and a cover below it, so a
                // failed ancestor lookup cannot silently begin warm playback.
                val heading = nodes { it.text?.toString() in setOf("筛选结果", "全部番剧") }.firstOrNull()
                    ?: return emptyList()
                val bottom = Rect().also(heading::getBoundsInScreen).bottom
                return nodes { node ->
                    node.contentDescription?.toString()?.contains("$title 封面") == true &&
                        Rect().also(node::getBoundsInScreen).top >= bottom &&
                        generateSequence(node) { it.parent }.none {
                            it.contentDescription?.toString()?.contains("继续观看") == true
                        }
                }
            }
            // The resume rail can occupy the initial viewport. Never substitute
            // its merged cover semantics for a catalog card (that starts playback).
            var scrolls = 0
            while (covers().isEmpty() && scrolls < 8) {
                SystemClock.sleep(500)
                nodes { it.isScrollable }.maxByOrNull { Rect().also(it::getBoundsInScreen).height() }
                    ?.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)
                scrolls++
            }
            waitUntil { covers().isNotEmpty() }
            val card = generateSequence(covers().last()) { it.parent }.first { it.isClickable }
            check(card.performAction(AccessibilityNodeInfo.ACTION_CLICK)) { "Normal catalog cover action failed" }
            waitUntil { nodes { it.contentDescription?.toString() == "播放" }.isNotEmpty() }
            File(output, "episode-touch-bounds.json").writeText(JSONArray(nodes {
                it.contentDescription?.toString() == "播放"
            }.map { node ->
                val bounds = Rect().also(node::getBoundsInScreen)
                JSONObject(mapOf("x" to bounds.centerX(), "y" to bounds.centerY(),
                    "left" to bounds.left, "top" to bounds.top, "right" to bounds.right, "bottom" to bounds.bottom))
            }).toString(2))
            instrumentation.uiAutomation.takeScreenshot()?.let { bitmap ->
                File(output, "detail-before.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
                bitmap.recycle()
            }
            android.util.Log.i("AniProductionUi", "normal_detail_ready")
            val deadline = SystemClock.elapsedRealtime() + 600_000
            while (!stop.exists() && SystemClock.elapsedRealtime() < deadline) SystemClock.sleep(250)
        } finally {
            // Instrumentation may terminate the process immediately after this
            // block; apply() can leave the persisted address on production.
            try {
                check(context.getSharedPreferences("server_address", Context.MODE_PRIVATE)
                    .edit().putString("base_url", restore).commit()) {
                    "Restoring the local development address must persist before exit"
                }
            } finally {
                try { activity?.close() } finally { stop.delete() }
            }
        }
    }
}
