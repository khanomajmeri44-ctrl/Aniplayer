package app.aniplayer.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.v2.createComposeRule
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.PlaybackMediaKey
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.store.DetailViewState
import app.aniplayer.ui.screens.DetailPlaybackPrewarm
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.awaitCancellation
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

class DetailPlaybackPrewarmTest {
    @get:Rule val compose = createComposeRule()
    private val episodes = listOf(EpisodeMedia(episode = 1.0, playable = true),
        EpisodeMedia(episode = 2.0, file = 1, playable = true))
    private val pending = DetailViewState.Content(7, EpisodeCatalog(items = episodes), historyReady = false)
    private val ready = pending.copy(historyReady = true, watchProgress = listOf(
        WatchProgress(bangumiId = 7, episode = 2.0, file = 1, position = 30.0, duration = 240.0)))

    @Test fun delayedHistoryStartsOnlyRealTargetAndProgressRefreshDoesNotRestart() {
        var content by mutableStateOf(pending)
        val starts = CopyOnWriteArrayList<PlaybackMediaKey>()
        compose.setContent { DetailPlaybackPrewarm(content) { starts += it } }
        compose.runOnIdle { assertEquals(0, starts.size); content = ready }
        compose.waitUntil { starts.size == 1 }
        compose.runOnIdle {
            assertEquals(listOf(PlaybackMediaKey(7, 2.0, 1, "tv")), starts.toList())
            content = ready.copy(watchProgress = ready.watchProgress.map { it.copy(position = 80.0) })
        }
        compose.runOnIdle { assertEquals(1, starts.size) }
    }

    @Test fun seasonChangeAndTargetInvalidationCancelTheirOwners() {
        var content by mutableStateOf<DetailViewState.Content?>(ready)
        val starts = CopyOnWriteArrayList<PlaybackMediaKey>()
        val stops = CopyOnWriteArrayList<PlaybackMediaKey>()
        compose.setContent {
            DetailPlaybackPrewarm(content) { target ->
                starts += target
                try { awaitCancellation() } finally { stops += target }
            }
        }
        compose.waitUntil { starts.size == 1 }
        compose.runOnIdle { content = ready.copy(bangumiId = 8) }
        compose.waitUntil { starts.size == 2 && stops.size == 1 }
        compose.runOnIdle {
            assertEquals(listOf(PlaybackMediaKey(7, 2.0, 1, "tv")), stops.toList())
            assertEquals(PlaybackMediaKey(8, 2.0, 1, "tv"), starts.last())
            content = null
        }
        compose.waitUntil { stops.size == 2 }
        compose.runOnIdle { assertEquals(starts.toList(), stops.toList()) }
    }

    @Test fun switchingKindAtSameNumberAndFileReplacesThePrewarmOwner() {
        val both = ready.copy(catalog = EpisodeCatalog(items = episodes + episodes.last().copy(kind = "sp")))
        var content by mutableStateOf(both)
        val starts = CopyOnWriteArrayList<PlaybackMediaKey>()
        val stops = CopyOnWriteArrayList<PlaybackMediaKey>()
        compose.setContent {
            DetailPlaybackPrewarm(content) { target ->
                starts += target
                try { awaitCancellation() } finally { stops += target }
            }
        }
        compose.waitUntil { starts.size == 1 }
        compose.runOnIdle {
            content = both.copy(watchProgress = both.watchProgress.map { it.copy(episodeKind = "sp") })
        }
        compose.waitUntil { starts.size == 2 && stops.size == 1 }
        compose.runOnIdle {
            assertEquals(PlaybackMediaKey(7, 2.0, 1, "tv"), stops.single())
            assertEquals(PlaybackMediaKey(7, 2.0, 1, "sp"), starts.last())
        }
    }

    @Test fun leavingCompositionCancelsTheOwnedRequest() {
        var visible by mutableStateOf(true)
        val starts = CopyOnWriteArrayList<PlaybackMediaKey>()
        val stops = CopyOnWriteArrayList<PlaybackMediaKey>()
        compose.setContent {
            if (visible) DetailPlaybackPrewarm(ready) { target ->
                starts += target
                try { awaitCancellation() } finally { stops += target }
            }
        }
        compose.waitUntil { starts.size == 1 }
        compose.runOnIdle { visible = false }
        compose.waitUntil { stops.size == 1 }
        compose.runOnIdle {
            assertEquals(listOf(PlaybackMediaKey(7, 2.0, 1, "tv")), starts.toList())
            assertEquals(starts.toList(), stops.toList())
        }
    }
}
