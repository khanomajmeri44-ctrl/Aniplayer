package app.aniplayer.shared.network

import app.aniplayer.shared.model.PreferencesPatch
import io.ktor.client.HttpClient
import io.ktor.client.engine.mock.MockEngine
import io.ktor.client.engine.mock.respond
import io.ktor.client.engine.mock.toByteArray
import io.ktor.http.ContentType
import io.ktor.http.HttpHeaders
import io.ktor.http.headersOf
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class UiFontApiTest {
    @Test fun uploadHasAnExplicitNameAndDefaultIsAnExplicitAccountScopedPatch() = runTest {
        val requests = mutableListOf<Triple<String, String?, ByteArray>>()
        val api = AniPlayerApi(
            baseUrl = "https://anime.example/media/",
            secureCookieStore = InMemorySecureCookieStore(),
            httpClientFactory = { cookies, json ->
                HttpClient(MockEngine { request ->
                    requests += Triple(request.url.encodedPath, request.url.parameters["filename"], request.body.toByteArray())
                    respond("""{"ok":true}""", headers = headersOf(HttpHeaders.ContentType, ContentType.Application.Json.toString()))
                }) { configureAniPlayer(cookies, json) }
            },
        )
        try {
            val bytes = byteArrayOf(0, 1, 2, 3, 4, 5)
            api.uploadUiFont(bytes, "Book-N_2.otf")
            api.patchPreferences(PreferencesPatch(uiFont = "default", expectedUserId = "qa"))
            api.deleteUiFont("Book-N_2")
            assertEquals("/media/api/v1/ui/fonts", requests.first().first)
            assertEquals("Book-N_2.otf", requests.first().second)
            assertTrue(bytes.contentEquals(requests.first().third))
            val patch = requests[1].third.decodeToString()
            assertTrue(patch.contains(""""ui_font":"default""""))
            assertTrue(patch.contains(""""expected_user_id":"qa""""))
            assertEquals("/media/api/v1/ui/fonts/Book-N_2", requests.last().first)
            for (invalid in listOf("folder/Book.ttf", "", "Book.ttf.tmp", "../outside.ttf")) {
                assertTrue(runCatching { api.uploadUiFont(bytes, invalid) }.isFailure)
            }
            assertTrue(runCatching { api.deleteUiFont("outside/path") }.isFailure)
            assertTrue(runCatching { api.uploadUiFont(byteArrayOf(), "Tiny.ttf") }.isFailure)
            assertEquals(3, requests.size)
        } finally {
            api.close()
        }
    }
}
