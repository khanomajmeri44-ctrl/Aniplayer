package app.aniplayer.ui

import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.CatalogQbSummary
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.ui.screens.LibraryViewPrefs
import app.aniplayer.ui.screens.computeLibraryStats
import app.aniplayer.ui.screens.formatCompactScore
import app.aniplayer.ui.screens.libraryCardEpisodeSummary
import app.aniplayer.ui.screens.libraryHeaderSummary
import app.aniplayer.ui.screens.librarySortLabel
import app.aniplayer.ui.screens.resolveFeaturedSpotlight
import app.aniplayer.ui.screens.resumeRangeLabel
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class LibraryLayoutRedesignTest {

    @Test
    fun computeLibraryStatsCollapsesSeriesAndCountsActiveDownloads() {
        val items = listOf(
            CatalogItem(
                id = 1,
                title = "系列A S1",
                seriesKey = "series-a",
                seriesTitle = "系列A",
                officialCompleted = true,
                followed = true,
                userFollowed = true,
                qb = CatalogQbSummary(activeCount = 0),
            ),
            CatalogItem(
                id = 2,
                title = "系列A S2",
                seriesKey = "series-a",
                seriesTitle = "系列A",
                officialCompleted = false,
                followed = true,
                userFollowed = true,
                qb = CatalogQbSummary(activeCount = 2),
            ),
            CatalogItem(
                id = 3,
                title = "单季番B",
                officialCompleted = true,
                followed = false,
                userFollowed = false,
                qb = CatalogQbSummary(activeCount = 0),
            ),
        )
        val stats = computeLibraryStats(items)
        assertEquals(2, stats.total)
        assertEquals(1, stats.ongoing)
        assertEquals(1, stats.following)
        assertEquals(1, stats.downloading)
        assertEquals("早安，Alice · 2 部 · 1 下载中", libraryHeaderSummary("早安", "Alice", stats))
    }

    @Test
    fun resolveFeaturedSpotlightPrefersLatestResumeThenFirstCatalogItem() {
        val a = CatalogItem(id = 1, title = "A")
        val b = CatalogItem(id = 2, title = "B")
        val p = WatchProgress(bangumiId = 2, episode = 4.0, file = 0, position = 300.0, duration = 1400.0, updatedAt = 999.0)

        val fromResume = resolveFeaturedSpotlight(listOf(p to b), listOf(a, b))
        assertEquals(2, fromResume?.item?.id)
        assertEquals(p, fromResume?.progress)

        val fallback = resolveFeaturedSpotlight(emptyList(), listOf(a, b))
        assertEquals(1, fallback?.item?.id)
        assertNull(fallback?.progress)

        assertNull(resolveFeaturedSpotlight(emptyList(), emptyList()))
    }

    @Test
    fun resumeRangeLabelMatchesPhonePadAndTvVisibleCounts() {
        assertEquals("1–2 / 5", resumeRangeLabel(0, 2, 5))
        assertEquals("1–3 / 5", resumeRangeLabel(0, 3, 5))
        assertEquals("1–4 / 5", resumeRangeLabel(0, 4, 5))
        assertEquals("4–5 / 5", resumeRangeLabel(3, 4, 5))
        assertEquals("1 / 1", resumeRangeLabel(0, 4, 1))
        assertEquals("0 / 0", resumeRangeLabel(0, 2, 0))
    }

    @Test
    fun cardEpisodeSummaryAndScoreFormattingAreClean() {
        assertEquals("12 / 12 集", libraryCardEpisodeSummary(12, 12))
        assertEquals("0 / 12 集", libraryCardEpisodeSummary(0, 12))
        assertEquals("5 集", libraryCardEpisodeSummary(5, 0))
        assertEquals("8.0", formatCompactScore(8.0))
        assertEquals("8.7", formatCompactScore(8.74))
        assertNull(formatCompactScore(null))
        assertNull(formatCompactScore(0.0))
        assertEquals("上次观看", librarySortLabel(LibraryViewPrefs.SORT_LAST_WATCHED))
        assertEquals("更新时间", librarySortLabel(LibraryViewPrefs.SORT_UPDATED))
        assertEquals("评分优先", librarySortLabel("rating"))
        assertEquals("进度优先", librarySortLabel("progress"))
    }
}
