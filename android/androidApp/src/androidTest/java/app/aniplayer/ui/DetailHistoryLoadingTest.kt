package app.aniplayer.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.store.DetailViewState
import app.aniplayer.ui.screens.DetailHero
import app.aniplayer.ui.theme.AniPlayerTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

class DetailHistoryLoadingTest {
    @get:Rule val compose = createComposeRule()
    private val first = EpisodeMedia(episode = 1.0, playable = true)
    private val second = EpisodeMedia(episode = 2.0, playable = true)
    private val pending = DetailViewState.Content(7, EpisodeCatalog(items = listOf(first, second)), historyReady = false)

    @Test
    fun unknownHistoryDoesNotOfferFirstEpisodeResume() {
        val launches = mutableListOf<EpisodeMedia>()
        compose.setContent {
            AniPlayerTheme { DetailHero(CatalogItem(id = 7, title = "Example"), false, pending, {}, { launches += it }) }
        }
        compose.onNodeWithText("读取进度…").assertIsNotEnabled()
        assertEquals(0, launches.size)
    }

    @Test
    fun historyArrivalEnablesActualResumeEpisode() {
        var content by mutableStateOf(pending)
        val launches = mutableListOf<EpisodeMedia>()
        compose.setContent {
            AniPlayerTheme { DetailHero(CatalogItem(id = 7, title = "Example"), false, content, {}, { launches += it }) }
        }
        compose.runOnIdle {
            content = pending.copy(historyReady = true, watchProgress = listOf(
                WatchProgress(bangumiId = 7, episode = 2.0, position = 30.0, duration = 240.0)))
        }
        compose.onNodeWithText("继续播放 第 2 集").performClick()
        assertEquals(listOf(second), launches)
    }
}
