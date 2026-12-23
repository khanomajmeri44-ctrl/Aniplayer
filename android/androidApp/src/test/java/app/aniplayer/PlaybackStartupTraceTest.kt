package app.aniplayer

import app.aniplayer.playback.PlaybackStartupRecorder
import org.junit.Assert.*
import org.junit.Test

class PlaybackStartupTraceTest {
    @Test fun clickRemainsZeroWhenClockAdvancesDuringRecorderSetup() {
        var now = 1000L
        val events = mutableListOf<Map<String, Any>>()
        val recorder = PlaybackStartupRecorder({ now++ }) { events += it }
        val session = recorder.begin(1, 11.0, 0)
        assertEquals(1000L, events.single()["click_at_ms"])
        assertEquals(0L, events.single()["elapsed_ms"])
        now = 1350L
        session.prepare(0.0, 0.0, true, true)
        assertEquals(350L, events.last()["elapsed_ms"])
    }

    @org.junit.Test fun clickAnchorDistinguishesProcessesWithSameSessionSequence() {
        val first = mutableListOf<Map<String, Any>>()
        val second = mutableListOf<Map<String, Any>>()
        PlaybackStartupRecorder({ 1000L }, { first += it }).begin(1, 1.0, 0)
        PlaybackStartupRecorder({ 2000L }, { second += it }).begin(1, 1.0, 0)
        org.junit.Assert.assertEquals(1000L, first.single()["click_at_ms"])
        org.junit.Assert.assertEquals(2000L, second.single()["click_at_ms"])
    }

    @Test fun clickUsesMonotonicClockAndOldSessionCannotPublishIntoNewClick() {
        var now = 1000L
        val events = mutableListOf<Map<String, Any>>()
        val recorder = PlaybackStartupRecorder({ now }) { events += it }
        val old = recorder.begin(1, 1.0, 0)
        now = 1100; old.mark("prepare")
        now = 2000; val fresh = recorder.begin(2, 1.0, 0)
        old.mark("first_frame")
        now = 2200; fresh.mark("first_frame")
        assertEquals(listOf("click", "prepare", "click", "first_frame"), events.map { it["stage"] })
        assertEquals(200L, events.last()["elapsed_ms"])
        assertEquals(2, events.last()["bangumi_id"])
    }
    @Test fun prepareIdentityRejectsLateSourceEventsAndExitStopsTrace() {
        var now = 0L
        val events = mutableListOf<Map<String, Any>>()
        val recorder = PlaybackStartupRecorder({ now }) { events += it }
        val session = recorder.begin(1, 2.0, 0)
        val first = session.prepare(600.0, 605.0, true, true)
        val second = session.prepare(900.0, 905.0, true, true)
        now = 500; first.mark("first_frame"); second.mark("first_frame")
        recorder.end(); second.mark("position")
        assertEquals(listOf("click", "prepare", "prepare", "first_frame"), events.map { it["stage"] })
        assertEquals(2, events.last()["prepare_id"])
        assertEquals(605.0, events[1]["resume_seconds"])
    }
    @Test fun matchingRequiresExactEpisodeAndFile() {
        val recorder = PlaybackStartupRecorder({ 0L }) {}
        recorder.begin(1, 2.0, 3)
        assertNotNull(recorder.matching(1, 2.0, 3))
        assertNull(recorder.matching(1, 2.0, 4))
        assertNull(recorder.matching(2, 2.0, 3))
    }
}
