package app.aniplayer

import app.aniplayer.bangumi.BangumiLoginCapture
import app.aniplayer.bangumi.DeviceLogin
import app.aniplayer.bangumi.deviceLogin
import app.aniplayer.bangumi.isBangumiLoginPage
import org.junit.Assert.*
import org.junit.Test

class BangumiLoginTest {
    @Test fun recognizesOnlyUniqueNonemptyExactCookieNames() {
        for (header in listOf(null, "", "other_chii_auth=abc", "note=chii_auth=value", "chii_auth=", "chii_auth=\"\"")) {
            assertEquals(DeviceLogin.Empty, deviceLogin(header))
        }
        for (header in listOf("chii_auth=a; chii_auth=b", "chii_auth=one\ntwo", "chii_auth=one; chii_auth =two",
            "chii_auth", "chii_auth=" + "a".repeat(8192))) {
            assertEquals(DeviceLogin.Ambiguous, deviceLogin(header))
        }
        assertEquals(DeviceLogin.Ready, deviceLogin("other=hello; chii_auth=sample==; more=y"))
    }

    @Test fun trustsOnlyHttpsMainFramesOnTheLoginOrigin() {
        for (url in listOf("https://bgm.tv", "https://BGM.tv:443/login#fragment", "https://bgm.tv/user/example?q=x")) {
            assertTrue(isBangumiLoginPage(url))
        }
        for (url in listOf(null, "", "http://bgm.tv", "https://bgm.tv.example.org", "https://bgm.tv@other.org/",
            "https://other.org@bgm.tv/", "https://bgm.tv:8000/", "file:///bgm.tv", "javascript:alert(1)",
            "https://bad host/login", "https://bgm.tv\\@example.org/")) {
            assertFalse(isBangumiLoginPage(url))
        }
    }

    @Test fun aPreexistingOrAmbiguousLoginCanNeverBeUploadedFromThisSheet() {
        for (initial in listOf("chii_auth=one", "chii_auth=x; chii_auth=y")) {
            val flow = BangumiLoginCapture(initial)
            flow.pageChanged("https://bgm.tv/login")
            assertNull(flow.take(initial, "UA"))
            assertNull(flow.take("chii_auth=other", "UA"))
        }
    }

    @Test fun capturesExactlyOneFreshLoginWithTheActualBrowserAgent() {
        val flow = BangumiLoginCapture("sid=one")
        val header = "chii_auth=demo=="
        assertNull(flow.take(header, "UA"))
        flow.pageChanged("https://bgm.tv/login")
        assertNull(flow.take(null, "UA"))
        assertNull(flow.take(header, ""))
        flow.pageChanged("https://elsewhere.test")
        assertNull(flow.take(header, "UA"))
        flow.pageChanged("https://bgm.tv")
        val pending = flow.take(header, "Actual Browser")!!
        assertEquals(header, pending.cookie)
        assertEquals("Actual Browser", pending.userAgent)
        assertFalse(pending.toString().contains(header))
        assertNull(flow.take(header, "UA"))
    }
}
