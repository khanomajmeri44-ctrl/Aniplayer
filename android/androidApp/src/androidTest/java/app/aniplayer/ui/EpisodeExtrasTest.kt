package app.aniplayer.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.ui.Modifier
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.shared.store.DetailViewState
import app.aniplayer.ui.screens.DetailContent
import app.aniplayer.ui.theme.AniPlayerTheme
import org.junit.After
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test

class EpisodeExtrasTest {
    @get:Rule val compose = createComposeRule()
    private val fixture = CatalogInteractionFixture()
    private var client: AniPlayerClient? = null
    private val id = mutableIntStateOf(42)

    @After fun close() { client?.close(); fixture.close() }

    private fun show(url: String) {
        val app = AniPlayerClient(url, InMemorySecureCookieStore(), CatalogFixturePlayer, allowInsecureHttp = true)
        client = app
        val catalog = EpisodeCatalog(items = listOf(EpisodeMedia(episode = 1.0, playable = true)))
        compose.setContent {
            AniPlayerTheme {
                Box(Modifier.safeDrawingPadding()) {
                    DetailContent(app, DetailViewState.Content(id.intValue, catalog), {}, {}, { error("正片不应被触发") })
                }
            }
        }
        compose.waitUntil(10000) { compose.onAllNodesWithText("附加资源").fetchSemanticsNodes().isNotEmpty() }
    }

    @Test fun collapsedExtrasKeepStandaloneContentVisibleAndResetOnSwitch() {
        fixture.extras = """{"items":[
            {"id":"${"a".repeat(64)}","name":"After Story.mkv","group":"OVA","size":304087040,"duration":1440},
            {"id":"${"b".repeat(64)}","name":"PV01.mp4","group":"PV / CM"},
            {"id":"${"c".repeat(64)}","name":"Track.flac","group":"CD","audio":true}]}"""
        show(fixture.url)
        compose.onNodeWithText("After Story.mkv").assertIsDisplayed()
        compose.onNodeWithText("PV01.mp4").assertDoesNotExist()
        compose.onNodeWithText("附加资源").performClick()
        compose.onNodeWithText("PV01.mp4").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("CD 1").performClick()
        compose.onNodeWithText("Track.flac").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("PV01.mp4").assertDoesNotExist()
        compose.runOnIdle { id.intValue = 43 }
        compose.onNodeWithText("附加资源").assertDoesNotExist()
    }

    // Optional emulator-only integration with a local fixture serving one PV and one CD track.
    @Test fun loopbackMedia3Playback() {
        assumeTrue(InstrumentationRegistry.getArguments().getString("localBonus") == "true")
        show("http://10.0.2.2:5260/")
        compose.onNodeWithText("附加资源").performClick()
        for (name in listOf("PV01", "Dawn.flac")) {
            if (name == "Dawn.flac") compose.onNodeWithText("CD 1").performClick()
            compose.onNodeWithText(name, substring = true).performScrollTo().performClick()
            val playing = SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, "播放中")
            compose.waitUntil(15000) { compose.onAllNodes(playing).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("关闭").performClick()
            compose.onAllNodes(playing).assertCountEquals(0)
        }
    }
}
