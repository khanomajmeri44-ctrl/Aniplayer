package app.aniplayer.shared.model

import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class PikPakParsingTest {
    private val json = Json { ignoreUnknownKeys = true; explicitNulls = false; coerceInputValues = true }

    @Test fun oldServerHasNoUnverifiedRollingPromise() {
        val result = json.decodeFromString<PikPakRescuePayload>(
            """{"items":[{"phase":"submitted","queue_position":3},{"phase":"error","phase_label":"提交失败"}]}"""
        )
        assertNull(result.rollingEnabled)
        assertFalse(result.hasCleanupSummary)
        assertEquals(3, result.rows.first().queuePosition)
        assertEquals(listOf("running", "failed"), result.rows.map { it.filterStatus })
    }

    @Test fun cloudCompleteWithFailedRetrievalIsNotSuccess() {
        val result = json.decodeFromString<PikPakRescuePayload>(
            """{"rolling_enabled":true,"released_videos":4,"cleanup_pending":1,"traffic":{"used_bytes":18},
                "items":[{"phase":"complete","failure":{"stage":"retrieve","code":"timeout","retry":"recovery"}},
                         {"phase":"complete","retrieve":"running","failure":null,"size":8589934592}],
                "failures":[{"phase":"retrieved","failure":{"stage":"cleanup","code":"unconfirmed"}}]}"""
        )
        assertEquals(true, result.rollingEnabled)
        assertTrue(result.hasCleanupSummary)
        assertEquals(4, result.releasedVideos)
        assertEquals(1, result.cleanupPending)
        assertEquals(8589934592L, result.items.last().size)
        assertEquals(listOf("failed", "running", "failed"), result.rows.map { it.filterStatus })
        assertEquals("recovery", result.rows.first().failure?.retry)
        assertEquals("unconfirmed", result.failures.single().failure?.code)
    }
}
