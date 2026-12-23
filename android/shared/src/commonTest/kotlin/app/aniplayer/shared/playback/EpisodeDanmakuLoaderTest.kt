package app.aniplayer.shared.playback

import app.aniplayer.shared.model.DanmakuPayload
import app.aniplayer.shared.model.PlaybackRequest
import kotlinx.coroutines.*
import kotlinx.coroutines.test.*
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class EpisodeDanmakuLoaderTest {
    @Test fun loadingAlreadyHasTheEpisodeIdentity() {
        val req = PlaybackRequest(1, 2.0, 3, "episode")
        assertEquals(req, episodeRequest(PlaybackViewState.Loading(req, "loading")))
        assertNull(episodeRequest(PlaybackViewState.Idle))
        assertNull(episodeRequest(PlaybackViewState.Error(req, "failed")))
    }
    @Test fun fetchBeginsWithoutWaitingForVideoReadyAndPollsMatchedToReady() = runTest {
        var calls = 0
        val loader = loader(backgroundScope) { calls++; DanmakuPayload(state = if (calls == 1) "matched" else "ready") }
        loader.setEnabled(true); runCurrent()
        assertEquals("matched", loader.payload.value?.state)
        advanceTimeBy(2001); runCurrent()
        assertEquals(2, calls); assertEquals("ready", loader.payload.value?.state)
        loader.retryAfterReady(); runCurrent(); assertEquals(2, calls)
        loader.close()
    }
    @Test fun disabledAndClosedLoaderCancelInflightFetchAndDoNotPublishLateData() = runTest {
        var cancelled = false
        val loader = loader(backgroundScope) {
            try { delay(10000) } catch (e: CancellationException) { cancelled = true; throw e }
            DanmakuPayload()
        }
        loader.setEnabled(true); runCurrent(); loader.setEnabled(false); runCurrent()
        assertTrue(cancelled); assertNull(loader.payload.value)
        loader.close(); loader.setEnabled(true); advanceTimeBy(10001); runCurrent()
        assertNull(loader.payload.value)
    }
    @Test fun pendingManualMatchContinuesPollingAndLatestActionWins() = runTest {
        var matched = false; var callbacks = 0
        val loader = EpisodeDanmakuLoader(backgroundScope,
            fetch = { DanmakuPayload(state = if (matched) "ready" else "needs_selection") },
            refresh = { delay(10000); DanmakuPayload(state = "unmatched") },
            choose = { matched = true; DanmakuPayload(state = "matched") },
        )
        loader.setEnabled(true); runCurrent()
        loader.refresh { callbacks++ }; runCurrent()
        loader.choose(123) { callbacks++ }; runCurrent()
        assertEquals("ready", loader.payload.value?.state)
        assertEquals(1, callbacks)
        loader.close()
    }
    @Test fun sixNetworkFailuresStopPollingAndReadyTransitionCanRetry() = runTest {
        var calls = 0; var fail = true
        val loader = loader(backgroundScope) { calls++; if (fail) error("offline"); DanmakuPayload() }
        loader.setEnabled(true); runCurrent()
        repeat(5) { advanceTimeBy(2001); runCurrent() }
        assertEquals(6, calls)
        fail = false; loader.retryAfterReady(); runCurrent()
        assertEquals("ready", loader.payload.value?.state); assertEquals(7, calls)
        loader.close()
    }
    @Test fun transientManualRefreshFailureDoesNotAbandonPendingPoll() = runTest {
        var calls = 0
        val loader = EpisodeDanmakuLoader(backgroundScope,
            fetch = { calls++; DanmakuPayload(state = if (calls == 1) "matched" else "ready") },
            refresh = { error("temporary refresh failure") }, choose = { DanmakuPayload() },
        )
        loader.setEnabled(true); runCurrent()
        loader.refresh {}; runCurrent()
        advanceTimeBy(2001); runCurrent()
        assertEquals("ready", loader.payload.value?.state)
        loader.close()
    }

    private fun loader(scope: CoroutineScope, fetch: suspend () -> DanmakuPayload) = EpisodeDanmakuLoader(
        scope, fetch, refresh = { DanmakuPayload() }, choose = { DanmakuPayload() },
    )
}
