package app.aniplayer.shared.network

import app.aniplayer.shared.model.AniPlayerException
import app.aniplayer.shared.model.EpisodeMedia
import io.ktor.client.HttpClient
import io.ktor.client.engine.mock.MockEngine
import io.ktor.client.engine.mock.respond
import io.ktor.http.ContentType
import io.ktor.http.HttpHeaders
import io.ktor.http.HttpStatusCode
import io.ktor.http.headersOf
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class AniPlayerApiTest {
    @Test
    fun episodeDownloadsKeepsTvAndSpecialSeparateAndPollsUntilPlayable() = runTest {
        val tv = EpisodeMedia(episode = 9.0, status = "complete")
        val special = EpisodeMedia(episode = 9.0, kind = "sp", playable = true, status = "complete")
        assertTrue(tv.waitsForDownload)
        assertFalse(special.waitsForDownload)
        val api = AniPlayerApi(
            baseUrl = "https://bangumi.example/",
            secureCookieStore = InMemorySecureCookieStore(),
            httpClientFactory = { cookies, json ->
                HttpClient(MockEngine { request ->
                    assertEquals("/api/v1/library/7/episode-downloads", request.url.encodedPath)
                    assertEquals(listOf("tv:9", "sp:9"), request.url.parameters.getAll("selected"))
                    respond(
                        """{"ok":true,"episodes":{
                            "tv:9":{"episode":9,"status":"complete","playable":false,"stage":"awaiting_media","stage_label":"等待媒体扫描确认","progress":{"percent":100}},
                            "sp:9":{"episode":9,"status":"complete","playable":true}
                        }}""",
                        headers = headersOf(HttpHeaders.ContentType, ContentType.Application.Json.toString()),
                    )
                }) { configureAniPlayer(cookies, json) }
            },
        )
        val snapshot = api.episodeDownloads(7, listOf(tv.downloadStatusKey, special.downloadStatusKey))
        val pending = snapshot.episodes.getValue(tv.downloadStatusKey)
        assertTrue(pending.shouldPoll)
        assertFalse(pending.isPlayable)
        assertEquals("等待媒体扫描确认", pending.displayLabel)
        assertEquals(100.0, pending.progress.percent)
        val ready = snapshot.episodes.getValue(special.downloadStatusKey)
        assertFalse(ready.shouldPoll)
        assertTrue(ready.isPlayable)
    }

    @Test
    fun ignoresUnknownFieldsAndDefaultsOptionalCatalogFields() = runTest {
        val api = apiResponding(
            """{"ok":true,"items":[{"id":7,"title":"测试番剧","status":"complete","future_field":{"x":1}}],"new_top_level":true}""",
        )
        val catalog = api.catalog()
        assertEquals("测试番剧", catalog.items.single().displayTitle)
        assertTrue(catalog.items.single().seriesEntries.isEmpty())
    }

    @Test
    fun mapsForbiddenToProjectMessage() = runTest {
        val api = apiResponding("""{"detail":"internal permission name"}""", HttpStatusCode.Forbidden)
        val error = assertFailsWith<AniPlayerException.Http> { api.catalog() }
        assertEquals("权限不足，请联系管理员升级权限", error.message)
    }

    @Test
    fun mapsRetryAfterWithoutLeakingResponse() = runTest {
        val api = apiResponding("secret body", HttpStatusCode.TooManyRequests, "17")
        val error = assertFailsWith<AniPlayerException.Http> { api.catalog() }
        assertEquals(17, error.retryAfterSeconds)
        assertEquals("请求过于频繁，请在 17 秒后重试", error.message)
    }

    @Test
    fun mapsServerFailureWithoutLeakingItsBody() = runTest {
        val api = apiResponding(
            """{"detail":"/private/server/media/path"}""",
            HttpStatusCode.InternalServerError,
        )
        val error = assertFailsWith<AniPlayerException.Http> { api.catalog() }
        assertEquals("服务暂时不可用", error.message)
    }

    @Test
    fun loginCookieIsUsedForImmediateAuthValidation() = runTest {
        var requestCount = 0
        val api = AniPlayerApi(
            baseUrl = "https://bangumi.example/",
            secureCookieStore = InMemorySecureCookieStore(),
            httpClientFactory = { cookies, json ->
                HttpClient(MockEngine { request ->
                    requestCount += 1
                    if (requestCount == 1) {
                        respond(
                            """{"ok":true,"authenticated":true,"user":{"id":"1","username":"viewer"}}""",
                            headers = headersOf(
                                HttpHeaders.ContentType to listOf(ContentType.Application.Json.toString()),
                                HttpHeaders.SetCookie to listOf("ab_monitor_session=signed; Path=/; Max-Age=600; Secure; HttpOnly"),
                            ),
                        )
                    } else {
                        assertEquals("ab_monitor_session=signed", request.headers[HttpHeaders.Cookie])
                        respond(
                            """{"ok":true,"authenticated":true,"user":{"id":"1","username":"viewer"}}""",
                            headers = headersOf(HttpHeaders.ContentType, ContentType.Application.Json.toString()),
                        )
                    }
                }) { configureAniPlayer(cookies, json) }
            },
        )

        val state = api.login("viewer", "password")
        assertTrue(state.authenticated)
        assertEquals(2, requestCount)
    }

    @Test
    fun nestedUnauthorizedDuringCleanupDoesNotReenterCallback() = runTest {
        var callbacks = 0
        lateinit var api: AniPlayerApi
        api = AniPlayerApi(
            baseUrl = "https://bangumi.example/",
            secureCookieStore = InMemorySecureCookieStore(),
            onUnauthorized = {
                callbacks += 1
                runCatching { api.catalog() }
            },
            httpClientFactory = { cookies, json ->
                HttpClient(MockEngine {
                    respond("{}", HttpStatusCode.Unauthorized, headersOf(HttpHeaders.ContentType, ContentType.Application.Json.toString()))
                }) { configureAniPlayer(cookies, json) }
            },
        )

        assertFailsWith<AniPlayerException.Http> { api.catalog() }
        assertEquals(1, callbacks)
    }

    @Test
    fun callerCancellationPropagatesInsteadOfBecomingNetworkError() = runTest {
        val api = AniPlayerApi(
            baseUrl = "https://bangumi.example/",
            secureCookieStore = InMemorySecureCookieStore(),
            httpClientFactory = { cookies, json ->
                HttpClient(MockEngine {
                    throw CancellationException("caller cancelled")
                }) { configureAniPlayer(cookies, json) }
            },
        )

        // 取消必须原样传播；包装成 Network 会让 UI 把用户主动取消当成连接故障展示
        assertFailsWith<CancellationException> { api.catalog() }
    }

    @Test
    fun integralEpisodeQueryIsSerializedWithoutDecimal() = runTest {
        val urls = mutableListOf<String>()
        val api = AniPlayerApi(
            baseUrl = "https://bangumi.example/",
            secureCookieStore = InMemorySecureCookieStore(),
            httpClientFactory = { cookies, json ->
                HttpClient(MockEngine { request ->
                    urls += request.url.toString()
                    respond("{}", headers = headersOf(HttpHeaders.ContentType, ContentType.Application.Json.toString()))
                }) { configureAniPlayer(cookies, json) }
            },
        )

        api.videoMeta(9001, 1.0, 0)
        assertTrue(urls.single().endsWith("episode=1&file=0"))
        assertEquals(
            "https://bangumi.example/api/video?bangumi_id=9001&episode=1&file=0",
            api.directVideoUrl(9001, 1.0, 0),
        )
        api.videoMeta(9001, 1.5, 0)
        assertTrue(urls.last().endsWith("episode=1.5&file=0"))
    }

    @Test
    fun subtitleVttUrlBuildsServerParseableNumbers() {
        val api = apiResponding("{}")
        // source_start 走 format3 固定三位小数；负值不得拼出 "-1.-500" 这类
        // 服务端 float() 无法解析的畸形串（当前调用方恒 >= 0，此为防御性锁定）。
        val url = api.subtitleVttUrl(9001, 1.0, 0, "sub 1", offset = -1.5, sourceStartTime = 12.5, line = 90, size = 100)
        assertTrue(url.endsWith("&offset=-1.5&source_start=12.500&line=90&size=100"), url)
        val negative = api.subtitleVttUrl(9001, 1.0, 0, "sub 1", offset = 0.0, sourceStartTime = -1.5, line = 90, size = 100)
        assertTrue(negative.contains("source_start=-1.500"), negative)
        val integral = api.subtitleVttUrl(9001, 1.0, 0, "sub 1", offset = 2.0, sourceStartTime = 0.0, line = 90, size = 100)
        assertTrue(integral.contains("source_start=0.000") && integral.contains("offset=2.0"), integral)
    }

    @Test
    fun insecureHttpRequiresExplicitOptIn() {
        assertFailsWith<IllegalArgumentException> { AniPlayerApi.validateBaseUrl("http://media.lan:7894/") }
        assertEquals("https://media.lan/", AniPlayerApi.validateBaseUrl("https://media.lan").toString())
        assertEquals(
            "http://media.lan:7894/",
            AniPlayerApi.validateBaseUrl("http://media.lan:7894", allowInsecureHttp = true).toString(),
        )
        assertFailsWith<IllegalArgumentException> {
            AniPlayerApi.validateBaseUrl("ftp://media.lan/", allowInsecureHttp = true)
        }
        assertEquals(null, AniPlayerApi.serverAddressError("http://media.lan:7894/", allowInsecureHttp = true))
        assertTrue(AniPlayerApi.serverAddressError("not a url", allowInsecureHttp = true) != null)
    }

    private fun apiResponding(body: String, status: HttpStatusCode = HttpStatusCode.OK, retryAfter: String? = null): AniPlayerApi {
        val headerPairs = mutableListOf<Pair<String, List<String>>>()
        headerPairs += HttpHeaders.ContentType to listOf(ContentType.Application.Json.toString())
        retryAfter?.let { headerPairs += HttpHeaders.RetryAfter to listOf(it) }
        val headers = headersOf(*headerPairs.toTypedArray())
        return AniPlayerApi(
            baseUrl = "https://bangumi.example/",
            secureCookieStore = InMemorySecureCookieStore(),
            httpClientFactory = { cookies, json ->
                HttpClient(MockEngine { respond(body, status, headers) }) {
                    configureAniPlayer(cookies, json)
                }
            },
        )
    }
}
