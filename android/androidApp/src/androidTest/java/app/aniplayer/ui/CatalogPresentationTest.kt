package app.aniplayer.ui

import androidx.compose.ui.test.assertHasClickAction
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.performClick
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.MikanCard
import app.aniplayer.shared.model.MikanListPayload
import app.aniplayer.shared.model.User
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.CatalogSummary
import app.aniplayer.shared.model.EpisodeStatus
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.store.LibraryViewState
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.shared.store.DetailViewState
import app.aniplayer.ui.screens.DetailContent
import app.aniplayer.ui.screens.DiscoverScreen
import app.aniplayer.ui.screens.LibraryContent
import app.aniplayer.ui.theme.AniPlayerTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

/** Local components only: never invokes subscription, download or playback services. */
class CatalogPresentationTest {
    @get:Rule val compose = createComposeRule()
    private val fixture = CatalogInteractionFixture()
    private val calendar = CatalogInteractionFixture.Pending("calendar", "").also { fixture.heldCalendar = it }
    private val client = AniPlayerClient(
        fixture.url, InMemorySecureCookieStore(), CatalogFixturePlayer,
        allowInsecureHttp = true, diskCache = CatalogMemoryDiskCache(),
    )

    @After fun cleanup() {
        client.close()
        fixture.close()
    }

    @Test fun resumeRailShowsTwoRecordsAndEveryCardPreservesItsOwnTarget() {
        val first = WatchProgress(bangumiId = 7, episode = 83.0, file = 2, position = 120.0, duration = 1000.0, updatedAt = 300.0)
        val second = WatchProgress(bangumiId = 8, episode = 4.5, file = 7, position = 250.0, duration = 1000.0, updatedAt = 200.0)
        val third = WatchProgress(bangumiId = 9, episode = 6.0, file = 0, position = 90.0, duration = 1000.0, updatedAt = 100.0)
        val workA = CatalogItem(id = 7, title = "A", episodeStatuses = listOf(EpisodeStatus(episode = 83.0, displayEpisode = 11.0)))
        val workB = CatalogItem(id = 8, title = "B")
        val workC = CatalogItem(id = 9, title = "C")
        val opened = mutableListOf<Pair<WatchProgress, CatalogItem>>()
        compose.setContent {
            AniPlayerTheme { LibraryContent(LibraryViewState.Content(listOf(workA, workB, workC)), client, {}, {}, { progress, work -> opened += progress to work }, progressItems = listOf(first, second, third)) }
        }
        compose.onNodeWithContentDescription("A 第 11 集，从 02:00 继续观看").assertIsDisplayed().performClick()
        compose.onNodeWithContentDescription("B 第 4.5 集，从 04:10 继续观看").assertIsDisplayed().performClick()
        compose.onNodeWithContentDescription("下一条观看记录").performClick()
        compose.onNodeWithContentDescription("C 第 6 集，从 01:30 继续观看").assertIsDisplayed().performClick()
        assertEquals(listOf(first to workA, second to workB, third to workC), opened)
    }

    @Test fun emptyLibraryOpensDiscovery() {
        var discoveries = 0
        compose.setContent { AniPlayerTheme { LibraryContent(LibraryViewState.Empty, client, {}, {}, { _, _ -> }, onDiscover = { discoveries++ }) } }
        compose.onNodeWithText("去发现").performClick()
        assertEquals(1, discoveries)
    }

    @Test fun officiallyCompletedWorkDoesNotClaimMissingResourcesAreLanded() {
        val work = CatalogItem(id = 7, title = "官方完结但缺少资源", status = "missing", officialCompleted = true, summary = CatalogSummary(expectedCount = 12, landedCount = 0))
        compose.setContent { AniPlayerTheme { LibraryContent(LibraryViewState.Content(listOf(work)), client, {}, {}, { _, _ -> }) } }
        compose.onNodeWithText("已完结").assertIsDisplayed()
        compose.onNodeWithText("已落盘").assertDoesNotExist()
    }

    @Test fun discoverRetainsCachedWorkAndShowsRefreshFailure() {
        client.cache.put("mikan:calendar:Sun:v1", MikanListPayload(items = listOf(MikanCard(id = 42, title = "离线缓存作品"))))
        compose.setContent { AniPlayerTheme { DiscoverScreen(client, User(id = "qa", username = "QA"), {}) } }
        compose.waitUntil(10_000) { compose.onAllNodesWithText("离线缓存作品").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("离线缓存作品").assertIsDisplayed()
        compose.onNodeWithText("刷新失败", substring = true).assertDoesNotExist()
        calendar.complete("""{"error":"暂时无法刷新"}""", 503)
        compose.waitUntil(10_000) { compose.onAllNodesWithText("刷新失败", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("离线缓存作品").assertIsDisplayed()
        compose.onNodeWithText("刷新失败", substring = true).assertIsDisplayed()
    }

    @Test fun failedSubscriptionPreviewHasCloseAndRetryWithoutLosingCachedList() {
        client.cache.put("mikan:calendar:Sun:v1", MikanListPayload(items = listOf(MikanCard(id = 42, title = "缓存作品"))))
        compose.setContent { AniPlayerTheme { DiscoverScreen(client, User(id = "qa", username = "QA"), {}) } }
        compose.waitUntil(10_000) { compose.onAllNodesWithText("缓存作品").fetchSemanticsNodes().isNotEmpty() }
        calendar.complete("""{"error":"暂时无法刷新"}""", 503)
        compose.waitUntil(10_000) { compose.onAllNodesWithText("刷新失败", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("缓存作品").assertIsDisplayed().performClick()
        compose.waitUntil(10_000) { fixture.previews.isNotEmpty() }
        compose.onNodeWithText("正在读取作品…").assertIsDisplayed()
        compose.onNodeWithContentDescription("关闭追番面板").assertHasClickAction()
        val preview = fixture.previews.first()
        preview.complete("""{"error":"无法读取订阅预览"}""", 503)
        compose.waitUntil(10_000) { preview.sent }
        compose.waitUntil(10_000) { compose.onAllNodesWithText("重新读取").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("重新读取").assertHasClickAction()
        compose.onNodeWithContentDescription("关闭追番面板").performClick()
        compose.onNodeWithText("缓存作品").assertIsDisplayed()
    }

    @Test fun missingEpisodeOffersResourceActionsWithItsBusinessIdentity() {
        val selected = mutableListOf<EpisodeMedia>()
        val missing = EpisodeMedia(episode = 83.0, displayEpisode = 11.0, file = 2, name = "待补充资源", status = "missing")
        compose.setContent {
            AniPlayerTheme {
                DetailContent(client, DetailViewState.Content(7, EpisodeCatalog(items = listOf(missing))), {}, {}, { selected += it })
            }
        }
        compose.onNodeWithText("缺失").assertIsDisplayed()
        assertEquals(0, selected.size)
        compose.onNodeWithContentDescription("第 11 集资源操作").assertHasClickAction().performClick()
        assertEquals(listOf(missing), selected)
    }
}
