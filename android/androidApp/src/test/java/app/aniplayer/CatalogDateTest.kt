package app.aniplayer

import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.EpisodeStatus
import app.aniplayer.ui.screens.nextUnairedDate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class CatalogDateTest {
    @Test fun nextUpdateIgnoresAlreadyAiredMissingAndDownloadingEpisodes() {
        val work = CatalogItem(episodeStatuses = listOf(
            EpisodeStatus(episode = 1.0, status = "missing", officialAirdate = "2026-09-20"),
            EpisodeStatus(episode = 2.0, status = "downloading", officialAirdate = "2026-10-01"),
            EpisodeStatus(episode = 3.0, status = "not_aired", officialAirdate = "2026-10-05"),
        ))
        assertEquals("10/05", nextUnairedDate(work))
    }

    @Test fun airedResourceShortageDoesNotBecomeNextUpdate() {
        assertNull(nextUnairedDate(CatalogItem(episodeStatuses = listOf(EpisodeStatus(status = "missing", officialAirdate = "2026-09-20")))))
    }
}
