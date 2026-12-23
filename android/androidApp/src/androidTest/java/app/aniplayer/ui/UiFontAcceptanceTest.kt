package app.aniplayer.ui

import android.graphics.Bitmap
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.ui.screens.UiFontSection
import app.aniplayer.ui.theme.AniPlayerTheme
import app.aniplayer.ui.theme.ThemeState
import app.aniplayer.ui.theme.UiFontState
import app.aniplayer.ui.theme.fontCacheKey
import app.aniplayer.ui.theme.signedInFontOwner
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import java.io.File
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/** Exercise a real Android font decoder and real HTTP. No production account or external network. */
class UiFontAcceptanceTest {
    @get:Rule val compose = createComposeRule()
    private val context = InstrumentationRegistry.getInstrumentation().targetContext
    private lateinit var server: FaceFixture
    private lateinit var client: AniPlayerClient
    private val oldScale = ThemeState.uiFontScale
    private val oldId = ThemeState.uiFontId

    private fun sync(id: String?) = runBlocking {
        withContext(Dispatchers.Main) { UiFontState.sync(context, client, id) }
    }

    @Before fun start() {
        server = FaceFixture()
        client = AniPlayerClient(server.url, InMemorySecureCookieStore(), CatalogFixturePlayer, allowInsecureHttp = true)
        compose.waitUntil(8_000) { client.signedInFontOwner() == "qa" }
        sync("qa")
    }

    @After fun stop() {
        server.resume.countDown()
        sync(null)
        client.close()
        server.close()
        InstrumentationRegistry.getInstrumentation().runOnMainSync {
            ThemeState.applyUiFontScale(context, oldScale)
            ThemeState.applyUiFont(context, oldId, null)
        }
    }

    private fun pick(id: String) {
        InstrumentationRegistry.getInstrumentation().runOnMainSync { ThemeState.applyUiFont(context, id, client.baseUrl) }
    }

    private fun loaded(id: String) {
        compose.waitUntil(8_000) { ThemeState.uiFontId == id && !UiFontState.pending }
        assertEquals("", UiFontState.problem)
        assertNotEquals(FontFamily.Default, ThemeState.uiFontFamily)
    }

    @Test fun localFacesAvoidNetworkAndSettingsResetWritesAnExplicitOwnerBoundDefault() {
        compose.setContent {
            AniPlayerTheme {
                Column(Modifier.safeDrawingPadding().verticalScroll(rememberScrollState()).padding(16.dp)) {
                    UiFontSection(client, rememberCoroutineScope(), isAdmin = true)
                }
            }
        }
        compose.onNodeWithText("仿宋").performScrollTo().assertIsDisplayed().performClick()
        loaded("fangsong")
        compose.onNodeWithText("圆体").performScrollTo().performClick()
        loaded("rounded")
        compose.onNodeWithText("默认字体").performScrollTo().performClick()
        compose.waitUntil(8_000) { server.patches.size == 3 }
        assertEquals(listOf("fangsong", "rounded", "default"), server.patches.map { it.getString("ui_font") })
        assertTrue(server.patches.all { it.getString("expected_user_id") == "qa" })
        assertTrue(server.paths.isEmpty())
        assertEquals(FontFamily.Default, ThemeState.uiFontFamily)
        compose.onNodeWithText("默认字体").assertIsSelected()
        compose.waitForIdle()
        val dir = File(context.getExternalFilesDir(null), "support-ui").apply { mkdirs() }
        val snap = InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot()
        File(dir, "font-picker.png").outputStream().use { snap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        snap.recycle()
    }

    @Test fun exactCatalogPathsDecodeAndCacheRevalidatesAndHeals() {
        val path = "/static/fonts/ui/ChildFunSans.ttf"
        pick("childfun")
        loaded("childfun")
        assertEquals(listOf(path), server.paths.toList())
        pick("childfun")
        loaded("childfun")
        assertEquals(1, server.revalidated)
        val key = fontCacheKey(client.baseUrl, "qa", path)
        val cached = File(context.cacheDir, "ui-fonts-v2/$key.font")
        cached.writeBytes(byteArrayOf(1, 2))
        pick("childfun")
        loaded("childfun")
        assertEquals(2, server.revalidated)
        assertEquals(4, server.paths.size)
        assertTrue(cached.length() > 100L)
        pick("Book")
        loaded("Book")
        assertEquals("/static/fonts/ui/Book.otf", server.paths.last())
        pick("yahei")
        loaded("yahei")
        assertEquals("/static/fonts/msyh.ttc", server.paths.last())
    }

    @Test fun lateDownloadDoesNotReplaceANewerChoiceOrSurviveLogout() {
        server.delay = true
        pick("xiaolai")
        assertTrue(server.started.await(8, TimeUnit.SECONDS))
        pick("fangsong")
        loaded("fangsong")
        val selected = ThemeState.uiFontFamily
        server.resume.countDown()
        assertTrue(server.sent.await(8, TimeUnit.SECONDS))
        compose.waitForIdle()
        assertEquals("fangsong", ThemeState.uiFontId)
        assertSame(selected, ThemeState.uiFontFamily)
        pick("yozai")
        loaded("yozai")
        sync(null)
        assertEquals("", ThemeState.uiFontId)
        assertEquals(FontFamily.Default, ThemeState.uiFontFamily)
    }

    @Test fun missingCatalogEntriesUnusableBodiesAndRedirectsFallBackAndCanRetry() {
        pick("Unknown")
        compose.waitUntil(8_000) { !UiFontState.pending }
        assertTrue(UiFontState.problem.isNotBlank())
        assertTrue(server.paths.isEmpty())
        for (mode in listOf("bad", "redirect", "denied")) {
            server.mode = mode
            pick("dengxian")
            compose.waitUntil(8_000) { !UiFontState.pending }
            assertTrue(mode, UiFontState.problem.isNotBlank())
            assertEquals(FontFamily.Default, ThemeState.uiFontFamily)
        }
        server.mode = "ok"
        pick("dengxian")
        loaded("dengxian")
        assertEquals(List(4) { "/static/fonts/Deng.ttf" }, server.paths.toList())
    }
}

private class FaceFixture : AutoCloseable {
    private val socket = ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"))
    private val pool = Executors.newCachedThreadPool()
    private val sample = File("/system/fonts").listFiles().orEmpty().filter {
        it.name.endsWith(".ttf") && it.isFile && it.canRead() && it.length() in 50_000..2_000_000
    }.minBy { it.length() }.readBytes()
    val url = "http://127.0.0.1:" + socket.localPort + "/"
    val paths = CopyOnWriteArrayList<String>()
    val patches = CopyOnWriteArrayList<JSONObject>()
    val started = CountDownLatch(1)
    val sent = CountDownLatch(1)
    val resume = CountDownLatch(1)
    @Volatile var mode = "ok"
    @Volatile var delay = false
    @Volatile var revalidated = 0
    private val etag = "\"0123456789abcdef\""

