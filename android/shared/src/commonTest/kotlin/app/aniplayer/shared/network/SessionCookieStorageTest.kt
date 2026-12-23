package app.aniplayer.shared.network

import io.ktor.http.Cookie
import io.ktor.http.Url
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

class SessionCookieStorageTest {
    @Test
    fun sessionCookieIsRestoredOnlyForConfiguredHost() = runTest {
        val secureStore = InMemorySecureCookieStore()
        val clock = MutableClock(1_000)
        val storage = SessionCookieStorage("bangumi.example", secureStore, clock)
        storage.addCookie(
            Url("https://bangumi.example/api/auth/login"),
            Cookie(SessionCookieStorage.COOKIE_NAME, "signed-session", maxAge = 600, secure = true, path = "/"),
        )

        assertEquals("ab_monitor_session=signed-session", storage.cookieHeader(Url("https://bangumi.example/api/video")))
        assertTrue(storage.get(Url("https://other.example/api/video")).isEmpty())
        assertTrue(storage.get(Url("http://bangumi.example/api/video")).isEmpty())

        val restored = SessionCookieStorage("bangumi.example", secureStore, clock)
        restored.initialize()
        assertEquals("ab_monitor_session=signed-session", restored.cookieHeader(Url("https://bangumi.example/api/v1/catalog")))
    }

    @Test
    fun expiredAndClearedCookiesAreRemovedFromSecureStore() = runTest {
        val secureStore = InMemorySecureCookieStore()
        val clock = MutableClock(10_000)
        val storage = SessionCookieStorage("bangumi.example", secureStore, clock)
        storage.addCookie(
            Url("https://bangumi.example/api/auth/login"),
            Cookie(SessionCookieStorage.COOKIE_NAME, "soon-expired", maxAge = 1, secure = true),
        )
        clock.value = 11_001

        assertTrue(storage.get(Url("https://bangumi.example/api/v1/catalog")).isEmpty())
        assertNull(secureStore.read("bangumi.example"))
    }

    @Test
    fun negativeMaxAgeClearsSessionInsteadOfImmortalizingIt() = runTest {
        val secureStore = InMemorySecureCookieStore()
        val storage = SessionCookieStorage("bangumi.example", secureStore, MutableClock(10_000))
        val loginUrl = Url("https://bangumi.example/api/auth/login")
        storage.addCookie(
            loginUrl,
            Cookie(SessionCookieStorage.COOKIE_NAME, "signed", maxAge = 600, secure = true),
        )
        assertEquals("ab_monitor_session=signed", storage.cookieHeader(Url("https://bangumi.example/api/v1/catalog")))

        // RFC 6265：Max-Age <= 0 即删除。此前负值会被存成永不过期（Long.MAX_VALUE）。
        storage.addCookie(
            loginUrl,
            Cookie(SessionCookieStorage.COOKIE_NAME, "signed", maxAge = -1, secure = true),
        )
        assertTrue(storage.get(Url("https://bangumi.example/api/v1/catalog")).isEmpty())
        assertNull(secureStore.read("bangumi.example"))
    }

    private class MutableClock(var value: Long) : EpochClock {
        override fun nowMillis(): Long = value
    }
}
