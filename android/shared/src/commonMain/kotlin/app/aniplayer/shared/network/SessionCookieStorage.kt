package app.aniplayer.shared.network

import io.ktor.client.plugins.cookies.CookiesStorage
import io.ktor.http.Cookie
import io.ktor.http.Url
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

class SessionCookieStorage(
    private val serviceHost: String,
    internal val secureStore: SecureCookieStore,
    private val clock: EpochClock = SystemEpochClock,
) : CookiesStorage {
    private val mutex = Mutex()
    private var initialized = false
    private var session: StoredSession? = null

    suspend fun initialize() {
        mutex.withLock { loadLocked() }
    }

    override suspend fun addCookie(requestUrl: Url, cookie: Cookie) {
        if (!requestUrl.host.equals(serviceHost, ignoreCase = true) || cookie.name != COOKIE_NAME) return
        mutex.withLock {
            loadLocked()
            // Max-Age <= 0 一律按「立即过期」清除（RFC 6265 §5.3）：负值此前会
            // 落进 takeIf{it>0} 的空分支被存成永不过期，等于把删除指令变成永生会话。
            val maxAge = cookie.maxAge
            if (cookie.value.isBlank() || (maxAge != null && maxAge <= 0)) {
                session = null
                secureStore.write(serviceHost, null)
                return
            }
            val expiresAt = cookie.maxAge
                ?.takeIf { it > 0 }
                ?.let { clock.nowMillis() + it.toLong() * 1_000L }
                ?: Long.MAX_VALUE
            val next = StoredSession(cookie.value, expiresAt, cookie.secure, cookie.path ?: "/")
            session = next
            secureStore.write(serviceHost, next.encode())
        }
    }

    override suspend fun get(requestUrl: Url): List<Cookie> = mutex.withLock {
        loadLocked()
        val current = validLocked() ?: return@withLock emptyList()
        if (!requestUrl.host.equals(serviceHost, ignoreCase = true)) return@withLock emptyList()
        if (current.secure && requestUrl.protocol.name != "https") return@withLock emptyList()
        listOf(
            Cookie(
                name = COOKIE_NAME,
                value = current.value,
                path = current.path,
                secure = current.secure,
                httpOnly = true,
            ),
        )
    }

    suspend fun clear() = mutex.withLock {
        initialized = true
        session = null
        secureStore.write(serviceHost, null)
    }

    suspend fun cookieHeader(url: Url): String? = get(url)
        .takeIf { it.isNotEmpty() }
        ?.joinToString("; ") { "${it.name}=${it.value}" }

    override fun close() = Unit

    private suspend fun loadLocked() {
        if (initialized) return
        initialized = true
        session = secureStore.read(serviceHost)?.let(StoredSession::decode)
        validLocked()
    }

    private suspend fun validLocked(): StoredSession? {
        val current = session ?: return null
        if (current.expiresAtMillis > clock.nowMillis()) return current
        session = null
        secureStore.write(serviceHost, null)
        return null
    }

    private data class StoredSession(
        val value: String,
        val expiresAtMillis: Long,
        val secure: Boolean,
        val path: String,
    ) {
        fun encode(): String = listOf(value, expiresAtMillis, secure, path).joinToString("\n")

        companion object {
            fun decode(value: String): StoredSession? {
                val parts = value.split('\n', limit = 4)
                if (parts.size != 4 || parts[0].isBlank()) return null
                val expiresAt = parts[1].toLongOrNull() ?: return null
                return StoredSession(parts[0], expiresAt, parts[2].toBooleanStrictOrNull() ?: false, parts[3])
            }
        }
    }

    companion object {
        const val COOKIE_NAME = "ab_monitor_session"
    }
}
