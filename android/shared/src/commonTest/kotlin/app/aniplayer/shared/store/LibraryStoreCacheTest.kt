package app.aniplayer.shared.store

import app.aniplayer.shared.cache.ResponseCache
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.CatalogPayload
import app.aniplayer.shared.repository.LibraryRepository
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertFalse
import kotlin.test.assertTrue
import kotlin.test.assertNull


@OptIn(ExperimentalCoroutinesApi::class)
class LibraryStoreCacheTest {
    private class FakeRepo(var payload: CatalogPayload) : LibraryRepository {
        override suspend fun catalog(refresh: Boolean): CatalogPayload = payload
        override suspend fun episodes(bangumiId: Int) = throw UnsupportedOperationException()
    }

    private class MemDisk : app.aniplayer.shared.cache.DiskCache {
        val map = mutableMapOf<String, String>()
        override fun get(key: String): String? = map[key]
        override fun put(key: String, value: String) { map[key] = value }
        override fun remove(key: String) { map.remove(key) }
    }

    @Test
    fun hydratesCacheBeforeNetworkThenCommitsFreshResult() = runTest {
        val cache = ResponseCache(MemDisk(), Json { ignoreUnknownKeys = true; explicitNulls = false })
        cache.put("catalog:v1", CatalogPayload(items = listOf(CatalogItem(id = 1, title = "缓存版本"))))
        val repo = FakeRepo(CatalogPayload(items = listOf(CatalogItem(id = 2, title = "最新版本"))))
        val store = LibraryStore(repo, this, cache)

        store.refresh()
        advanceUntilIdle()

        val finalState = assertIs<LibraryViewState.Content>(store.state.value)
        // 网络结果最终生效
        assertEquals(2, finalState.items.single().id)
        assertFalse(finalState.refreshing)
    }

    @Test
    fun networkFailureFallsBackToHydratedCache() = runTest {
        val cache = ResponseCache(MemDisk(), Json { ignoreUnknownKeys = true; explicitNulls = false })
        cache.put("catalog:v1", CatalogPayload(items = listOf(CatalogItem(id = 1, title = "缓存版本"))))
        val repo = FakeRepo(CatalogPayload(items = emptyList()))
        // 让网络调用抛错
        val failing = object : LibraryRepository by repo {
            override suspend fun catalog(refresh: Boolean): CatalogPayload = throw app.aniplayer.shared.model.AniPlayerException.Network("网络断开")
        }
        val store = LibraryStore(failing, this, cache)

        store.refresh()
        advanceUntilIdle()

        val state = assertIs<LibraryViewState.Content>(store.state.value)
        assertEquals(1, state.items.single().id)
        assertEquals("网络断开", state.refreshError)
    }

    @Test
    fun retryClearsRefreshFailureWithoutDroppingCachedItems() = runTest {
        val cache = ResponseCache(MemDisk(), Json { ignoreUnknownKeys = true; explicitNulls = false })
        cache.put("catalog:v1", CatalogPayload(items = listOf(CatalogItem(id = 1, title = "缓存版本"))))
        var fail = true
        val repo = object : LibraryRepository {
            override suspend fun catalog(refresh: Boolean): CatalogPayload {
                if (fail) throw app.aniplayer.shared.model.AniPlayerException.Network("网络断开")
                return CatalogPayload(items = listOf(CatalogItem(id = 2, title = "最新版本")))
            }
            override suspend fun episodes(bangumiId: Int) = throw UnsupportedOperationException()
        }
        val store = LibraryStore(repo, this, cache)
        store.refresh()
        advanceUntilIdle()
        assertEquals("网络断开", assertIs<LibraryViewState.Content>(store.state.value).refreshError)
        fail = false
        store.refresh()
        runCurrent()
        advanceUntilIdle()
        val fresh = assertIs<LibraryViewState.Content>(store.state.value)
        assertEquals(2, fresh.items.single().id)
        assertNull(fresh.refreshError)
    }

    @Test
    fun successfulRefreshWritesCache() = runTest {
        val disk = MemDisk()
        val cache = ResponseCache(disk, Json { ignoreUnknownKeys = true; explicitNulls = false })
        val store = LibraryStore(FakeRepo(CatalogPayload(items = listOf(CatalogItem(id = 3, title = "新")))), this, cache)

        store.refresh()
        advanceUntilIdle()

        assertTrue(disk.map.containsKey("catalog:v1"))
    }

    @Test
    fun cancelledCatalogErrorCannotReplaceClearedState() = runTest {
        val gate = CompletableDeferred<Unit>()
        val repository = object : LibraryRepository {
            override suspend fun catalog(refresh: Boolean): CatalogPayload {
                withContext(NonCancellable) { gate.await() }
                throw RuntimeException("old transport failed")
            }
            override suspend fun episodes(bangumiId: Int) = throw UnsupportedOperationException()
        }
        val store = LibraryStore(repository, this)
        store.refresh()
        runCurrent()
        store.clear()
        gate.complete(Unit)
        advanceUntilIdle()
        assertIs<LibraryViewState.Idle>(store.state.value)
    }

    @Test
    fun cancelledCatalogCannotReplaceNewerRefreshOrCache() = runTest {
        val cache = ResponseCache(MemDisk(), Json { ignoreUnknownKeys = true; explicitNulls = false })
        val gate = CompletableDeferred<Unit>()
        var requests = 0
        val repository = object : LibraryRepository {
            override suspend fun catalog(refresh: Boolean): CatalogPayload {
                val request = ++requests
                if (request == 1) withContext(NonCancellable) { gate.await() }
                return CatalogPayload(items = listOf(CatalogItem(id = request, title = "result")))
            }
            override suspend fun episodes(bangumiId: Int) = throw UnsupportedOperationException()
        }
        val store = LibraryStore(repository, this, cache)
        store.refresh()
        runCurrent()
        store.refresh()
        runCurrent()
        gate.complete(Unit)
        advanceUntilIdle()
        assertEquals(2, assertIs<LibraryViewState.Content>(store.state.value).items.single().id)
        assertEquals(2, cache.get("catalog:v1", CatalogPayload.serializer())!!.value.items.single().id)
    }

    @Test
    fun warmRefreshDoesNotReplaceNewerMemoryWithDiskSnapshot() = runTest {
        val cache = ResponseCache(MemDisk(), Json { ignoreUnknownKeys = true; explicitNulls = false })
        val gate = CompletableDeferred<Unit>()
        var slow = false
        val repository = object : LibraryRepository {
            override suspend fun catalog(refresh: Boolean): CatalogPayload {
                if (slow) gate.await()
                return CatalogPayload(items = listOf(CatalogItem(id = 2, title = "new")))
            }
            override suspend fun episodes(bangumiId: Int) = throw UnsupportedOperationException()
        }
        val store = LibraryStore(repository, this, cache)
        store.refresh()
        advanceUntilIdle()
        cache.put("catalog:v1", CatalogPayload(items = listOf(CatalogItem(id = 1, title = "old"))))
        slow = true
        store.refresh()
        runCurrent()
        assertEquals(2, assertIs<LibraryViewState.Content>(store.state.value).items.single().id)
        gate.complete(Unit)
        advanceUntilIdle()
    }
}
