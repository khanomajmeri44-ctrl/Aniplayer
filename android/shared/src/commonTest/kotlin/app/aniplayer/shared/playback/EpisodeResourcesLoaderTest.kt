package app.aniplayer.shared.playback

import app.aniplayer.shared.model.*
import kotlinx.coroutines.*
import kotlinx.coroutines.Job
import kotlinx.coroutines.test.*
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class EpisodeResourcesLoaderTest {
    @Test fun slowMetadataMustNotDelaySubtitlesCatalogOrProgress() = runTest {
        val gate = CompletableDeferred<Unit>(); val calls = mutableSetOf<String>()
        val loader = EpisodeResourcesLoader(backgroundScope,
            metadata = { calls += "metadata"; gate.await(); VideoMeta() },
            catalog = { calls += "catalog"; EpisodeCatalog() },
            progress = { calls += "progress"; WatchProgressPayload() },
            subtitles = { calls += "subtitles"; SubtitlesPayload() },
        )
        loader.start(); runCurrent()
        val beforeRelease = calls.toSet(); gate.complete(Unit); runCurrent(); loader.close()
        assertEquals(setOf("metadata", "catalog", "progress", "subtitles"), beforeRelease)
    }
    @Test fun closedEpisodeCannotPublishLateResultsAndStartIsIdempotent() = runTest {
        var calls = 0
        val loader = EpisodeResourcesLoader(backgroundScope,
            metadata = { calls++; withContext(NonCancellable) { delay(1000) }; VideoMeta(episode = 1.0) },
            catalog = { EpisodeCatalog() }, progress = { WatchProgressPayload() }, subtitles = { SubtitlesPayload() },
        )
        loader.start(); loader.start(); runCurrent(); loader.close(); advanceTimeBy(1001); runCurrent()
        assertEquals(1, calls); assertNull(loader.state.value.metadata)
    }
    @Test fun switchingToNewSubtitleWaitsForFreshCatalogAndIgnoresClosedOrSupersededResults() = runTest {
        var calls = 0
        val observed = mutableListOf<String?>()
        val loader = EpisodeResourcesLoader(backgroundScope,
            metadata = { VideoMeta() }, catalog = { EpisodeCatalog() }, progress = { WatchProgressPayload() },
            subtitles = { SubtitlesPayload(subtitles = listOf(SubtitleItem(id = "cached"))) },
            reloadSubtitles = {
                val n = ++calls
                if (n == 3) error("offline")
                withContext(NonCancellable) { delay(300) }
                SubtitlesPayload(subtitles = listOf(SubtitleItem(id = "$n")))
            },
        )
        fun select() = loader.refreshSubtitles { observed += it?.subtitles?.single()?.id }
        loader.start(); runCurrent(); select(); runCurrent()
        assertEquals("cached", loader.state.value.subtitles?.subtitles?.single()?.id)
        assertTrue(observed.isEmpty())
        select(); runCurrent(); advanceTimeBy(301); runCurrent()
        assertEquals(listOf<String?>("2"), observed)
        select(); runCurrent()
        assertEquals(listOf("2", null), observed)
        assertEquals("2", loader.state.value.subtitles?.subtitles?.single()?.id)
        select(); runCurrent(); loader.close(); advanceTimeBy(301); runCurrent()
        assertEquals(listOf("2", null), observed)
    }

    @Test fun failuresAreIndependentAndLatestSubtitleRefreshWins() = runTest {
        var calls = 0
        val loader = EpisodeResourcesLoader(backgroundScope,
            metadata = { error("offline") }, catalog = { error("unavailable") },
            progress = { WatchProgressPayload(items = mapOf("a" to WatchProgress(position = 15.0))) },
            subtitles = { val n = ++calls; if (n == 1) withContext(NonCancellable) { delay(1000) }; SubtitlesPayload(subtitles = listOf(SubtitleItem(id = "$n"))) },
        )
        loader.start(); runCurrent(); loader.refreshSubtitles(); runCurrent(); advanceTimeBy(1001); runCurrent()
        assertEquals("2", loader.state.value.subtitles?.subtitles?.single()?.id)
        assertEquals(15.0, loader.state.value.progress["a"]?.position); loader.close()
    }
}
