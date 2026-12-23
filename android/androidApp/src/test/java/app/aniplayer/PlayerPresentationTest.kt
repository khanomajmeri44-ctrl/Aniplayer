package app.aniplayer

import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.ui.playback.forPlayerScreen
import app.aniplayer.ui.playback.frozenFrameSource
import app.aniplayer.ui.playback.timelineSnapshot
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test

class PlayerPresentationTest {
    private val ready = PlaybackViewState.Ready(
        request = PlaybackRequest(42, 3.0, 0, "Example"),
        source = PlaybackSource("https://example.test/video.mp4", 0.0, 1_200.0, false),
        positionSeconds = 30.0,
        durationSeconds = 1_200.0,
        bufferedSeconds = 60.0,
        playing = true,
        buffering = false,
        volume = 0.8f,
        muted = false,
    )

    @Test
    fun timelineSamplesProduceOneScreenSnapshot() = runBlocking {
        val snapshots = flowOf(
            ready,
            ready.copy(positionSeconds = 30.25),
            ready.copy(bufferedSeconds = 65.0),
            ready.copy(durationSeconds = 1_201.0),
        ).map { it.forPlayerScreen() }.distinctUntilChanged().toList()

        assertEquals("timeline updates must not invalidate the screen", 1, snapshots.size)
    }

    @Test
    fun playbackCommandsAndSessionChangesRemainVisibleToScreen() {
        val changedStates = listOf(
            ready.copy(request = ready.request.copy(episode = 4.0)),
            ready.copy(source = ready.source.copy(url = "https://example.test/other.mp4")),
            ready.copy(playing = false),
            ready.copy(buffering = true),
            ready.copy(rebuilding = true),
            ready.copy(volume = 0.2f),
            ready.copy(muted = true),
            ready.copy(playbackRate = 3f),
        )
        for (changed in changedStates) {
            assertNotEquals("a playback command/session change disappeared", ready.forPlayerScreen(), changed.forPlayerScreen())
        }
    }

    @Test
    fun loadingErrorAndIdleRetainTheirPayloads() {
        val loading = PlaybackViewState.Loading(ready.request, "Preparing")
        val error = PlaybackViewState.Error(ready.request, "Cannot play")
        assertSame(loading, loading.forPlayerScreen())
        assertSame(error, error.forPlayerScreen())
        assertSame(PlaybackViewState.Idle, PlaybackViewState.Idle.forPlayerScreen())
    }

    @Test
    fun frozenFrameReusesOnlyThePreviousFrameOfTheSameTitle() {
        val loading = PlaybackViewState.Loading(ready.request, "Preparing")
        assertSame(ready, frozenFrameSource(ready, loading))
        assertNull(frozenFrameSource(ready, PlaybackViewState.Loading(ready.request.copy(bangumiId = 43), "Preparing")))
        assertNull(frozenFrameSource(null, loading))
    }

    @Test
    fun timelineConsumerKeepsAbsoluteProgressAfterSeekWhilePaused() {
        val snapshot = ready.copy(
            positionSeconds = 800.0,
            bufferedSeconds = 805.0,
            playing = false,
            source = ready.source.copy(sourceStartSeconds = 700.0),
        ).timelineSnapshot()!!
        assertEquals(800.0, snapshot.positionSeconds, 0.0)
        assertEquals(1_200.0, snapshot.durationSeconds, 0.0)
        assertEquals(805.0, snapshot.bufferedSeconds, 0.0)
        assertNull(PlaybackViewState.Loading(ready.request, "Preparing").timelineSnapshot())
    }
}
