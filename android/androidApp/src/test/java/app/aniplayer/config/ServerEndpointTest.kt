package app.aniplayer.config

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ServerEndpointTest {
    @Test fun freshInstallAndDamagedSettingsStayOffline() {
        for (saved in listOf(null, "", "  ", "invalid url", "http://lan.example/")) {
            assertNull(ServerEndpoint.select(saved, "", debug = false))
        }
    }

    @Test fun restoredServerWinsOverAnExplicitBuildDefault() {
        assertEquals("https://media.example:8843/room/",
            ServerEndpoint.select(" https://media.example:8843/room ", "https://default.example/", false))
        assertEquals("https://default.example/",
            ServerEndpoint.select("bad", "https://default.example", false))
        assertEquals("http://10.0.2.2:7894/",
            ServerEndpoint.select(null, "http://10.0.2.2:7894/", true))
    }

    @Test fun rejectCredentialsAndTransientLinks() {
        for (address in listOf("https://user:pass@server.example", "https://host.example/?secret=abc",
            "https://host.example#anchor", "https://", "https://my host.example", "http://127.0.0.1:80/")) {
            assertNull(address, ServerEndpoint.select(address, "", false))
        }
    }
}
