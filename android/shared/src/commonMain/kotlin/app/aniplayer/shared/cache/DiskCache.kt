package app.aniplayer.shared.cache

/** 平台提供的键值磁盘缓存；实现必须可在任意线程调用。 */
interface DiskCache {
    fun get(key: String): String?
    fun put(key: String, value: String)
    fun remove(key: String) {}
    /** 整体清空（登出/401/切换服务器时防止上一账号的数据残留）。 */
    fun clear() {}
}

/** 测试与未接入平台的兜底实现。 */
object NoDiskCache : DiskCache {
    override fun get(key: String): String? = null
    override fun put(key: String, value: String) {}
}
