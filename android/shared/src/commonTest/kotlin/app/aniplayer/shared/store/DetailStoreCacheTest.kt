package app.aniplayer.shared.store

import app.aniplayer.shared.cache.ResponseCache
import app.aniplayer.shared.model.SubtitlesPayload
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.model.WatchProgressUpdate
import app.aniplayer.shared.model.WatchProgressSaved
import kotlinx.coroutines.async
import app.aniplayer.shared.model.WatchProgressPayload
import app.aniplayer.shared.repository.LibraryRepository
import app.aniplayer.shared.repository.PlaybackRepository
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertTrue
import kotlin.test.assertFalse
import kotlin.test.assertNull


@OptIn(ExperimentalCoroutinesApi::class)
class DetailStoreCacheTest {
    private class MemDisk : app.aniplayer.shared.cache.DiskCache {
        val map = mutableMapOf<String, String>()
        override fun get(key: String): String? = map[key]
        override fun put(key: String, value: String) { map[key] = value }
        override fun remove(key: String) { map.remove(key) }
    }

    /** episodes() 挂起在 gate 上，模拟慢网络；释放后返回网络目录。 */
    private class GatedRepo(
        private val gate: CompletableDeferred<Unit>,
        private val network: EpisodeCatalog,
        private val progressGate: CompletableDeferred<Unit>? = null,
        private val progressPayload: WatchProgressPayload = WatchProgressPayload(),
        private val progressFailure: Throwable? = null,
    ) : LibraryRepository, PlaybackRepository {
        var save: suspend (WatchProgressUpdate) -> WatchProgressSaved = { error("unexpected save") }
        var requests = 0
        var progressRequests = 0
        override suspend fun catalog(refresh: Boolean) = throw UnsupportedOperationException()
        override suspend fun episodes(bangumiId: Int): EpisodeCatalog {
            requests += 1
            gate.await()
            return network
        }

        override suspend fun progress(): WatchProgressPayload {
            progressRequests++
            progressGate?.await()
            progressFailure?.let { throw it }
            return progressPayload
        }
        override suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = throw UnsupportedOperationException()
        override suspend fun saveProgress(update: WatchProgressUpdate) = save(update)
        override suspend fun startTranscode(start: app.aniplayer.shared.model.TranscodeStart) = throw UnsupportedOperationException()
        override suspend fun transcodeStatus(key: String, clientId: String) = throw UnsupportedOperationException()
        override suspend fun heartbeat(control: app.aniplayer.shared.model.TranscodeControl) = throw UnsupportedOperationException()
        override suspend fun stopTranscode(control: app.aniplayer.shared.model.TranscodeControl) = throw UnsupportedOperationException()
        override fun directVideoUrl(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = ""
        override fun absoluteUrl(value: String) = value

        override suspend fun subtitles(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = SubtitlesPayload()
        override fun subtitleVttUrl(bangumiId: Int, episode: Double, file: Int, subtitleId: String, offset: Double, sourceStartTime: Double, line: Int, size: Int, episodeKind: String): String = "api/subtitles/vtt?subtitle=$subtitleId"
    }

    private val json = Json { ignoreUnknownKeys = true; explicitNulls = false }

    @Test
    fun cachedEpisodeFailureRemainsUsableAndRetryClearsFeedback() = runTest {
        val cache = ResponseCache(MemDisk(), json)
        cache.put("episodes:7:v1", EpisodeCatalog(items = listOf(EpisodeMedia(episode = 83.0, file = 2, playable = true))))
        var fail = true
        val repo = object : LibraryRepository {
            override suspend fun catalog(refresh: Boolean) = throw UnsupportedOperationException()
            override suspend fun episodes(bangumiId: Int): EpisodeCatalog {
                if (fail) throw app.aniplayer.shared.model.AniPlayerException.Network("网络断开")
                return EpisodeCatalog(items = listOf(EpisodeMedia(episode = 84.0, playable = true)))
            }
        }
        val store = DetailStore(repo, this, cache = cache)
        store.load(7)
        advanceUntilIdle()
        val retained = assertIs<DetailViewState.Content>(store.state.value)
        assertEquals(83.0, retained.catalog.items.single().episode)
        assertEquals(2, retained.catalog.items.single().file)
        assertEquals("网络断开", retained.refreshError)
        fail = false
        store.load(7)
        advanceUntilIdle()
        val fresh = assertIs<DetailViewState.Content>(store.state.value)
        assertEquals(84.0, fresh.catalog.items.single().episode)
        assertNull(fresh.refreshError)
    }

    @Test
    fun coldEpisodeListDoesNotWaitForSlowProgress() = runTest {
        val episodesGate = CompletableDeferred<Unit>()
        val progressGate = CompletableDeferred<Unit>()
        val repo = GatedRepo(episodesGate, EpisodeCatalog(items = listOf(EpisodeMedia(episode = 1.0))), progressGate)
        val store = DetailStore(repo, this, repo)
        store.load(7)
        runCurrent()
        // Independent requests must start together; history cannot add a round trip.
        assertEquals(1, repo.progressRequests)
        episodesGate.complete(Unit)
        runCurrent()
        val earlyContent = assertIs<DetailViewState.Content>(store.state.value)
        assertEquals(1, earlyContent.catalog.items.size)
        // The list is usable; the resume CTA must not mistake pending history for no history.
        assertFalse(earlyContent.historyReady)
        progressGate.complete(Unit)
        advanceUntilIdle()
        assertTrue(assertIs<DetailViewState.Content>(store.state.value).historyReady)
    }

    @Test
    fun lateProgressPreservesEpisodeSelection() = runTest {
        val episodesGate = CompletableDeferred<Unit>()
        val progressGate = CompletableDeferred<Unit>()
        val episode = EpisodeMedia(episode = 1.0, playable = true)
        val history = WatchProgress(bangumiId = 7, episode = 1.0, position = 120.0)
        val repo = GatedRepo(episodesGate, EpisodeCatalog(items = listOf(episode)), progressGate,
            WatchProgressPayload(items = mapOf("7:1:0" to history)))
        val store = DetailStore(repo, this, repo)
        store.load(7)
        episodesGate.complete(Unit)
        runCurrent()
        store.selectEpisode(episode)
        progressGate.complete(Unit)
        advanceUntilIdle()
        val content = assertIs<DetailViewState.Content>(store.state.value)
        assertEquals(episode, content.selectedEpisode)
        assertEquals(120.0, content.watchProgress.single().position)
    }

    @Test
    fun progressFailureKeepsHydratedHistoryWithFreshEpisodes() = runTest {
        val cache = ResponseCache(MemDisk(), json)
        cache.put("progress:v1", WatchProgressPayload(items = mapOf(
            "7:1:0" to WatchProgress(bangumiId = 7, episode = 1.0, position = 90.0))))
        val gate = CompletableDeferred<Unit>()
        val repo = GatedRepo(gate, EpisodeCatalog(items = listOf(EpisodeMedia(episode = 1.0))),
            progressFailure = RuntimeException("offline"))
        val store = DetailStore(repo, this, repo, cache)
        store.load(7)
        gate.complete(Unit)
        advanceUntilIdle()
        assertEquals(90.0, assertIs<DetailViewState.Content>(store.state.value).watchProgress.single().position)
    }

    @Test
    fun revisitingLoadedDetailKeepsContentWhileRefreshing() = runTest {
        val firstGate = CompletableDeferred<Unit>().apply { complete(Unit) }
        val repo = GatedRepo(firstGate, EpisodeCatalog(items = listOf(EpisodeMedia(episode = 1.0))))
        var slow = false
        val refreshGate = CompletableDeferred<Unit>()
        val repository = object : LibraryRepository by repo {
            override suspend fun episodes(bangumiId: Int): EpisodeCatalog {
                if (slow) refreshGate.await()
                return repo.episodes(bangumiId)
            }
        }
        val store = DetailStore(repository, this)
        store.load(7)
        advanceUntilIdle()
        slow = true
        store.load(7)
        runCurrent()
        assertIs<DetailViewState.Content>(store.state.value)
        refreshGate.complete(Unit)
        advanceUntilIdle()
    }

    @Test
    fun cancelledEpisodeErrorCannotReplaceNewerDetail() = runTest {
        val gate = CompletableDeferred<Unit>()
        val repository = object : LibraryRepository {
            override suspend fun catalog(refresh: Boolean) = throw UnsupportedOperationException()
            override suspend fun episodes(bangumiId: Int): EpisodeCatalog {
                if (bangumiId == 7) {
                    withContext(NonCancellable) { gate.await() }
                    throw RuntimeException("old transport failed")
                }
                return EpisodeCatalog(items = listOf(EpisodeMedia(episode = 1.0)))
            }
        }
        val store = DetailStore(repository, this)
        store.load(7)
        runCurrent()
        store.load(8)
        runCurrent()
        gate.complete(Unit)
        advanceUntilIdle()
        assertEquals(8, assertIs<DetailViewState.Content>(store.state.value).bangumiId)
    }

    @Test
    fun cancelledHistoryReadCannotOverwriteLatestCache() = runTest {
        val cache = ResponseCache(MemDisk(), json)
        val episodesGate = CompletableDeferred<Unit>().apply { complete(Unit) }
        val oldHistoryGate = CompletableDeferred<Unit>()
        val repo = GatedRepo(episodesGate, EpisodeCatalog(items = listOf(EpisodeMedia(episode = 1.0))))
        var count = 0
        val playback = object : PlaybackRepository by repo {
            override suspend fun progress(): WatchProgressPayload {
                val request = ++count
                // A transport that finishes despite cancellation must still be fenced at the cache boundary.
                if (request == 1) withContext(NonCancellable) { oldHistoryGate.await() }
                return WatchProgressPayload(items = mapOf("8:1:0" to WatchProgress(
                    bangumiId = 8, episode = 1.0, position = if (request == 1) 10.0 else 20.0)))
            }
        }
        val store = DetailStore(repo, this, playback, cache)
        store.load(7)
        runCurrent()
        store.load(8)
        runCurrent()
        oldHistoryGate.complete(Unit)
        advanceUntilIdle()
        assertEquals(8, assertIs<DetailViewState.Content>(store.state.value).bangumiId)
        assertEquals(20.0, cache.get("progress:v1", WatchProgressPayload.serializer())!!.value.items.values.single().position)
    }

    @Test
    fun hydratesCachedCatalogBeforeNetworkResolves() = runTest {
        val cache = ResponseCache(MemDisk(), json)
        cache.put(
            "episodes:7:v1",
            EpisodeCatalog(items = listOf(EpisodeMedia(episode = 1.0, playable = true))),
        )
        val gate = CompletableDeferred<Unit>()
        val repo = GatedRepo(gate, EpisodeCatalog(items = listOf(EpisodeMedia(episode = 1.0), EpisodeMedia(episode = 2.0))))
        val store = DetailStore(repo, this, null, cache)

        store.load(7)
        runCurrent()

        // 网络仍被 gate 挂起，但缓存补水已即时给出 Content（详情秒开的数据层契约）。
        val hydrated = assertIs<DetailViewState.Content>(store.state.value)
        assertEquals(7, hydrated.bangumiId)
        assertEquals(1, hydrated.catalog.items.size)

        gate.complete(Unit)
        advanceUntilIdle()

        // 网络结果最终生效并包含两集。
        val fresh = assertIs<DetailViewState.Content>(store.state.value)
        assertEquals(2, fresh.catalog.items.size)
        assertEquals(1, repo.requests)
    }

    @Test
    fun coldLoadWithoutCacheShowsLoadingThenCommitsNetwork() = runTest {
        val disk = MemDisk()
        val cache = ResponseCache(disk, json)
        val gate = CompletableDeferred<Unit>()
        val repo = GatedRepo(gate, EpisodeCatalog(items = listOf(EpisodeMedia(episode = 1.0, playable = true))))
        val store = DetailStore(repo, this, null, cache)

        store.load(7)
        runCurrent()
        assertIs<DetailViewState.Loading>(store.state.value)

        gate.complete(Unit)
        advanceUntilIdle()

        assertIs<DetailViewState.Content>(store.state.value)
        // 成功结果写回磁盘缓存，下次进入即时补水。
        assertTrue(disk.map.containsKey("episodes:7:v1"))
    }

    @Test fun lateProgressReadsCannotReplaceNewerReceiptsOrEraseSameNumberSpecials() = runTest {
        val wait = CompletableDeferred<Unit>()
        val old = WatchProgress(bangumiId = 7, episode = 1.0, position = 4.0, updatedAt = 1.0)
        val repo = GatedRepo(CompletableDeferred(Unit), EpisodeCatalog(), wait, WatchProgressPayload(items = mapOf("7:1:0" to old)))
        val store = DetailStore(repo, this, repo)
        val observed = store.observingProgress(repo)
        store.load(7)
        testScheduler.runCurrent()
        val tv = WatchProgressUpdate(7, 1.0, 0, 4.0, 90.0)
        repo.save = { WatchProgressSaved(item = old.copy(updatedAt = 4.0, position = 42.0)) }
        observed.saveProgress(tv.copy(episodeKind = "sp"))
        repo.save = { WatchProgressSaved(item = old.copy(updatedAt = 2.0, position = 28.0)) }
        observed.saveProgress(tv)
        observed.saveProgress(tv.copy(episodeKind = "sp"))
        wait.complete(Unit)
        testScheduler.advanceUntilIdle()
        val history = assertIs<DetailViewState.Content>(store.state.value).watchProgress
        assertEquals(mapOf("tv" to 28.0, "sp" to 42.0), history.associate { it.episodeKind to it.position })
        assertEquals(2, history.size)
        assertEquals(1, repo.progressRequests)
    }

    @Test fun saveFromPreviousSessionCannotPublishAfterAccountChange() = runTest {
        val wait = CompletableDeferred<Unit>()
        val repo = GatedRepo(CompletableDeferred(Unit), EpisodeCatalog())
        val store = DetailStore(repo, this, repo)
        val observed = store.observingProgress(repo)
        store.load(7)
        testScheduler.advanceUntilIdle()
        repo.save = {
            wait.await()
            WatchProgressSaved(item = WatchProgress(bangumiId = 7, episode = 1.0, position = 22.0))
        }
        val save = async { observed.saveProgress(WatchProgressUpdate(7, 1.0, 0, 22.0, 90.0)) }
        testScheduler.runCurrent()
        store.clear()
        store.load(7)
        testScheduler.runCurrent()
        wait.complete(Unit)
        save.await()
        assertEquals(emptyList(), assertIs<DetailViewState.Content>(store.state.value).watchProgress)
    }
}
