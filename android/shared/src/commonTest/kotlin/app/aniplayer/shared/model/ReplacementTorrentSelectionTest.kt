package app.aniplayer.shared.model

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

class ReplacementTorrentSelectionTest {
    private val json = Json { ignoreUnknownKeys = true }

    @Test
    fun requiresAnExactFileForAnAmbiguousReleaseAndCarriesEveryManifest() {
        val preview = json.decodeFromString<ReplacementPreviewPayload>(
            """{"torrent_files":[
              {"episode":9,"token":"t1","files":[{"path":"EP09 TV.mkv","size":100},{"path":"EP09 无修.mkv","size":200}]},
              {"episode":10,"token":"t2","files":[{"path":"EP10.mkv","size":200}]},
              {"episode":11,"token":"t3","unavailable":true,"files":[]}
            ]}""",
        )
        val manifests = preview.torrentFiles
        assertNull(replacementTorrentChoices(manifests, emptyMap(), true))
        assertNull(replacementTorrentChoices(manifests, mapOf("t1" to "stale filename.mkv"), true))
        val choice = mapOf("t1" to "EP09 无修.mkv")
        assertNull(replacementTorrentChoices(manifests, choice, false))
        val selected = requireNotNull(replacementTorrentChoices(manifests, choice, true))
        assertEquals(listOf("t1", "t2", "t3"), selected.map { it.token })
        assertEquals(listOf("EP09 无修.mkv", null, null), selected.map { it.path })
        val request = ReplacementDownloadRequest(
            bangumiId = 42, episodes = listOf(9.0, 10.0, 11.0),
            episodeKind = "sp", torrentChoices = selected,
        )
        val fields = json.parseToJsonElement(json.encodeToString(request)).jsonObject
        assertEquals("sp", fields.getValue("episode_kind").jsonPrimitive.content)
        val encodedChoices = fields.getValue("torrent_choices").jsonArray
        assertEquals("EP09 无修.mkv", encodedChoices.first().jsonObject.getValue("path").jsonPrimitive.content)
        assertFalse(encodedChoices.last().jsonObject.containsKey("path"))
    }

    @Test
    fun toleratesOlderServersWithoutManifestFieldsAndRequestsFileInspectionExplicitly() {
        val legacy = json.decodeFromString<ReplacementPreviewPayload>("""{"submitted":[{"episode":9}]}""")
        assertEquals(emptyList(), replacementTorrentChoices(legacy.torrentFiles, emptyMap(), false))
        val request = ReplacementDownloadRequest(bangumiId = 42, dryRun = true, inspectFiles = true, episodeKind = "tv")
        val fields = json.parseToJsonElement(json.encodeToString(request)).jsonObject
        assertEquals("true", fields.getValue("inspect_files").jsonPrimitive.content)
        assertEquals("tv", fields.getValue("episode_kind").jsonPrimitive.content)
        assertTrue(legacy.submitted.isNotEmpty())
    }
}
