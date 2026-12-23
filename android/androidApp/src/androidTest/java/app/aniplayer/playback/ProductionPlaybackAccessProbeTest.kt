package app.aniplayer.playback

import android.os.SystemClock
import android.util.Log
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.config.ServerAddressStore
import app.aniplayer.shared.network.AniPlayerApi
import app.aniplayer.shared.model.AniPlayerException
import app.aniplayer.shared.platform.AndroidSecureCookieStore
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.util.concurrent.TimeUnit

/** Opt-in device diagnostics, never cold-start or playback acceptance.
 * Uses the normal app cookie jar without exporting credentials. No response
 * bodies, URLs, headers, account details or exception messages are logged.
 */
class ProductionPlaybackAccessProbeTest {
    @Test
    fun authenticatedMetadataAndVideoRangeAreAccessible() = runBlocking {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        assumeTrue("Explicit production probe arguments required", args.getString("productionProbe") == "true")
        val stored = ServerAddressStore(instrumentation.targetContext).load()
        val explicit = args.getString("productionBase")?.let { AniPlayerApi.normalizeServerAddress(it, true) }
        val base = explicit ?: stored?.takeIf { AniPlayerApi.serverAddressError(it, app.aniplayer.BuildConfig.DEBUG) == null }
            ?: app.aniplayer.BuildConfig.API_BASE_URL
        val id = requireNotNull(args.getString("bangumiId")).toInt()
        val episode = requireNotNull(args.getString("episode")).toDouble()
        val file = requireNotNull(args.getString("file")).toInt()
        val cookies = AndroidSecureCookieStore(instrumentation.targetContext)
        val api = AniPlayerApi(base, cookies, allowInsecureHttp = true)
        val http = OkHttpClient.Builder().cookieJar(cookies)
            .callTimeout(30, TimeUnit.SECONDS).build()
        fun record(stage: String, started: Long, fields: Map<String, Any> = emptyMap()) {
            Log.i("AniAccessProbe", JSONObject(fields + mapOf("stage" to stage,
                "elapsed_ms" to (SystemClock.elapsedRealtime() - started))).toString())
        }
        suspend fun <T> measured(stage: String, action: suspend () -> T): T {
            val started = SystemClock.elapsedRealtime()
            try {
                val value = action()
                record(stage, started, mapOf("completed" to true))
                return value
            } catch (error: Exception) {
                record(stage, started, mapOf("completed" to false,
                    "cause_types" to generateSequence(error as Throwable) { it.cause }
                        .take(8).joinToString(",") { it.javaClass.simpleName }) +
                    ((error as? AniPlayerException.Http)?.let { mapOf("status" to it.status) } ?: emptyMap()))
                // JUnit prints thrown exceptions: keep server messages/bodies out.
                throw AssertionError("Production diagnostic stage failed: $stage")
            }
        }
        try {
            api.initialize()
            assertTrue("Normal app login required", measured("auth") { api.authState() }.authenticated)
            measured("metadata") { api.videoMeta(id, episode, file) }
            if (args.getString("resourceState") in listOf("true", "subtitles")) {
                measured("subtitles") {
                    val started = SystemClock.elapsedRealtime()
                    val payload = api.subtitles(id, episode, file)
                    record("subtitle_state", started, mapOf("ok" to payload.ok,
                        "count" to payload.subtitles.size,
                        "usable_count" to payload.subtitles.count { it.usable }))
                }
            }
            if (args.getString("resourceState") in listOf("true", "danmaku")) {
                measured("danmaku") {
                    val started = SystemClock.elapsedRealtime()
                    val payload = api.danmaku(id, episode, file)
                    record("danmaku_state", started, mapOf("ok" to payload.ok,
                        "state" to payload.state, "count" to payload.comments.size))
                }
            }
            if (args.getString("stageTiming") == "true") measured("metadata_http") {
                val started = SystemClock.elapsedRealtime()
                val request = Request.Builder().url(base.trimEnd('/') +
                    "/api/video/meta?bangumi_id=$id&episode=${episode.toString().removeSuffix(".0")}&file=$file").build()
                http.newCall(request).execute().use { response ->
                    val appMillis = Regex("(?:^|,)\\s*app;dur=([0-9.]+)")
                        .find(response.header("Server-Timing").orEmpty())?.groupValues?.get(1)?.toDoubleOrNull()
                    record("metadata_headers", started, mapOf("status" to response.code) +
                        (appMillis?.let { mapOf("server_app_ms" to it) } ?: emptyMap()))
                    assertTrue("Metadata endpoint must succeed", response.code == 200)
                    response.body?.bytes() // Consume, never log the metadata response.
                }
            }
            measured("range") {
                val started = SystemClock.elapsedRealtime()
                val request = Request.Builder().url(api.directVideoUrl(id, episode, file))
                    .header("Range", "bytes=0-65535").build()
                http.newCall(request).execute().use { response ->
                    record("range_headers", started, mapOf("status" to response.code))
                    assertTrue("Video must support byte ranges", response.code == 206)
                    val source = requireNotNull(response.body).source()
                    var bytes = 0L
                    while (bytes < 65536 && !source.exhausted()) {
                        val count = source.read(okio.Buffer(), minOf(8192L, 65536 - bytes))
                        if (count < 0) break
                        bytes += count
                    }
                    record("range_bytes", started, mapOf("bytes" to bytes))
                    assertTrue("Expected real media bytes", bytes > 0)
                }
            }
        } finally {
            api.close()
            http.dispatcher.executorService.shutdown()
            http.connectionPool.evictAll()
        }
    }
}
