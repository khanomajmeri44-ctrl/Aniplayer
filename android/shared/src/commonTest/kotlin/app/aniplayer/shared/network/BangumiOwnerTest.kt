package app.aniplayer.shared.network

import io.ktor.client.HttpClient
import io.ktor.client.engine.mock.MockEngine
import io.ktor.client.engine.mock.respond
import io.ktor.client.engine.mock.toByteArray
import io.ktor.http.HttpHeaders
import io.ktor.http.headersOf
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class BangumiOwnerTest {
    @Test
    fun readsAndMutationsBindOnlyTheHeaderToTheInitiator() = runTest {
        val seen = mutableListOf<String?>()
        val owner = "initiating-account"
        val api = AniPlayerApi("https://example.test/", InMemorySecureCookieStore(), httpClientFactory = { cookies, json ->
            HttpClient(MockEngine) {
                engine { addHandler { request ->
                    seen += request.headers["X-Expected-User-Id"]
                    assertFalse(request.url.toString().contains(owner))
                    assertFalse(request.body.toByteArray().decodeToString().contains(owner))
                    val body = if (request.method.value == "POST") {
                        """{"ok":true,"bound":true,"verified":false}"""
                    } else """{"ok":true,"bound":false}"""
                    respond(body, headers = headersOf(HttpHeaders.ContentType, "application/json"))
                } }
                configureAniPlayer(cookies, json)
            }
        })
        try {
            assertNull(api.bgmSessionState(owner).verified)
            val bound = api.bgmUploadSession("synthetic", "example", owner)
            assertTrue(bound.bound)
            assertEquals(false, bound.verified)
            assertFalse(api.bgmUnbindSession(owner).bound)
            api.bgmEpisodeComments(7, owner)
            api.bgmPostEpisodeComment(7, "test", owner)
            api.bgmDeleteEpisodeComment(7, 42, owner)
            api.bgmRateSubject(111, 8, "", "collect", owner)
            assertEquals(List<String?>(7) { owner }, seen)
            api.bgmSessionState()
            assertNull(seen.last())
        } finally {
            api.close()
        }
    }
}
