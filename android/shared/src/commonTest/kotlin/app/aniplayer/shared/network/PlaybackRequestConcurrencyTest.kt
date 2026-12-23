package app.aniplayer.shared.network

import io.ktor.client.HttpClient
import io.ktor.client.engine.mock.MockEngine
import io.ktor.client.engine.mock.respond
import io.ktor.http.ContentType
import io.ktor.http.HttpHeaders
import io.ktor.http.headersOf
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.test.*

class PlaybackRequestConcurrencyTest {
    @Test fun oldEpisodeMetadataDoesNotBlockNewEpisode() = runTest { verifyIndependentEpisodes(false) }
    @Test fun oldEpisodeSubtitleCatalogDoesNotBlockNewEpisode() = runTest { verifyIndependentEpisodes(true) }

    @Test fun uploadedSubtitleInvalidatesOnlyItsCatalog() = runTest {
        var gets = 0; var uploads = 0
        val api = AniPlayerApi("https://media.example/", InMemorySecureCookieStore(), httpClientFactory = { cookies, json ->
            HttpClient(MockEngine) {
                engine { addHandler { request ->
                    val body = if (request.url.encodedPath.endsWith("upload")) { uploads++; "{}" }
                    else { gets++; """{"subtitles":[{"id":"$uploads"}]}""" }
                    respond(body, headers = headersOf(HttpHeaders.ContentType, ContentType.Application.Json.toString()))
                } }
                configureAniPlayer(cookies, json)
            }
        })
        try {
            assertEquals("0", api.subtitles(1, 1.0, 0).subtitles.single().id)
            api.subtitles(1, 2.0, 0)
            api.uploadSubtitle(1, 1.0, 0, "new.vtt", byteArrayOf(1))
            assertEquals("1", api.subtitles(1, 1.0, 0).subtitles.single().id)
            assertEquals("0", api.subtitles(1, 2.0, 0).subtitles.single().id)
            assertEquals(3, gets)
        } finally { api.close() }
    }

    @Test fun sessionClearAndUnauthorizedInvalidateBothPlaybackCatalogs() = runTest {
        var metadataGets = 0; var subtitleGets = 0
        val api = AniPlayerApi("https://media.example/", InMemorySecureCookieStore(), httpClientFactory = { cookies, json ->
            HttpClient(MockEngine) {
                engine { addHandler { request ->
                    when (request.url.encodedPath) {
                        "/api/video/meta" -> { metadataGets++; respond("{}", headers = headersOf(HttpHeaders.ContentType, "application/json")) }
                        "/api/subtitles" -> { subtitleGets++; respond("{}", headers = headersOf(HttpHeaders.ContentType, "application/json")) }
                        else -> respond("{}", io.ktor.http.HttpStatusCode.Unauthorized, headersOf(HttpHeaders.ContentType, "application/json"))
                    }
                } }
                configureAniPlayer(cookies, json)
            }
        })
        try {
            suspend fun load() { api.videoMeta(1, 1.0, 0); api.subtitles(1, 1.0, 0) }
            load(); load(); assertEquals(1, metadataGets); assertEquals(1, subtitleGets)
            api.clearSession(); load(); assertEquals(2, metadataGets); assertEquals(2, subtitleGets)
            assertFailsWith<app.aniplayer.shared.model.AniPlayerException.Http> { api.authState() }
            load(); assertEquals(3, metadataGets); assertEquals(3, subtitleGets)
        } finally { api.close() }
    }

    private suspend fun verifyIndependentEpisodes(subtitles: Boolean) = kotlinx.coroutines.coroutineScope {
        val started = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val api = AniPlayerApi("https://media.example/", InMemorySecureCookieStore(), httpClientFactory = { cookies, json ->
            HttpClient(MockEngine) {
                engine {
                    dispatcher = kotlinx.coroutines.Dispatchers.Unconfined
                    addHandler { request ->
                        val episode = requireNotNull(request.url.parameters["episode"])
                        if (episode == "1") { started.complete(Unit); release.await() }
                        respond(if (subtitles) """{"subtitles":[{"id":"$episode"}]}""" else """{"episode":$episode}""",
                            headers = headersOf(HttpHeaders.ContentType, ContentType.Application.Json.toString()))
                    }
                }
                configureAniPlayer(cookies, json)
            }
        })
        val old = async { if (subtitles) api.subtitles(1, 1.0, 0) else api.videoMeta(1, 1.0, 0) }
        started.await()
        val current = async { if (subtitles) api.subtitles(1, 2.0, 0) else api.videoMeta(1, 2.0, 0) }
        val result = withTimeoutOrNull(1000) { current.await() }
        release.complete(Unit)
        old.await(); current.await(); api.close()
        assertNotNull(result, "A slow previous episode must not serialize a different current episode")
        if (subtitles) assertEquals("2", (result as app.aniplayer.shared.model.SubtitlesPayload).subtitles.single().id)
        else assertEquals(2.0, (result as app.aniplayer.shared.model.VideoMeta).episode)
    }
}
