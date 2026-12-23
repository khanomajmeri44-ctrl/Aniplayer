package app.aniplayer.playback

import android.view.TextureView
import android.widget.FrameLayout
import androidx.annotation.OptIn
import androidx.media3.common.Player
import androidx.media3.common.MimeTypes
import androidx.media3.common.text.CueGroup
import androidx.media3.common.util.UnstableApi
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.MainActivity
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.playback.PlatformPlayerEvent
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import okhttp3.CookieJar
import okhttp3.Cookie
import okhttp3.HttpUrl
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.util.UUID
import java.net.URL
import java.util.concurrent.atomic.AtomicBoolean

/** Actual Media3, video surface and local generated media. NEVER production acceptance. */
@OptIn(UnstableApi::class)
class DelayedSubtitlePlaybackTest {
    @Test fun slowVttDoesNotStarveVideo() = measure(4.0, 0.0, false)
    @Test fun slowVttKeepsRequestedResume() = measure(4.0, 5.75, false)
    @Test fun subtitleTransportFailureDoesNotRewindGrowingHls() = measure(12.0, 0.0, true)
    @Test fun noSidecarKeepsRequestedResume() = measure(0.0, 7.25, false, sidecar = false)
    @Test fun extractedEmbeddedCuesStillRender() = measure(0.0, 7.25, false, sidecar = false, embedded = true)
    @Test fun switchingWhileSubtitleLoadsCancelsOldCues() = measure(4.0, 0.0, false, switchAtMs = 1_000)
    @Test fun authenticatedSidecarUsesExistingCookieJar() = measure(0.0, 0.0, false, auth = "required")
    @Test fun unauthorizedSidecarIsVisibleFailure() = measure(0.0, 0.0, false, auth = "deny")
    @Test fun completeMatroskaSidecarPlaysFromHead() = measure(0.0, 0.0, false,
        extractedMatroska = true, minimumContinuousMs = 30_000)
    @Test fun completeMatroskaSidecarKeepsResume() = measure(0.0, 7.25, false,
        extractedMatroska = true, minimumContinuousMs = 30_000)

