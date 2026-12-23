package app.aniplayer.shared.network

import app.aniplayer.shared.model.CreateWatchRoomRequest
import app.aniplayer.shared.model.MoveWatchRoomRequest
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.WatchProgressUpdate
import app.aniplayer.shared.model.WatchRoom
import app.aniplayer.shared.store.WatchRoomStore
import io.ktor.client.HttpClient
import io.ktor.client.engine.mock.MockEngine
import io.ktor.client.engine.mock.respond
import io.ktor.client.engine.mock.toByteArray
import io.ktor.http.HttpHeaders
import io.ktor.http.Url
import io.ktor.http.headersOf
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotEquals
import kotlin.test.assertTrue

class EpisodeKindTransportTest {
    @Test fun duplicateNumbersKeepSeparateCatalogsAndSendKindToEveryService() = runTest {
        val requests = mutableListOf<Url>()
        val posted = mutableMapOf<String, String>()
        val api = AniPlayerApi("https://example.test/", InMemorySecureCookieStore(), httpClientFactory = { cookies, json ->
            HttpClient(MockEngine) {
                engine { addHandler { request ->
                    val url = request.url
                    val path = url.encodedPath
                    requests.add(url)
                    val kind = url.parameters["kind"] ?: "tv"
                    if (request.method.value in listOf("POST", "PUT") && !path.endsWith("/upload")) {
                        posted[path] = request.body.toByteArray().decodeToString()
                    }
                    val body = when {
                        path.endsWith("/subtitles") -> """{"subtitles":[{"id":"$kind"}]}"""
                        path.contains("watch-rooms") -> """{"room":{"id":"room","episode_kind":"sp"}}"""
                        path.endsWith("watch-progress") -> """{"item":{"episode_kind":"sp"}}"""
                        else -> "{}"
                    }
                    respond(body, headers = headersOf(HttpHeaders.ContentType, "application/json"))
                } }
                configureAniPlayer(cookies, json)
            }
        })
        try {
            repeat(2) {
                for (kind in listOf("tv", "sp")) {
                    api.videoMeta(7, 2.5, 3, kind)
                    assertEquals(kind, api.subtitles(7, 2.5, 3, kind).subtitles.single().id)
                }
            }
            assertEquals(4, requests.size)
            api.uploadSubtitle(7, 2.5, 3, "file.srt", byteArrayOf(1), "sp")
            api.subtitles(7, 2.5, 3)
            api.subtitles(7, 2.5, 3, "sp")
            assertEquals(listOf("/api/subtitles/upload", "/api/subtitles"), requests.drop(4).map { it.encodedPath })
            api.selectedSubtitles(7, 2.5, 3, "selected", "sp")
            assertEquals("selected", requests.last().parameters["source_version"])
            api.danmaku(7, 2.5, 3, "sp")
            assertTrue(requests.drop(2).all { it.parameters["kind"] == "sp" })
            api.aiSubsStatus(7, 2.5, 3, "sp")
            api.hardsubStatus(7, 2.5, 3, "sp")
            assertTrue(requests.takeLast(2).all { it.parameters["episode_kind"] == "sp" })
            api.aiSubsSubmit(7, 2.5, 3, episodeKind = "sp")
            api.hardsubSubmit(7, 2.5, 3, episodeKind = "sp")
            assertEquals("sp", api.saveWatchProgress(WatchProgressUpdate(7, 2.5, 3, 3.0, 99.0, "sp")).item.episodeKind)
            assertEquals("sp", api.createWatchRoom(CreateWatchRoomRequest("room", "test", 7, 2.5, 3, "sp")).room.episodeKind)
            api.moveWatchRoom("room", MoveWatchRoomRequest(7, 2.5, 3, episodeKind = "sp"))
            api.danmuPlayMatch(PlaybackRequest(7, 2.5, 3, "", episodeKind = "sp").mediaKey)
            assertEquals(6, posted.size)
            val target = posted.getValue("/api/v1/danmaku/danmu/match")
            assertEquals("7", Json.parseToJsonElement(target).jsonObject["bangumi_id"]?.jsonPrimitive?.content)
            for (body in posted.values) {
                val fields = Json.parseToJsonElement(body).jsonObject
                assertEquals("sp", fields["episode_kind"]?.jsonPrimitive?.content)
                assertEquals("2.5", fields["episode"]?.jsonPrimitive?.content)
                assertEquals("3", fields["file"]?.jsonPrimitive?.content)
            }
            val url = api.subtitleVttUrl(7, 2.5, 3, "lyrics", 0.0, 1.0, 2, 100, "sp")
            assertEquals("sp", Url(url).parameters["kind"])
            assertEquals("sp", Url(api.directVideoUrl(7, 2.5, 3, "sp")).parameters["kind"])
        } finally {
            api.close()
        }
    }

    @Test fun roomProtocolOnlyExtendsTheLegacyTupleForSpecials() {
        val room = WatchRoom(bangumiId = 42, episode = 1.0, file = 0)
        val special = room.copy(episodeKind = "sp")
        val request = PlaybackRequest(42, 1.0, 0, "episode", episodeKind = "sp")
        assertNotEquals(room.mediaKey, request.mediaKey)
        assertEquals(special.mediaKey, request.mediaKey)
        assertEquals(special.mediaKey, WatchRoomStore.AttachedPlayback(42, 1.0, 0, episodeKind = "sp").mediaKey)
        fun media(target: WatchRoom) = Json.parseToJsonElement(
            WatchRoomMessages.encodeHostState(4.0, 85.0, true, false, 1.0, target),
        ).jsonObject.getValue("media").jsonArray.map { it.jsonPrimitive.content }
        assertEquals(listOf("42", "1.0", "0"), media(room))
        assertEquals(media(room) + "sp", media(special))
        val welcome = WatchRoomMessages.parse("""{"type":"room","room":{"id":"a","episode_kind":"sp"}}""")
        assertEquals("sp", (welcome as WatchRoomServerMessage.Room).room.episodeKind)
    }
}
