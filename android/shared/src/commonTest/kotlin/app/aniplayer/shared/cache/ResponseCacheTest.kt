package app.aniplayer.shared.cache

import app.aniplayer.shared.model.CatalogPayload
import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ResponseCacheTest {
    private class FakeDiskCache : DiskCache {
        val map = mutableMapOf<String, String>()
        override fun get(key: String): String? = map[key]
        override fun put(key: String, value: String) { map[key] = value }
        override fun remove(key: String) { map.remove(key) }
        override fun clear() { map.clear() }
    }

    private val json = Json { ignoreUnknownKeys = true; explicitNulls = false }

    @Test
    fun roundTripsPayloadAndReportsSavedAt() {
        val disk = FakeDiskCache()
        val cache = ResponseCache(disk, json)
        cache.put("catalog:v1", CatalogPayload(items = listOf(app.aniplayer.shared.model.CatalogItem(id = 1, title = "缓存版本"))))

        val entry = cache.get("catalog:v1", CatalogPayload.serializer())
        assertEquals(1, entry?.value?.items?.size)
        assertTrue(entry!!.savedAtSeconds > 0)
    }

    @Test
    fun corruptedEntriesAreTreatedAsMiss() {
        val disk = FakeDiskCache()
        disk.put("broken", "{ not json")
        val cache = ResponseCache(disk, json)
        assertNull(cache.get("broken", CatalogPayload.serializer()))
    }

    @Test
    fun removeDeletesEntry() {
        val disk = FakeDiskCache()
        val cache = ResponseCache(disk, json)
        cache.put("k", CatalogPayload())
        cache.remove("k")
        assertNull(cache.get("k", CatalogPayload.serializer()))
    }

    @Test
    fun clearDropsEveryEntryForAccountSwitch() {
        val disk = FakeDiskCache()
        val cache = ResponseCache(disk, json)
        cache.put("progress:v1", CatalogPayload())
        cache.put("catalog:v1", CatalogPayload())
        cache.clear()
        assertTrue(disk.map.isEmpty())
        assertNull(cache.get("progress:v1", CatalogPayload.serializer()))
        assertNull(cache.get("catalog:v1", CatalogPayload.serializer()))
    }
}