    private fun measure(
        subtitleDelay: Double, resume: Double, growing: Boolean,
        sidecar: Boolean = true, embedded: Boolean = false, switchAtMs: Long? = null,
        auth: String = "", extractedMatroska: Boolean = false, minimumContinuousMs: Long = 0,
    ) = runBlocking {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        assumeTrue("Explicit synthetic local probe required", args.getString("subtitleProbe") == "true")
        if (extractedMatroska) assumeTrue("Actual local MKV extraction required", args.getString("matroskaTextProbe") == "true")
        val base = requireNotNull(args.getString("subtitleProbeBase")).trimEnd('/')
        require(android.net.Uri.parse(base).host in setOf("10.0.2.2", "127.0.0.1")) {
            "Synthetic regression must not target production"
        }
        val context = instrumentation.targetContext
        val output = File(context.getExternalFilesDir(null), "delayed-subtitle-probe").apply { mkdirs() }
        val samples = mutableListOf<JSONObject>()
        val cueSamples = mutableListOf<JSONObject>()
        var firstCuesAt = 0L
        val unauthorized = AtomicBoolean(false)
        val failed = AtomicBoolean(false)
        val sidecarStarted = AtomicBoolean(false)
        val jar = if (auth == "required") object : CookieJar {
            override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) = Unit
            override fun loadForRequest(url: HttpUrl): List<Cookie> = listOf(
                Cookie.Builder().name("fixture").value("ok").hostOnlyDomain(url.host).path("/").build(),
            )
        } else CookieJar.NO_COOKIES
        val player = AndroidPlatformPlayer(context, jar)
        player.setEventListener {
            if (it == PlatformPlayerEvent.Unauthorized) unauthorized.set(true)
            if (it is PlatformPlayerEvent.Failed) failed.set(true)
        }
        val run = UUID.randomUUID().toString()
        val activity = ActivityScenario.launch(MainActivity::class.java)
        try {
            activity.onActivity { host ->
                val root = FrameLayout(host)
                val video = TextureView(host)
                root.addView(video, FrameLayout.LayoutParams(-1, -1))
                root.addView(player.newSubtitleView(host), FrameLayout.LayoutParams(-1, -1))
                host.setContentView(root)
                player.attachVideoTextureView(video)
            }
            val started = android.os.SystemClock.elapsedRealtime()
            var activeStarted = started
            var switched = false
            withContext(Dispatchers.Main) { AndroidPlaybackTrace.begin(42, 1.0, 0) }
            val subtitleSource = if (extractedMatroska) "matroska" else "vtt"
            player.prepare(PlaybackSource(
                url = if (embedded) "$base/embedded.mp4" else "$base/${if (growing) "event" else "vod"}.m3u8?run=$run",
                sourceStartSeconds = 0.0, durationSeconds = 40.0, isHls = !embedded,
                subtitleUrl = if (sidecar) "$base/subtitles/vtt/delayed.vtt?delay=$subtitleDelay&run=$run&auth=$auth&source=$subtitleSource" else null,
            ), resume)
            withContext(Dispatchers.Main) {
                player.currentPlayer()!!.addAnalyticsListener(object : androidx.media3.exoplayer.analytics.AnalyticsListener {
                    override fun onLoadStarted(
                        eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime,
                        loadEventInfo: androidx.media3.exoplayer.source.LoadEventInfo,
                        mediaLoadData: androidx.media3.exoplayer.source.MediaLoadData,
                        retryCount: Int,
                    ) {
                        if (loadEventInfo.uri.path.orEmpty().contains("subtitles/vtt")) sidecarStarted.set(true)
                    }
                })
                if (embedded) {
                    // Explicitly choose this fixture's Chinese embedded track, like a user's
                    // track preference; MP4 disposition is not a Media3 default selection flag.
                    val exo = player.currentPlayer()!!
                    exo.trackSelectionParameters = exo.trackSelectionParameters.buildUpon()
                        .setPreferredTextLanguage("zho").build()
                }
                player.currentPlayer()!!.addListener(object : Player.Listener {
                    override fun onCues(cueGroup: CueGroup) {
                        if (cueGroup.cues.isNotEmpty() && firstCuesAt == 0L) {
                            firstCuesAt = android.os.SystemClock.elapsedRealtime() - started
                        }
                        cueGroup.cues.firstOrNull()?.let { cue ->
                            cueSamples += JSONObject(mapOf(
                                "position_ms" to player.currentPlayer()!!.currentPosition,
                                "text" to cue.text.toString(), "line" to cue.line.toDouble(), "size" to cue.size.toDouble(),
                            ))
                        }
                    }
                })
            }
            player.play()
            val observationMs = if (extractedMatroska) minimumContinuousMs + 4_500 else if (auth == "deny" || embedded) 8_000 else if (sidecar && resume == 0.0 && switchAtMs == null && auth.isEmpty()) {
                34_000
            } else ((subtitleDelay + 4) * 1000).toLong()
            while (android.os.SystemClock.elapsedRealtime() - started < observationMs) {
                if (switchAtMs != null && !switched && sidecarStarted.get() && android.os.SystemClock.elapsedRealtime() - started >= switchAtMs) {
                    val samePlayer = player.currentPlayer()
                    activeStarted = android.os.SystemClock.elapsedRealtime()
                    player.prepare(PlaybackSource(
                        url = "$base/vod.m3u8?run=${UUID.randomUUID()}", sourceStartSeconds = 0.0,
                        durationSeconds = 40.0, isHls = true, subtitleUrl = null,
                    ), 8.25)
                    assertSame("Prepare reuses the instance", samePlayer, player.currentPlayer())
                    samples.clear()
                    cueSamples.clear()
                    firstCuesAt = 0
                    player.play()
                    switched = true
                }
                withContext(Dispatchers.Main) {
                    val exo = requireNotNull(player.currentPlayer())
                    samples += JSONObject(mapOf(
                        "elapsed_ms" to android.os.SystemClock.elapsedRealtime() - activeStarted,
                        "position_ms" to exo.currentPosition,
                        "playing" to exo.isPlaying,
                        "buffering" to (exo.playbackState == Player.STATE_BUFFERING),
                        "video_frames" to (exo.videoDecoderCounters?.renderedOutputBufferCount ?: 0),
                        "audio_buffers" to (exo.audioDecoderCounters?.renderedOutputBufferCount ?: 0),
                    ))
                }
                if (extractedMatroska) {
                    // Observe the full interval after actual AV output, rather
                    // than spending part of its budget waiting for startup.
                    val firstOutput = samples.firstOrNull {
                        it.getBoolean("playing") && it.getInt("video_frames") > 0 && it.getInt("audio_buffers") > 0
                    }
                    if (firstOutput != null && samples.last().getLong("elapsed_ms") -
                        firstOutput.getLong("elapsed_ms") >= minimumContinuousMs) break
                }
                delay(100)
            }
            val stem = "delay-$subtitleDelay-resume-$resume-growing-$growing-sidecar-$sidecar-embedded-$embedded-switch-$switchAtMs-auth-$auth-matroska-$extractedMatroska"
            File(output, "$stem.json").writeText(JSONObject(mapOf(
                "synthetic_local_only" to true, "production_accepted" to false,
                "requested_resume" to resume, "first_cues_ms" to firstCuesAt,
                "samples" to JSONArray(samples), "cue_samples" to JSONArray(cueSamples),
                "unauthorized" to unauthorized.get(), "failed" to failed.get(),
            )).toString(2))
            instrumentation.uiAutomation.takeScreenshot()?.let { bitmap ->
                File(output, "$stem.png").outputStream().use {
                    bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it)
                }
                bitmap.recycle()
            }
            if (auth == "deny") {
                assertTrue("401 must retain platform authentication event", unauthorized.get())
                // Unauthorized is the existing account-expiry/cleanup path, distinct from an
                // AV decoder's Failed event. Shared PlaybackLifecycleTest covers that consumer.
                assertEquals("Failed subtitle cannot produce successful cues", 0L, firstCuesAt)
                assertTrue(cueSamples.isEmpty())
                return@runBlocking
            }
            assertFalse("Successful scenario cannot swallow playback failure", failed.get())
            assertFalse("Authenticated scenario cannot report unauthorized", unauthorized.get())
            if (switchAtMs != null) {
                assertTrue("Switch must happen after sidecar loading actually starts", switched && sidecarStarted.get())
                // A retired Merging child need not forward analytics cancellation to the
                // new period. Check the actual server-side socket closure instead.
                val oldRequest = withContext(Dispatchers.IO) {
                    val connection = URL("$base/probe-state?run=$run").openConnection().apply {
                        connectTimeout = 2000; readTimeout = 2000
                    }
                    connection.getInputStream().bufferedReader().use { JSONObject(it.readText()) }
                }
                assertEquals("Old subtitle request actually reached fixture", 1, oldRequest.getInt("started"))
                assertEquals("Released source must close its pending socket", 1, oldRequest.getInt("closed"))
                assertEquals("Canceled request must not complete", 0, oldRequest.getInt("completed"))
            }
            if (embedded) {
                val hasModernCues = withContext(Dispatchers.Main) {
                    player.currentPlayer()!!.currentTracks.groups.any { group ->
                        group.isSelected && group.getTrackFormat(0).sampleMimeType == MimeTypes.APPLICATION_MEDIA3_CUES
                    }
                }
                assertTrue("Embedded track must exercise modern extraction-produced cues", hasModernCues)
            }
            val first = samples.firstOrNull {
                it.getBoolean("playing") && it.getInt("video_frames") > 0 && it.getInt("audio_buffers") > 0
            }
            assertNotNull("Actual audio/video output required", first)
            assertTrue("Local first output within budget", first!!.getLong("elapsed_ms") <= 3500)
            assertEquals("Initial requested head/resume", if (switched) 8.25 else resume, first.getLong("position_ms") / 1000.0, 0.75)
            val played = samples.dropWhile { it !== first }
            assertTrue("Delayed VTT must not buffer video after first actual output", played.none { it.getBoolean("buffering") })
            played.zipWithNext().forEach { (left, right) ->
                assertTrue("Subtitle load/retry must not rewind playback",
                    right.getLong("position_ms") >= left.getLong("position_ms") - 100)
            }
            val last = played.last()
            val elapsed = (last.getLong("elapsed_ms") - first.getLong("elapsed_ms")) / 1000.0
            assertTrue("Required continuous actual output interval", elapsed * 1000 >= minimumContinuousMs)
            val advanced = (last.getLong("position_ms") - first.getLong("position_ms")) / 1000.0
            assertEquals("Video clock must continue while subtitle loads", elapsed, advanced, 0.5)
            if ((sidecar || embedded) && !switched) {
                assertTrue("Actual subtitle cues must still arrive", firstCuesAt > 0)
            } else {
                assertEquals("Disabled or canceled sidecar cannot render stale cues", 0L, firstCuesAt)
            }
            val cuePrefix = if (extractedMatroska) "matroska-probe-" else "probe-"
            cueSamples.forEach { cue ->
                val text = cue.getString("text")
                assertTrue("Cue must come from the selected subtitle source", text.startsWith(cuePrefix))
                val index = text.removePrefix(cuePrefix).toInt()
                val position = cue.getLong("position_ms") / 1000.0
                assertTrue("Subtitle cue must follow actual media time", position >= index * 2 - 0.5 && position <= index * 2 + 2.5)
                if (sidecar && !extractedMatroska) {
                    assertEquals("VTT position settings retained", 0.65, cue.getDouble("line"), 0.01)
                    assertEquals("VTT size settings retained", 0.60, cue.getDouble("size"), 0.01)
                }
            }
            assertTrue("Video frames must keep rendering", last.getInt("video_frames") > first.getInt("video_frames") + 24)
            assertTrue("Audio must keep rendering", last.getInt("audio_buffers") > first.getInt("audio_buffers") + 40)
        } finally {
            player.release()
            withContext(Dispatchers.Main) { AndroidPlaybackTrace.recorder.end() }
            player.destroy()
            activity.close()
        }
    }
}
