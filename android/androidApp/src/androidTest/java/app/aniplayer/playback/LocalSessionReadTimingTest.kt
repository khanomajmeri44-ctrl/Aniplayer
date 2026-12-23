package app.aniplayer.playback

import android.os.SystemClock
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.shared.platform.AndroidSecureCookieStore
import java.io.File
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assume.assumeTrue
import org.junit.Test

/** Local read-only timing; never emits session values or counts as playback acceptance. */
class LocalSessionReadTimingTest {
    @Test fun measureNormalLocalSessionReads() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        assumeTrue("Local lab must be explicitly enabled",
            InstrumentationRegistry.getArguments().getString("localLab") == "true")
        val store = AndroidSecureCookieStore(instrumentation.targetContext)
        val url = "http://10.0.2.2:17930/".toHttpUrl()
        val samples = (1..10).map {
            val started = SystemClock.elapsedRealtimeNanos()
            val count = store.loadForRequest(url).size
            val durationMs = (SystemClock.elapsedRealtimeNanos() - started) / 1_000_000.0
            assertEquals("Normal local session required; do not substitute credentials", 1, count)
            JSONObject(mapOf("elapsed_ms" to durationMs, "cookie_count" to count))
        }
        File(instrumentation.targetContext.getExternalFilesDir(null), "local-session-read-timing.json")
            .writeText(JSONObject(mapOf("local_only" to true, "production_accepted" to false,
                "samples" to JSONArray(samples))).toString(2))
    }
}
