package app.aniplayer.ui

import android.content.res.Configuration
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.platform.AppUpdater
import app.aniplayer.playback.AndroidPlatformPlayer
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.cache.DiskCache
import app.aniplayer.shared.model.Job
import app.aniplayer.shared.model.JobsPayload
import app.aniplayer.shared.model.User
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.ui.screens.AccountScreen
import app.aniplayer.ui.screens.TasksScreen
import app.aniplayer.ui.theme.AniPlayerTheme
import app.aniplayer.ui.theme.ThemeState
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import android.graphics.Bitmap
import java.io.File
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.Executors
import org.json.JSONObject

/** Real screens/services against a loopback fixture; never sends actions to production. */
class SupportPagesTest {
    @get:Rule val compose = createComposeRule()
    private val context = InstrumentationRegistry.getInstrumentation().targetContext
    private lateinit var server: SupportFixtureServer
    private lateinit var client: AniPlayerClient
    private var oldGlass = false
    private var oldFontId = ""
    private var oldFontScale = 1f

    @Before fun setup() {
        oldGlass = ThemeState.liquidGlass
        oldFontId = ThemeState.uiFontId
        oldFontScale = ThemeState.uiFontScale
        server = SupportFixtureServer()
        val disk = object : DiskCache {
            private val entries = ConcurrentHashMap<String, String>()
            override fun get(key: String) = entries[key]
            override fun put(key: String, value: String) { entries[key] = value }
        }
        client = AniPlayerClient(server.url, InMemorySecureCookieStore(),
            AndroidPlatformPlayer(context, okhttp3.CookieJar.NO_COOKIES), allowInsecureHttp = true, diskCache = disk)
        ThemeState.setLiquidGlass(true, context)
    }

    @After fun cleanup() {
        client.close()
        server.close()
        ThemeState.setLiquidGlass(oldGlass, context)
        ThemeState.applyUiFont(context, oldFontId, null)
        ThemeState.applyUiFontScale(context, oldFontScale)
    }

    private fun awaitText(text: String, substring: Boolean = false) {
        compose.waitUntil(8_000) { compose.onAllNodesWithText(text, substring).fetchSemanticsNodes().isNotEmpty() }
    }

