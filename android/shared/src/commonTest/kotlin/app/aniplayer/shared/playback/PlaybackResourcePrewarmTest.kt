package app.aniplayer.shared.playback

import app.aniplayer.shared.network.AniPlayerApi
import app.aniplayer.shared.network.InMemorySecureCookieStore
import io.ktor.client.HttpClient
import io.ktor.client.engine.mock.MockEngine
import io.ktor.client.engine.mock.respond
import io.ktor.http.ContentType
import io.ktor.http.HttpStatusCode
import io.ktor.http.headersOf
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlin.test.Test
import kotlin.test.AfterTest
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

/** 详情页播放资源预热：弹幕链与默认字幕整轨 VTT 与真实请求同键，失败静默。 */
class PlaybackResourcePrewarmTest {
    private val recorders = mutableListOf<Recorder>()
    private fun recorder() = Recorder().also { recorders += it }
    @AfterTest fun closeClients() { recorders.forEach { it.close() } }

    private class Recorder {
        // 弹幕与字幕预热在 Default 派发器并行发出，记录必须线程安全（早期版本
        // 用裸 MutableList 曾被并发 += 丢掉请求记录，误报缺请求）。
        val requests = mutableListOf<String>()
        private val requestsMutex = Mutex()
        private var opened: AniPlayerApi? = null
        var danmakuGate: CompletableDeferred<Unit>? = null
        var onDanmakuReached: (() -> Unit)? = null
        var danmakuStatus: HttpStatusCode = HttpStatusCode.OK
        var subtitlesBody: String = SUBTITLES_BODY
        var vttStatus: HttpStatusCode = HttpStatusCode.OK
        /** 非 null 时 VTT 请求挂起在该门上，直到测试放行/取消。 */
        var vttGate: CompletableDeferred<Unit>? = null
        /** VTT 请求到达挂起点时的同步信号（测试侧确定性等待）。 */
        var onVttReached: (() -> Unit)? = null

        fun close() { opened?.close() }
        fun api(): AniPlayerApi = opened ?: AniPlayerApi(
            baseUrl = "https://bangumi.example/",
            secureCookieStore = InMemorySecureCookieStore(),
            httpClientFactory = { _, _ ->
                HttpClient(MockEngine { request ->
                    val path = request.url.encodedPath
                    requestsMutex.withLock { requests += "${request.method.value} $path?${request.url.encodedQuery}" }
                    when {
                        path == "/api/v1/danmaku" -> {
                            onDanmakuReached?.invoke()
                            danmakuGate?.await()
                            respond(
                            DANMAKU_BODY,
                            status = danmakuStatus,
                            headers = headersOf("Content-Type" to listOf(ContentType.Application.Json.toString())),
                            )
                        }
                        path == "/api/subtitles" -> respond(
                            subtitlesBody,
                            headers = headersOf("Content-Type" to listOf(ContentType.Application.Json.toString())),
                        )
                        path == "/api/subtitles/vtt" -> {
                            onVttReached?.invoke()
                            vttGate?.await()
                            respond(WEBVTT_BODY, status = vttStatus)
                        }
                        else -> error("unexpected prewarm request: $path")
                    }
                })
            },
        ).also { opened = it }
    }

    @Test
    fun warmsDanmakuAndDefaultSubtitleTrack() = runTest {
        val recorder = recorder()
        PlaybackResourcePrewarm.prewarmEpisode(
            services = recorder.api(),
            bangumiId = 1000000267,
            episode = 5.0,
            file = 0,
            languagePref = null,
            display = SubtitleDisplayPrefs(offsetSeconds = 1.5, linePercent = 80, sizePercent = 120),
        )
        assertEquals(
            listOf("GET /api/subtitles", "GET /api/subtitles/vtt", "GET /api/v1/danmaku"),
            recorder.requests.map { it.substringBefore('?') }.sorted(),
        )
    }

    @Test
    fun vttUsesDefaultSubtitleSelectionAndUserDisplayPrefs() = runTest {
        val recorder = recorder()
        PlaybackResourcePrewarm.prewarmEpisode(
            services = recorder.api(),
            bangumiId = 42,
            episode = 3.5,
            file = 1,
            languagePref = null,
            display = SubtitleDisplayPrefs(offsetSeconds = 1.5, linePercent = 80, sizePercent = 120),
        )
        val vtt = recorder.requests.single { it.startsWith("GET /api/subtitles/vtt?") }
        // 简中轨胜出；source_start 固定 0（提取缓存不依赖渲染参数）。
        assertTrue(vtt.contains("subtitle=a1b2c3d4e5f6a7b8c9d0e1f2"), vtt)
        assertTrue(vtt.contains("offset=1.5"), vtt)
        assertTrue(vtt.contains("source_start=0.000"), vtt)
        assertTrue(vtt.contains("line=80"), vtt)
        assertTrue(vtt.contains("size=120"), vtt)
        assertTrue(vtt.contains("bangumi_id=42"), vtt)
        assertTrue(vtt.contains("episode=3.5"), vtt)
        assertTrue(vtt.contains("file=1"), vtt)
    }

