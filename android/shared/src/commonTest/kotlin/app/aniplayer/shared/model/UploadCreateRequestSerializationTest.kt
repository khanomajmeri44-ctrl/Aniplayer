package app.aniplayer.shared.model

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

class UploadCreateRequestSerializationTest {
    private val json = Json { ignoreUnknownKeys = true }

    @Test
    fun preflightVersionSurvivesSerialization() {
        val result = json.decodeFromString<UploadPreflight>("""{"target_version":"opaque-version"}""")
        val request = UploadCreateRequest("file.mkv", 42L, 3, 2.0, 0, targetVersion = result.targetVersion)
        val fields = json.parseToJsonElement(json.encodeToString(request)).jsonObject
        assertEquals("opaque-version", fields.getValue("target_version").jsonPrimitive.content)
    }

    @Test
    fun alwaysEncodesEpisodeKindEvenWhenDefaultTv() {
        val defaultTv = UploadCreateRequest(
            filename = "Show - 01.mkv",
            size = 1024L,
            bangumiId = 7,
            episode = 1.0,
            file = 0,
        )
        val tvFields = json.parseToJsonElement(json.encodeToString(defaultTv)).jsonObject
        assertEquals("tv", tvFields.getValue("episode_kind").jsonPrimitive.content)

        val sp = defaultTv.copy(episodeKind = "sp")
        val spFields = json.parseToJsonElement(json.encodeToString(sp)).jsonObject
        assertEquals("sp", spFields.getValue("episode_kind").jsonPrimitive.content)
    }
}
