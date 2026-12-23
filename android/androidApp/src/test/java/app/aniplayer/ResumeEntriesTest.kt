package app.aniplayer

import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.ui.screens.buildResumeEntries
import org.junit.Assert.assertEquals
import org.junit.Test

/** 继续观看列表：每部番只保留最新在看的一集，过滤与排序语义保持不变。 */
class ResumeEntriesTest {

    private fun progress(
        bangumiId: Int,
        episode: Double,
        position: Double,
        updatedAt: Double,
        completed: Boolean = false,
    ) = WatchProgress(
        bangumiId = bangumiId,
        episode = episode,
        file = 0,
        position = position,
        duration = 1000.0,
        completed = completed,
        updatedAt = updatedAt,
    )

    @Test
    fun keepsOnlyLatestEpisodePerBangumi() {
        val entries = buildResumeEntries(
            listOf(
                progress(1, 1.0, 740.0, updatedAt = 100.0),
                progress(1, 2.0, 120.0, updatedAt = 200.0),
                progress(1, 3.0, 30.0, updatedAt = 300.0),
                progress(2, 1.0, 500.0, updatedAt = 150.0),
            ),
            listOf(CatalogItem(id = 1), CatalogItem(id = 2)),
        )
        assertEquals(listOf(3.0 to 1, 1.0 to 2), entries.map { it.first.episode to it.second.id })
    }

    @Test
    fun sortsByLatestActivityAcrossBangumi() {
        val entries = buildResumeEntries(
            listOf(
                progress(1, 2.0, 120.0, updatedAt = 300.0),
                progress(2, 1.0, 500.0, updatedAt = 400.0),
            ),
            listOf(CatalogItem(id = 1), CatalogItem(id = 2)),
        )
        assertEquals(listOf(2 to 2, 1 to 1), entries.map { it.first.bangumiId to it.second.id })
    }

    @Test
    fun dropsCompletedAndBarelyStartedEntries() {
        val entries = buildResumeEntries(
            listOf(
                progress(1, 1.0, 1000.0, updatedAt = 100.0, completed = true),
                progress(2, 1.0, 4.0, updatedAt = 200.0),
                progress(3, 1.0, 970.0, updatedAt = 300.0),
            ),
            listOf(CatalogItem(id = 1), CatalogItem(id = 2), CatalogItem(id = 3)),
        )
        assertEquals(emptyList<Pair<WatchProgress, CatalogItem>>(), entries)
    }

    @Test
    fun fallsBackToOlderEpisodeWhenLatestIsCompleted() {
        val entries = buildResumeEntries(
            listOf(
                progress(1, 1.0, 740.0, updatedAt = 100.0),
                progress(1, 2.0, 1000.0, updatedAt = 300.0, completed = true),
            ),
            listOf(CatalogItem(id = 1)),
        )
        assertEquals(listOf(1.0), entries.map { it.first.episode })
    }

    @Test fun capsAtTenMostRecentWorksWithoutLosingFileIdentity() {
        val entries = buildResumeEntries(
            (1..12).map { progress(it, 83.0, 120.0, it.toDouble()).copy(file = 2) },
            (1..12).map { CatalogItem(id = it) },
        )
        assertEquals(listOf(12, 11, 10, 9, 8, 7, 6, 5, 4, 3), entries.map { it.first.bangumiId })
        assertEquals(2, entries.first().first.file)
        assertEquals(83.0, entries.first().first.episode, 0.0)
    }

    @Test fun excludesUnknownWorksAndThresholdBoundaries() {
        val entries = buildResumeEntries(listOf(
            progress(1, 1.0, 5.0, 1.0), progress(2, 1.0, 960.0, 2.0),
            progress(3, 1.0, 5.1, 3.0), progress(4, 1.0, 400.0, 4.0),
        ), listOf(CatalogItem(id = 1), CatalogItem(id = 2), CatalogItem(id = 3)))
        assertEquals(listOf(3), entries.map { it.first.bangumiId })
    }
}
