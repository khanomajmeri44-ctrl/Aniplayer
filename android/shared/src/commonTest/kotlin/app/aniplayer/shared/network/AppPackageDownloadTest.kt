package app.aniplayer.shared.network

import io.ktor.client.HttpClient
import io.ktor.client.engine.mock.MockEngine
import io.ktor.client.engine.mock.respond
import io.ktor.http.HttpHeaders
import io.ktor.http.headersOf
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertContentEquals
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class AppPackageDownloadTest {
    @Test fun streamsAllBytesAcrossChunkBoundaries() = runTest {
        for (size in listOf(1, 256 * 1024, 2 * 256 * 1024 + 31)) {
            val bytes = ByteArray(size) { (it % 251).toByte() }
            val api = AniPlayerApi("https://example.test/", InMemorySecureCookieStore(), httpClientFactory = { cookies, json ->
                HttpClient(MockEngine) {
                    engine { addHandler { respond(bytes, headers = headersOf(HttpHeaders.ContentType, "application/octet-stream")) } }
                    configureAniPlayer(cookies, json)
                }
            })
            try {
                var offset = 0
                api.downloadAppPackage("https://example.test/app.apk") { chunk ->
                    assertTrue(chunk.size in 1..(256 * 1024))
                    assertContentEquals(bytes.copyOfRange(offset, offset + chunk.size), chunk)
                    offset += chunk.size
                }
                assertEquals(size, offset)
            } finally {
                api.close()
            }
        }
    }
}