    @Test
    fun danmakuFailureDoesNotBlockSubtitleWarming() = runTest {
        val recorder = recorder().apply { danmakuStatus = HttpStatusCode.InternalServerError }
        PlaybackResourcePrewarm.prewarmEpisode(recorder.api(), 1, 1.0, 0, null, SubtitleDisplayPrefs())
        assertEquals(
            listOf("GET /api/subtitles", "GET /api/subtitles/vtt"),
            recorder.requests.map { it.substringBefore('?') }.filter { !it.contains("danmaku") }.sorted(),
        )
    }

    @Test
    fun subtitleCatalogFailureSkipsVttAndSwallows() = runTest {
        val recorder = recorder().apply { subtitlesBody = """{"ok":false}""" }
        PlaybackResourcePrewarm.prewarmEpisode(recorder.api(), 1, 1.0, 0, null, SubtitleDisplayPrefs())
        assertEquals(
            listOf("GET /api/subtitles", "GET /api/v1/danmaku"),
            recorder.requests.map { it.substringBefore('?') }.sorted(),
        )
    }

    @Test
    fun noConvertibleSubtitleSkipsVtt() = runTest {
        val recorder = recorder().apply {
            subtitlesBody = """{"ok":true,"subtitles":[{"id":"0123456789abcdef01234567","name":"PGS","format":"pgs","render_mode":"burn"}]}"""
        }
        PlaybackResourcePrewarm.prewarmEpisode(recorder.api(), 1, 1.0, 0, null, SubtitleDisplayPrefs())
        assertEquals(
            listOf("GET /api/subtitles", "GET /api/v1/danmaku"),
            recorder.requests.map { it.substringBefore('?') }.sorted(),
        )
    }

    @Test
    fun vttFailureIsSwallowed() = runTest {
        val recorder = recorder().apply { vttStatus = HttpStatusCode.InternalServerError }
        PlaybackResourcePrewarm.prewarmEpisode(recorder.api(), 1, 1.0, 0, null, SubtitleDisplayPrefs())
        assertTrue(recorder.requests.any { it.startsWith("GET /api/subtitles/vtt?") })
    }

    @Test
    fun callerCancellationPropagatesInsteadOfSwallowing() = runTest {
        val vttReached = CompletableDeferred<Unit>()
        val recorder = recorder().apply {
            vttGate = CompletableDeferred()
            onVttReached = { vttReached.complete(Unit) }
        }
        val job = async {
            PlaybackResourcePrewarm.prewarmEpisode(recorder.api(), 1, 1.0, 0, null, SubtitleDisplayPrefs())
        }
        // 预热子任务在 Default 派发器上真实执行：先等 VTT 请求确实挂起在门上
        //（与 PlaybackRequestConcurrencyTest 相同的确定性同步），再取消调用方。
        // withTimeout 必须走真实时钟：runTest 的虚拟时间会在真实线程完成前
        // 先烧完超时（TimeoutCancellationException 官方提示的修法）。
        withContext(Dispatchers.Default.limitedParallelism(1)) {
            withTimeout(10_000) { vttReached.await() }
        }
        job.cancel()
        assertFailsWith<CancellationException> { job.await() }
    }

    @Test fun blockedDanmakuAndSubtitleBothStartBeforeEitherCompletes() = runTest {
        val danmakuReached = CompletableDeferred<Unit>()
        val vttReached = CompletableDeferred<Unit>()
        val recorder = recorder().apply {
            danmakuGate = CompletableDeferred()
            vttGate = CompletableDeferred()
            onDanmakuReached = { danmakuReached.complete(Unit) }
            onVttReached = { vttReached.complete(Unit) }
        }
        val job = async { PlaybackResourcePrewarm.prewarmEpisode(recorder.api(), 1, 1.0, 0, null, SubtitleDisplayPrefs()) }
        try {
            withContext(Dispatchers.Default) {
                withTimeout(3_000) { danmakuReached.await(); vttReached.await() }
            }
            assertTrue(!job.isCompleted, "Both actual requests must be in flight")
            recorder.danmakuGate!!.complete(Unit)
            recorder.vttGate!!.complete(Unit)
            job.await()
        } finally { job.cancelAndJoin() }
    }

    @Test fun disabledSubtitlesDoNotFetchVtt() = runTest {
        val recorder = recorder()
        PlaybackResourcePrewarm.prewarmEpisode(recorder.api(), 1, 1.0, 0, SUBTITLE_PREF_OFF, SubtitleDisplayPrefs())
        assertTrue(recorder.requests.none { it.startsWith("GET /api/subtitles/vtt?") })
        assertTrue(recorder.requests.any { it.startsWith("GET /api/v1/danmaku?") })
    }

    private companion object {
        val DANMAKU_BODY = """{"ok":true,"state":"ready","count":1,"comments":[{"time":1.0,"mode":"scroll","text":"预热","color":16777215}]}"""
        val SUBTITLES_BODY = """
            {"ok":true,"subtitles":[
              {"id":"999999999999999999999999","name":"English","language":"English","language_code":"eng","format":"srt"},
              {"id":"a1b2c3d4e5f6a7b8c9d0e1f2","name":"简体中文","language":"简体中文","language_code":"zh-Hans","format":"ass"}
            ]}
        """.trimIndent()
        const val WEBVTT_BODY = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n预热字幕\n"
    }
}
