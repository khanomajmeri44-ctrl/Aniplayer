package app.aniplayer.shared.playback

import app.aniplayer.shared.model.WatchProgress
import kotlin.test.Test
import kotlin.test.assertEquals

class PlaybackCoordinatorTest {
    @Test
    fun resumesIncompleteEpisodeFromSavedPosition() {
        val progress = WatchProgress(position = 315.5, duration = 1_400.0)
        assertEquals(315.5, PlaybackCoordinator.resumePosition(progress, 1_400.0))
    }

    @Test
    fun completedOrNearEndEpisodeStartsFromBeginning() {
        assertEquals(0.0, PlaybackCoordinator.resumePosition(WatchProgress(position = 100.0, duration = 1_000.0, completed = true), 1_000.0))
        assertEquals(0.0, PlaybackCoordinator.resumePosition(WatchProgress(position = 950.0, duration = 1_000.0), 1_000.0))
    }
}
