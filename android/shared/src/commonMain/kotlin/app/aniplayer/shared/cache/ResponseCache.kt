package app.aniplayer.shared.cache

import app.aniplayer.shared.network.platformEpochMillis
import kotlinx.serialization.KSerializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import kotlinx.serialization.serializer

/** 读取到的缓存条目：savedAt 为写入时的 epoch 秒。 */
data class CacheEntry<T>(val savedAtSeconds: Long, val value: T) {
    fun ageSeconds(nowSeconds: Long = platformEpochMillis() / 1000): Long =
        (platformEpochMillis() / 1000 - savedAtSeconds).coerceAtLeast(0)
}

/**
 * 响应级缓存（stale-while-revalidate 的磁盘半边）：
 * `get` 只做即时补水，`put` 在网络成功后写入；格式损坏一律按未命中处理。
 */
class ResponseCache(private val disk: DiskCache, private val json: Json = defaultResponseJson) {

    fun <T> get(key: String, serializer: KSerializer<T>): CacheEntry<T>? {
        val raw = disk.get(key) ?: return null
        return try {
            val obj = json.parseToJsonElement(raw).jsonObject
            val savedAt = obj["t"]?.jsonPrimitive?.longOrNull ?: return null
            val valueElement = obj["v"] ?: return null
            CacheEntry(savedAt, json.decodeFromJsonElement(serializer, valueElement))
        } catch (_: Throwable) {
            null
        }
    }

    fun <T> put(key: String, value: T, serializer: KSerializer<T>) {
        runCatching {
            // 登出/换账号的 clear() 之后，在途响应不得把上一个账号的数据写回来。
            val epochAtStart = epoch
            val payload = buildJsonObject {
                put("t", platformEpochMillis() / 1000)
                put("v", json.encodeToJsonElement(serializer, value))
            }
            if (epochAtStart != epoch) return
            disk.put(key, payload.toString())
        }
    }

    inline fun <reified T> get(key: String): CacheEntry<T>? = get(key, serializer<T>())
    inline fun <reified T> put(key: String, value: T) = put(key, value, serializer<T>())

    fun remove(key: String) = disk.remove(key)

    /** 清空全部条目：账号切换/登出/会话失效后不得再给新账号补水旧数据。 */
    fun clear() {
        epoch += 1
        disk.clear()
    }

    /** 递增于每次 clear：在途 put 若跨越了 clear 就丢弃，避免旧账号数据回写。 */
    @kotlin.concurrent.Volatile
    private var epoch: Int = 0

    private companion object {
        val defaultResponseJson = Json {
            ignoreUnknownKeys = true
            explicitNulls = false
            coerceInputValues = true
        }
    }
}
