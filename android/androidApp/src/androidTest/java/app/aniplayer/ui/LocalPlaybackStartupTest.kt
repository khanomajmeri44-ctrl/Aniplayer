package app.aniplayer.ui

import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Rect
import android.os.SystemClock
import android.view.MotionEvent
import android.view.accessibility.AccessibilityNodeInfo
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.MainActivity
import app.aniplayer.config.ServerAddressStore
import app.aniplayer.shared.model.WatchProgressUpdate
import app.aniplayer.shared.network.AniPlayerApi
import app.aniplayer.shared.platform.AndroidSecureCookieStore
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.*
import java.io.File

/** Actual MainActivity, real touch and Media3 + full LOCAL backend. NEVER production acceptance. */
class LocalPlaybackStartupTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private lateinit var api: AniPlayerApi
    private var activity: ActivityScenario<MainActivity>? = null
    private lateinit var output: File

    @Before fun setup() {
        val args = InstrumentationRegistry.getArguments()
        Assume.assumeTrue("Local lab must be explicitly enabled", args.getString("localLab") == "true")
        val base = requireNotNull(args.getString("localBase"))
        val host = android.net.Uri.parse(base).host
        require(host == "10.0.2.2" || host == "127.0.0.1") { "Local test cannot target production" }
        output = File(context.getExternalFilesDir(null), "local-startup").apply { mkdirs() }
        ServerAddressStore(context).save(base) // Keep this debug installation on the user's local development lab.
        api = AniPlayerApi(base, AndroidSecureCookieStore(context), allowInsecureHttp = true)
        runBlocking {
            api.initialize()
            val auth = api.login(requireNotNull(args.getString("localUsername")), requireNotNull(args.getString("localPassword")))
            check(auth.authenticated && auth.user?.enabled == true) { "Local login did not succeed" }
        }
    }
    @After fun cleanup() { activity?.close(); if (::api.isInitialized) api.close() }
    @Test fun directFromHead() = measure(1.0, 0.0, false)
    @Test fun compatibilityFromLocalSavedResume() = measure(2.0, 15.0, true)
    @Test fun compatibilityNearFirstSegmentBoundary() = measure(2.0, 15.75, true)

    private fun screenshot(name: String) {
        val bitmap = requireNotNull(instrumentation.uiAutomation.takeScreenshot())
        File(output, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        bitmap.recycle()
    }
    private fun nodes(predicate: (AccessibilityNodeInfo) -> Boolean): List<AccessibilityNodeInfo> {
        val result = mutableListOf<AccessibilityNodeInfo>()
        fun walk(node: AccessibilityNodeInfo) {
            if (node.isVisibleToUser && predicate(node)) result += node
            for (i in 0 until node.childCount) node.getChild(i)?.let(::walk)
        }
        instrumentation.uiAutomation.rootInActiveWindow?.let(::walk)
        return result
    }
    private fun waitUntil(timeout: Long = 15_000, condition: () -> Boolean) {
        val end = SystemClock.elapsedRealtime() + timeout
        while (!condition()) {
            if (SystemClock.elapsedRealtime() >= end) {
                screenshot("timeout")
                File(output, "timeout-nodes.json").writeText(JSONArray(nodes { true }.map { node ->
                    JSONObject(mapOf("text" to node.text?.toString().orEmpty(), "description" to node.contentDescription?.toString().orEmpty()))
                }).toString(2))
                error("Local UI wait timed out")
            }
            SystemClock.sleep(50)
        }
    }
    private fun touch(node: AccessibilityNodeInfo) {
        val bounds = Rect(); node.getBoundsInScreen(bounds)
        val time = SystemClock.uptimeMillis()
        for (action in listOf(MotionEvent.ACTION_DOWN, MotionEvent.ACTION_UP)) {
            val event = MotionEvent.obtain(time, SystemClock.uptimeMillis(), action, bounds.exactCenterX(), bounds.exactCenterY(), 0)
            instrumentation.sendPointerSync(event); event.recycle()
        }
    }
    private fun scrollLibrary() {
        val screen = context.resources.displayMetrics
        val time = SystemClock.uptimeMillis()
        for (step in 0..8) {
            val y = screen.heightPixels * (0.7f - 0.4f * step / 8)
            val action = when (step) { 0 -> MotionEvent.ACTION_DOWN; 8 -> MotionEvent.ACTION_UP; else -> MotionEvent.ACTION_MOVE }
            val event = MotionEvent.obtain(time, SystemClock.uptimeMillis(), action, screen.widthPixels * 0.8f, y, 0)
            instrumentation.sendPointerSync(event); event.recycle(); SystemClock.sleep(25)
        }
    }
    private fun measure(episode: Double, resume: Double, hls: Boolean) {
        output = File(output, "e${episode.toInt()}-resume-$resume").apply { mkdirs() }
        val id = requireNotNull(InstrumentationRegistry.getArguments().getString("localBangumiId")).toInt()
        runBlocking {
            val duration = api.videoMeta(id, episode, 0).duration
            check(duration > 0) { "Local real media duration is required" }
            val saved = api.saveWatchProgress(WatchProgressUpdate(id, episode, 0, resume, duration))
            check(resume == 0.0 || !saved.item.completed) { "Local sample is already completed; it cannot validate resume" }
            check(saved.item.position == resume) { "Local saved history does not match requested breakpoint" }
        }
        activity = ActivityScenario.launch(Intent(context, MainActivity::class.java))
        waitUntil { nodes { it.text?.toString() == "Startup Lab" }.isNotEmpty() }
        // History adds a same-title Continue Watching card that opens playback directly.
        // Scroll to the ordinary catalog cover; never clear history to change the UI fixture.
        scrollLibrary()
        SystemClock.sleep(500) // Let the library fling settle before discovering the cover.
        fun covers() = nodes { node ->
            node.contentDescription?.toString() == "Startup Lab 封面" &&
                generateSequence(node) { it.parent }.none { it.contentDescription?.toString()?.contains("继续观看") == true }
        }
        waitUntil { covers().isNotEmpty() }
        // Accessibility traversal order can change as history hydrates. The
        // single local catalog card lies below the separate Continue Watching rail.
        val visibleCovers = covers()
        File(output, "e${episode.toInt()}-navigation.json").writeText(JSONArray(visibleCovers.map { node ->
            val bounds = Rect().also(node::getBoundsInScreen)
            JSONObject(mapOf("top" to bounds.top, "bottom" to bounds.bottom,
                "description" to node.contentDescription?.toString().orEmpty()))
        }).toString(2))
        val cover = visibleCovers.maxBy { node -> Rect().also(node::getBoundsInScreen).top }
        val card = generateSequence(cover) { it.parent }.first { it.isClickable }
        check(card.performAction(AccessibilityNodeInfo.ACTION_CLICK)) { "Catalog cover accessibility click failed" }
        waitUntil { nodes { it.contentDescription?.toString() == "播放" }.size >= 2 }
        screenshot("e${episode.toInt()}-before")
        // Normal episode-row coordinates go through the actual application's UI callback.
        val touchedAt = SystemClock.elapsedRealtime()
        touch(nodes { it.contentDescription?.toString() == "播放" }.sortedBy { node -> Rect().also(node::getBoundsInScreen).top }[episode.toInt() - 1])
        val touchedUntil = SystemClock.elapsedRealtime()
        File(output, "e${episode.toInt()}-run.json").writeText(JSONObject(mapOf(
            "local_only" to true, "production_accepted" to false, "bangumi_id" to id,
            "episode" to episode, "file" to 0, "expected_resume_seconds" to resume,
            "expected_hls" to hls, "touched_at_ms" to touchedAt, "touched_until_ms" to touchedUntil,
        )).toString(2))
        val started = touchedAt
        for (checkpoint in listOf(4, 12, 42)) {
            SystemClock.sleep((checkpoint * 1000 - (SystemClock.elapsedRealtime() - started)).coerceAtLeast(0))
            screenshot("e${episode.toInt()}-${checkpoint}s")
        }
        val log = android.os.ParcelFileDescriptor.AutoCloseInputStream(
            instrumentation.uiAutomation.executeShellCommand("logcat -d -v raw -s AniStartup:I"),
        ).bufferedReader().use { it.readText() }
        val all = log.lineSequence().mapNotNull { line -> runCatching { JSONObject(line.substring(line.indexOf('{'))) }.getOrNull() }
            .filter { it.optInt("bangumi_id") == id && it.optDouble("episode") == episode }.toList()
        // Session sequence numbers restart with the app process: never merge an earlier run.
        val clickIndex = all.indexOfLast { it.optString("stage") == "click" && it.optLong("click_at_ms") in touchedAt..(touchedUntil + 250) }
        Assert.assertTrue("No new click from this test's real touch", clickIndex >= 0)
        val events = all.drop(clickIndex)
        val touchDelay = events.first().getLong("click_at_ms") - touchedAt
        val runFile = File(output, "e${episode.toInt()}-run.json")
        runFile.writeText(JSONObject(runFile.readText()).put("touch_delay_ms", touchDelay)
            .put("click_at_ms", events.first().getLong("click_at_ms")).toString(2))
        File(output, "e${episode.toInt()}-events.json").writeText(JSONArray(events).toString(2))
        val prepare = events.filter { it.optString("stage") == "prepare" }
        Assert.assertEquals("Local playback must not reprepare", 1, prepare.size)
        Assert.assertEquals(hls, prepare.single().getBoolean("hls"))
        Assert.assertEquals(resume, prepare.single().getDouble("resume_seconds"), 0.5)
        val required = listOf("first_frame", "subtitle_loaded", "subtitle_cues", "danmaku_draw_ready", "danmaku_text_draw")
        val componentsReady = required.maxOf { stage ->
            val marker = events.firstOrNull { it.optString("stage") == stage }
            Assert.assertNotNull("Missing actual local $stage", marker)
            Assert.assertTrue("Local $stage exceeded 3500ms: $marker", marker!!.getLong("elapsed_ms") + touchDelay <= 3500)
            marker.getLong("elapsed_ms")
        }
        val firstPlaying = events.firstOrNull { it.optString("stage") == "position" && it.optBoolean("playing") && !it.optBoolean("buffering") && it.optLong("rendered_frames") > 0 && it.optLong("rendered_audio_buffers") > 0 }
        Assert.assertNotNull("Actual AV playback required", firstPlaying)
        Assert.assertTrue("Actual AV playback exceeded 3500ms", firstPlaying!!.getLong("elapsed_ms") + touchDelay <= 3500)
        Assert.assertEquals(resume, prepare.single().getDouble("source_start") + firstPlaying.getDouble("local_seconds"), 1.0)
        val complete = maxOf(componentsReady, firstPlaying.getLong("elapsed_ms"))
        val positions = events.filter { it.optString("stage") == "position" && it.getLong("elapsed_ms") >= complete }
        Assert.assertTrue("30s real local playback after all components ready required", positions.size > 2 && positions.last().getLong("elapsed_ms") - positions.first().getLong("elapsed_ms") >= 30000)
        Assert.assertTrue("Missing prefix of complete playback", positions.first().getLong("elapsed_ms") - complete <= 750)
        Assert.assertTrue("Pause/buffer during observation", positions.all { it.optBoolean("playing") && !it.optBoolean("buffering") })
        positions.zipWithNext().forEach { (a, b) ->
            Assert.assertTrue("Missing observation samples", b.getLong("elapsed_ms") - a.getLong("elapsed_ms") <= 750)
            Assert.assertTrue("Video frame output stalled", b.getLong("rendered_frames") > a.getLong("rendered_frames"))
            Assert.assertTrue("Audio output stalled", b.getLong("rendered_audio_buffers") > a.getLong("rendered_audio_buffers"))
            Assert.assertTrue("Playback position stalled", b.getDouble("local_seconds") > a.getDouble("local_seconds"))
            val expected = (b.getLong("elapsed_ms") - a.getLong("elapsed_ms")) / 1000.0 * a.getDouble("rate")
            Assert.assertTrue("Media clock diverged from real interval", kotlin.math.abs(b.getDouble("local_seconds") - a.getDouble("local_seconds") - expected) <= 0.35)
        }
        val advanced = positions.last().getDouble("local_seconds") - positions.first().getDouble("local_seconds")
        val expected = positions.zipWithNext().sumOf { (a, b) ->
            (b.getLong("elapsed_ms") - a.getLong("elapsed_ms")) / 1000.0 * a.getDouble("rate")
        }
        Assert.assertTrue("Media clock must match actual observation time: $advanced vs $expected", kotlin.math.abs(advanced - expected) <= 1.0)
        Assert.assertTrue("Excessive dropped frames", positions.last().getLong("dropped_frames") - positions.first().getLong("dropped_frames") <= 5)
    }
}
