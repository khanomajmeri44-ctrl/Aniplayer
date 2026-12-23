package app.aniplayer.playback

import android.os.SystemClock
import android.util.Log
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import org.junit.Assume.assumeTrue
import org.junit.Assert.assertEquals
import org.junit.Test
import java.util.concurrent.TimeUnit

/** Opt-in network diagnostics on the actual device, never playback acceptance. */
class ProductionNetworkProbeTest {
    @Test fun measureRealDeviceHealthRequests() {
        val args = InstrumentationRegistry.getArguments()
        assumeTrue(args.getString("productionNetwork") == "true")
        val base = requireNotNull(args.getString("productionBase"))
        val http = OkHttpClient.Builder().callTimeout(10, TimeUnit.SECONDS).build()
        try {
            repeat(5) { index ->
                val start = SystemClock.elapsedRealtime()
                http.newCall(Request.Builder().url(base.trimEnd('/') + "/health/ready").build()).execute().use {
                    it.body?.bytes()
                    Log.i("AniNetworkProbe", JSONObject(mapOf("request" to index,
                        "status" to it.code, "elapsed_ms" to (SystemClock.elapsedRealtime() - start))).toString())
                    assertEquals(200, it.code)
                }
            }
        } finally {
            http.dispatcher.executorService.shutdown()
            http.connectionPool.evictAll()
        }
    }
}
