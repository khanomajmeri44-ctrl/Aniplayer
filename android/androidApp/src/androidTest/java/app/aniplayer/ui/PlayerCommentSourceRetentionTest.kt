package app.aniplayer.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.CatalogBangumiTv
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.CatalogSubject
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.ui.screens.PortraitDetailSection
import app.aniplayer.ui.theme.AniPlayerTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test

/** Same-provider source changes must retain the loaded discussion in the real pager. */
class PlayerCommentSourceRetentionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var fixture: PlayerCommentsFixture
    private lateinit var client: AniPlayerClient

    @Before fun setup() {
        fixture = PlayerCommentsFixture()
        client = AniPlayerClient(fixture.url, InMemorySecureCookieStore(), CommentsFixturePlayer(), allowInsecureHttp = true)
    }

    @After fun cleanup() { client.close(); fixture.close() }

    @Test
    fun fileOnlySourceSwitchKeepsLoadedCountDraftReplyAndProviderTarget() {
        var ready by mutableStateOf(PlaybackViewState.Ready(
            request = PlaybackRequest(42, 83.0, 0, "本地番剧"),
            source = PlaybackSource("${fixture.url}never-played.mp4", 0.0, 1200.0, false),
            positionSeconds = 20.0, durationSeconds = 1200.0,
            playing = true, buffering = false, volume = 1f, muted = false,
        ))
        val item = CatalogItem(id = 42, title = "本地番剧", bangumiTv = CatalogBangumiTv(CatalogSubject(id = 900)))
        val episode = EpisodeMedia(episode = 83.0, name = "本地剧集", playable = true, officialEpisode = 21.0, displayEpisode = 6.0)
        val catalog = EpisodeCatalog(items = listOf(episode, episode.copy(file = 1)))
        compose.setContent {
            AniPlayerTheme {
                Surface(color = MaterialTheme.colorScheme.background) {
                    Column(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing)) {
                        PortraitDetailSection(client, ready, catalog, emptyMap(), item, false, false, emptyList(), true, false, {}, {}, {})
                    }
                }
            }
        }
        compose.waitUntil(15_000) { compose.onAllNodesWithText("评论").fetchSemanticsNodes().isNotEmpty() }
        assertTrue("Comments must not load before their tab is opened", fixture.requestedEpisodes.isEmpty())
        val commentTab = hasText("评论", substring = true) and SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Tab)
        compose.onNode(commentTab).performClick()
        compose.waitUntil(15_000) { compose.onAllNodesWithText("评论 · 3").fetchSemanticsNodes().isNotEmpty() }
        compose.waitUntil(15_000) { compose.onAllNodesWithText("纸飞机").fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodesWithText("回复")[0].performClick()
        compose.onNode(hasSetTextAction()).performTextReplacement("同集切换资源后保留的草稿")
        val requestsBefore = fixture.requestedEpisodes.toList()

        compose.runOnIdle { ready = ready.copy(request = ready.request.copy(file = 1)) }

        compose.onNode(commentTab).assertExists()
        compose.onNodeWithText("同集切换资源后保留的草稿").assertExists()
        compose.onNodeWithText("回复 纸飞机").assertExists()
        assertEquals("Changing only the source file must not reload the provider discussion", requestsBefore, fixture.requestedEpisodes.toList())
        assertEquals(listOf(211), requestsBefore)

        compose.onNodeWithContentDescription("发表本集吐槽").performClick()
        compose.waitUntil(15_000) { fixture.posted.isNotEmpty() }
        assertEquals(211, fixture.posted.single().first)
        assertTrue(fixture.posted.single().second.contains("同集切换资源后保留的草稿"))
        assertTrue(fixture.posted.single().second.contains("[quote]"))
    }
}