    private fun screenshot(name: String) {
        compose.waitForIdle()
        compose.onRoot().captureToImage()
        val dir = File(context.getExternalFilesDir(null), "support-ui").apply { mkdirs() }
        val bitmap = InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot()
        File(dir, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        bitmap.recycle()
    }

    private fun openFonts(user: User) {
        compose.setContent { AniPlayerTheme { AccountScreen(client, user, AppUpdater(context, client), {}, {}) } }
        compose.onNodeWithText("设置", useUnmergedTree = true).performClick()
        compose.onNodeWithText("主题外观").performClick()
        awaitText("自定义测试字体")
    }

    @Test fun adminCanUploadAndDeleteCustomFont() {
        openFonts(User(id = "qa", username = "管理账户", isAdmin = true))
        compose.onNodeWithText("上传自定义字体").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("删除", useUnmergedTree = true).performScrollTo().assertIsDisplayed()
        screenshot("admin-font-settings")
    }

    @Test fun settingsManagerCanUploadCustomFontWithoutAdminRole() {
        openFonts(User(id = "qa", username = "设置管理", permissions = listOf("settings.manage")))
        compose.onNodeWithText("上传自定义字体").performScrollTo().assertIsDisplayed()
    }

    @Test fun ordinaryUserCanChooseFontWithoutAdminTools() {
        openFonts(User(id = "qa", username = "普通账户"))
        compose.onNodeWithText("自定义测试字体").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("上传自定义字体").assertDoesNotExist()
        compose.onNodeWithText("删除", useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithText("诊断").assertDoesNotExist()
    }

    @Test fun accountStatisticsKeepLabelsVisibleAtNarrowWidthAndCombinedFontScale() {
        ThemeState.applyUiFontScale(context, 1.3f)
        client.libraryStore.refresh()
        compose.setContent {
            val configuration = Configuration(LocalConfiguration.current).apply {
                screenWidthDp = 320
                fontScale = 1.3f
            }
            val density = Density(LocalDensity.current.density, fontScale = 1.3f)
            CompositionLocalProvider(LocalConfiguration provides configuration, LocalDensity provides density) {
                Box(Modifier.width(320.dp)) {
                    AniPlayerTheme {
                        AccountScreen(client, User(id = "qa", username = "窄屏大字号测试账户"), AppUpdater(context, client), {}, {})
                    }
                }
            }
        }
        awaitText("已落盘集")
        listOf("追番中", "更新中", "已落盘集").forEach { label ->
            val node = compose.onNodeWithText(label).performScrollTo().assertIsDisplayed()
            val bounds = node.fetchSemanticsNode().boundsInRoot
            assertTrue("$label retains nonzero width and height", bounds.width > 0f && bounds.height > 0f)
            val layouts = mutableListOf<TextLayoutResult>()
            node.performSemanticsAction(SemanticsActions.GetTextLayoutResult) { action -> action(layouts) }
            assertTrue("$label is fully laid out without clipping", layouts.isNotEmpty() && layouts.none { it.hasVisualOverflow })
        }
        compose.onNodeWithText("99999", substring = true).assertIsDisplayed()
        screenshot("account-narrow-combined-font-statistics")
    }

    @Test fun pikPakProblemsUseAttentionFilterAndKeepProgressSeparate() {
        server.pikPak = true
        compose.setContent { AniPlayerTheme { TasksScreen(client, canViewRescue = true) } }
        awaitText("需关注 2")
        compose.onNodeWithText("全部 4").assertIsDisplayed()
        compose.onNodeWithText("自动滚动下载").assertIsDisplayed()
        compose.onNodeWithText("需关注 2").performClick()
        awaitText("提交任务 · PikPak 云存储空间不足")
        compose.onNodeWithText("取回本地 · 网络连接中断").assertIsDisplayed()
        compose.onNodeWithText("云端原件已保留", substring = true).assertExists()
        compose.onNodeWithTag("pikpak-progress").assertDoesNotExist()
        compose.onNodeWithText("当前分类没有任务").assertDoesNotExist()
        screenshot("pikpak-attention")
        compose.onNodeWithText("进行中 2").performClick()
        compose.onNodeWithText("PikPak 云存储空间不足", substring = true).assertDoesNotExist()
        compose.onNodeWithTag("pikpak-progress").assertIsDisplayed()
        screenshot("pikpak-transfer")
        compose.onNodeWithText("已结束 0").performScrollTo().performClick()
        compose.onNodeWithTag("pikpak-rescue").assertDoesNotExist()
    }

    @Test fun pikPakErrorDoesNotHideJobsAndRefreshRespectsPermissionLoss() {
        server.pikPak = true
        server.cloudStatus = 503
        compose.setContent { AniPlayerTheme { TasksScreen(client, canViewRescue = true) } }
        awaitText("暂时无法读取 PikPak 任务")
        compose.onNodeWithText("进度测试").assertIsDisplayed()
        server.cloudStatus = 200
        compose.onNodeWithText("重新加载 PikPak").performClick()
        awaitText("需关注 2")
        server.cloudStatus = 503
        compose.onNodeWithContentDescription("刷新任务").performClick()
        awaitText("刷新失败，暂时显示上次读取的进度")
        compose.onNodeWithText("需关注 2").assertIsDisplayed()
        server.cloudStatus = 403
        compose.onNodeWithContentDescription("刷新任务").performClick()
        awaitText("全部 1")
        compose.onNodeWithTag("pikpak-rescue").assertDoesNotExist()
        compose.onNodeWithText("进度测试").assertIsDisplayed()
    }

    @Test fun jobsWithoutMonitorPermissionSkipCloudQuery() {
        server.pikPak = true
        compose.setContent { AniPlayerTheme { TasksScreen(client, canViewRescue = false) } }
        awaitText("进度测试")
        compose.waitForIdle()
        assertTrue(server.cloudRequests.isEmpty())
        compose.onNodeWithTag("pikpak-rescue").assertDoesNotExist()
    }

    @Test fun taskFiltersRemainBelowGlassHeader() {
        compose.setContent { AniPlayerTheme { TasksScreen(client) } }
        awaitText("进度测试")
        val header = compose.onNodeWithText("后台任务").fetchSemanticsNode().boundsInRoot
        val filter = compose.onNodeWithText("全部 1").fetchSemanticsNode().boundsInRoot
        assertTrue("Task filters must be below the floating heading", filter.top >= header.bottom)
        screenshot("tasks-running")
    }

    @Test fun firstTaskLoadFailureOffersRetryAndRecovers() {
        server.failJobs = true
        compose.setContent { AniPlayerTheme { TasksScreen(client) } }
        awaitText("暂时无法读取任务")
        screenshot("tasks-first-load-error")
        compose.onNodeWithText("正在读取任务…").assertDoesNotExist()
        server.failJobs = false
        compose.onNodeWithText("重新加载").performClick()
        awaitText("进度测试")
        compose.onNodeWithText("暂时无法读取任务").assertDoesNotExist()
    }

    @Test fun cachedTasksStayVisibleWhenRefreshFails() {
        server.failJobs = true
        client.cache.put("jobs:v1", JobsPayload(jobs = listOf(Job(id = "cached", title = "缓存任务", status = "running"))))
        compose.setContent { AniPlayerTheme { TasksScreen(client) } }
        awaitText("刷新任务失败", substring = true)
        compose.onNodeWithText("缓存任务").assertIsDisplayed()
        screenshot("tasks-cached-refresh-error")
    }

    @Test fun cachedEmptyListKeepsEmptyContextWhenRefreshFails() {
        server.failJobs = true
        client.cache.put("jobs:v1", JobsPayload())
        compose.setContent { AniPlayerTheme { TasksScreen(client) } }
        awaitText("刷新任务失败", substring = true)
        compose.onNodeWithText("暂时没有后台任务").assertIsDisplayed()
        compose.onNodeWithText("暂时无法读取任务").assertDoesNotExist()
    }

    @Test fun failedCancellationDoesNotReportSuccess() {
        server.failActions = true
        compose.setContent { AniPlayerTheme { TasksScreen(client) } }
        awaitText("进度测试")
        compose.onNodeWithText("取消").performClick()
        awaitText("操作失败", substring = true)
        compose.onNodeWithText("已请求取消：进度测试").assertDoesNotExist()
        compose.onNodeWithText("进度测试").assertIsDisplayed()
    }

    @Test fun completedRecordDeletionUsesDeleteAction() {
        server.jobStatus = "succeeded"
        compose.setContent { AniPlayerTheme { TasksScreen(client) } }
        awaitText("进度测试")
        compose.onNodeWithText("取消").assertDoesNotExist()
        compose.onNodeWithText("删除").performClick()
        compose.waitUntil(8_000) { server.actions.isNotEmpty() }
        val action = JSONObject(server.actions.single())
        assertEquals("fixture-job", action.getString("job_id"))
        assertEquals("delete", action.getString("action"))
    }
}

private class SupportFixtureServer : AutoCloseable {
    private val server = ServerSocket(0, 20, InetAddress.getByName("127.0.0.1"))
    private val executor = Executors.newCachedThreadPool()
    @Volatile private var closed = false
    @Volatile var failJobs = false
    @Volatile var pikPak = false
    @Volatile var cloudStatus = 200
    val cloudRequests = CopyOnWriteArrayList<String>()
    @Volatile var failActions = false
    @Volatile var jobStatus = "running"
    val actions = CopyOnWriteArrayList<String>()
    val url = "http://127.0.0.1:${server.localPort}/"
    init {
        executor.execute {
            while (!closed) {
                val socket = try { server.accept() } catch (_: java.io.IOException) { break }
                executor.execute { handle(socket) }
            }
        }
    }
    private fun handle(socket: Socket) = socket.use {
        try {
            socket.soTimeout = 3000
            val reader = socket.getInputStream().bufferedReader()
            val request = reader.readLine() ?: return@use
            val path = request.split(" ").getOrNull(1)?.substringBefore('?').orEmpty()
            var length = 0
            while (true) {
                val line = reader.readLine() ?: break
                if (line.isEmpty()) break
                if (line.startsWith("Content-Length:", ignoreCase = true)) length = line.substringAfter(':').trim().toInt()
            }
            val body = CharArray(length)
            var read = 0
            while (read < length) {
                val count = reader.read(body, read, length - read)
                if (count < 0) break
                read += count
            }
            val isAction = path == "/api/v1/jobs/action"
            if (isAction) actions += String(body, 0, read)
            val cloud = path == "/api/v1/pikpak/rescue-tasks"
            if (cloud) cloudRequests += path
            val statusCode = if (cloud) cloudStatus else 200
            val unavailable = statusCode != 200 || (path == "/api/v1/jobs" && failJobs) || (isAction && failActions)
            val json = if (unavailable) """{"ok":false,"error":"Fixture unavailable"}""" else when (path) {
                "/api/v1/jobs" -> """{"ok":true,"jobs":[{"id":"fixture-job","title":"进度测试","status":"$jobStatus","percent":36,"message":"整理缓存","cancelable":true}]}"""
                "/api/v1/pikpak/rescue-tasks" -> if (!pikPak) """{"items":[]}""" else """
                    {"enabled":true,"bound":true,"rolling_enabled":true,"released_videos":2,
                     "items":[{"name":"星港纪事 · 07 · 夜航","phase":"running","phase_label":"云端下载中",
                               "progress":61.2,"size":3145728000,"completed_size":1925185536,"download_speed":7400000,"eta_seconds":180},
                              {"name":"小镇日记 · 04 · 雨声","phase":"complete","progress":100,
                               "failure":{"code":"network","stage":"retrieve","message":"网络连接中断","retry":"recovery"}}],
                     "failures":[{"name":"海岸线之外 · 12 · 最后的灯塔","phase":"failed",
                               "failure":{"code":"storage_full","stage":"submit","message":"PikPak 云存储空间不足","retry":"conditional"}}]}
                """.trimIndent()
                "/api/v1/catalog" -> """{"ok":true,"items":[{"id":1,"title":"统计测试番剧","user_followed":true,"summary":{"landed_count":99999}}]}"""
                "/api/v1/ui/fonts" -> """{"ok":true,"fonts":[{"id":"fixture-font","name":"自定义测试字体","format":"truetype","url":"/static/fonts/ui/fixture-font.ttf","size":128}]}"""
                "/api/v1/preferences" -> """{"ok":true,"preferences":{}}"""
                else -> """{"ok":true}"""
            }
            val bytes = json.toByteArray()
            val status = when {
                statusCode == 403 -> "403 Forbidden"
                unavailable -> "503 Service Unavailable"
                else -> "200 OK"
            }
            val output = socket.getOutputStream()
            output.write("HTTP/1.1 $status\r\nContent-Type: application/json\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n".toByteArray())
            output.write(bytes)
            output.flush()
        } catch (_: java.io.IOException) { }
    }
    override fun close() { closed = true; server.close(); executor.shutdownNow() }
}