    init {
        pool.execute {
            while (!socket.isClosed) {
                val connection = try { socket.accept() } catch (_: java.io.IOException) { break }
                pool.execute { runCatching { serve(connection) } }
            }
        }
    }

    private fun serve(connection: Socket) = connection.use {
        it.soTimeout = 8_000
        val input = it.getInputStream().bufferedReader()
        val first = input.readLine() ?: return@use
        val path = first.split(" ")[1].substringBefore('?')
        val headers = generateSequence { input.readLine() }.takeWhile { it.isNotEmpty() }
            .associate { it.substringBefore(':').lowercase() to it.substringAfter(':').trim() }
        val output = it.getOutputStream()
        fun respond(code: Int, data: ByteArray, extra: String = "", type: String = "application/json") {
            output.write(("HTTP/1.1 $code Test\r\nContent-Type: $type\r\nContent-Length: " +
                data.size + "\r\n" + extra + "Connection: close\r\n\r\n").toByteArray())
            output.write(data)
            output.flush()
        }
        if (path.startsWith("/static/")) {
            paths.add(path)
            if (delay) {
                started.countDown()
                check(resume.await(10, TimeUnit.SECONDS))
            }
            try {
                when {
                    mode == "bad" -> respond(200, "not-a-font".toByteArray())
                    mode == "redirect" -> respond(302, byteArrayOf(), "Location: /static/other.ttf\r\n")
                    mode == "denied" -> respond(403, byteArrayOf())
                    headers["if-none-match"] == etag -> {
                        revalidated++
                        respond(304, byteArrayOf())
                    }
                    else -> respond(200, sample, "ETag: $etag\r\n", "font/ttf")
                }
            } finally {
                sent.countDown()
            }
            return@use
        }
        if (first.startsWith("PATCH ")) {
            val bytes = CharArray(headers.getValue("content-length").toInt())
            input.readFullyForTest(bytes)
            patches.add(JSONObject(String(bytes)))
        }
        val payload = when (path) {
            "/api/v1/auth/state" -> """{"ok":true,"authenticated":true,"initialized":true,"user":{"id":"qa","username":"QA"}}"""
            "/api/v1/ui/fonts" -> """{"ok":true,"fonts":[{"id":"Book","format":"otf","url":"/static/fonts/ui/Book.otf"}]}"""
            else -> """{"ok":true,"preferences":{}}"""
        }
        respond(200, payload.toByteArray())
    }

    private fun java.io.Reader.readFullyForTest(chars: CharArray) {
        var offset = 0
        while (offset < chars.size) {
            val count = read(chars, offset, chars.size - offset)
            check(count > 0)
            offset += count
        }
    }

    override fun close() {
        resume.countDown()
        socket.close()
        pool.shutdownNow()
    }
}
