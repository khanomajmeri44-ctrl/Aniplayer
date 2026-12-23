package app.aniplayer

import app.aniplayer.shared.model.PlaybackMediaKey
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.store.DetailViewState
import app.aniplayer.ui.screens.detailPrewarmTarget
import app.aniplayer.ui.screens.cardTitle
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class DetailPrewarmTargetTest {
    private val episodes = listOf(
        EpisodeMedia(episode = 1.0, playable = true),
        EpisodeMedia(episode = 2.0, file = 1, playable = true),
    )
    private val pending = DetailViewState.Content(7, EpisodeCatalog(items = episodes), historyReady = false)

    @Test fun unknownHistoryDoesNotWarmTheFirstEpisode() {
        assertNull(detailPrewarmTarget(pending))
    }

    @Test fun freshHistoryWarmsTheActualFile() {
        val ready = pending.copy(historyReady = true, watchProgress = listOf(
            WatchProgress(bangumiId = 7, episode = 2.0, file = 1, position = 30.0, duration = 240.0)))
        assertEquals(PlaybackMediaKey(7, 2.0, 1, "tv"), detailPrewarmTarget(ready))
        assertEquals(PlaybackMediaKey(8, 2.0, 1, "tv"), detailPrewarmTarget(ready.copy(bangumiId = 8)))
    }

    @Test fun confirmedEmptyHistoryMayWarmTheFirstPlayableEpisode() {
        assertEquals(PlaybackMediaKey(7, 1.0, 0, "tv"), detailPrewarmTarget(pending.copy(historyReady = true)))
    }

    @Test fun sameNumberSpecialPrewarmsItsOwnSourceAndKeepsItsNextEpisode() {
        val mixed = episodes + episodes.map { it.copy(kind = "sp") }
        val history = WatchProgress(bangumiId = 7, episode = 1.0, episodeKind = "sp", position = 30.0, duration = 240.0)
        val ready = pending.copy(historyReady = true, catalog = EpisodeCatalog(items = mixed), watchProgress = listOf(history))
        assertEquals(PlaybackMediaKey(7, 1.0, 0, "sp"), detailPrewarmTarget(ready))
        assertEquals(PlaybackMediaKey(7, 2.0, 1, "sp"), detailPrewarmTarget(ready.copy(watchProgress = listOf(history.copy(completed = true)))))
        assertEquals("sp", ready.catalog.nextPlayableEpisode(1.0, "sp")?.kind)
        assertEquals("tv", ready.catalog.nextPlayableEpisode(1.0)?.kind)
    }

    @Test fun absentOrUnplayableCatalogDoesNotWarmAnything() {
        assertNull(detailPrewarmTarget(null))
        assertNull(detailPrewarmTarget(pending.copy(historyReady = true, catalog = EpisodeCatalog())))
    }

    @Test fun displayNumbersAndFallbackTitlesDoNotRepeatTheSameLabel() {
        val row = EpisodeMedia(episode = 12.0, displayEpisode = 2.0)
        assertEquals("第 2 集", row.copy(name = "第 2 集").cardTitle)
        assertEquals("2 故事", row.copy(name = "故事").cardTitle)
        assertEquals("SP 2", row.copy(kind = "sp", name = "SP 2").cardTitle)
        assertEquals("SP 2 花絮", row.copy(kind = "sp", name = "花絮").cardTitle)
    }
}
