package app.aniplayer.ui

import android.content.res.Configuration
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.*
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.User
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.ui.screens.DetailScreen
import app.aniplayer.ui.screens.DiscoverScreen
import app.aniplayer.ui.screens.EpisodeActionSheet
import app.aniplayer.ui.theme.AniPlayerTheme
import app.aniplayer.ui.theme.ThemeState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test

/** Real components/client plus loopback only; submissions never leave this local fixture. */
class CatalogInteractionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var fixture: CatalogInteractionFixture
    private lateinit var client: AniPlayerClient
    private var originalScale = 1f
    private val context get() = InstrumentationRegistry.getInstrumentation().targetContext
    @Before fun setup() {
        fixture = CatalogInteractionFixture()
        client = AniPlayerClient(fixture.url, InMemorySecureCookieStore(), CatalogFixturePlayer, allowInsecureHttp = true, diskCache = CatalogMemoryDiskCache())
        originalScale = ThemeState.uiFontScale
    }
    @After fun cleanup() { ThemeState.applyUiFontScale(context, originalScale); client.close(); fixture.close() }
    private fun await(text: String) = compose.waitUntil(12_000) { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }
    private fun preview(index: Int): CatalogInteractionFixture.Pending {
        compose.waitUntil(12_000) { fixture.previews.size > index }
        return fixture.previews[index]
    }
    private fun settle(request: CatalogInteractionFixture.Pending) {
        compose.waitUntil(12_000) { request.sent }
        // A released local HTTP response still needs to reach the client's main-thread state.
        android.os.SystemClock.sleep(400)
        compose.waitForIdle()
    }
    private fun discover() {
        compose.setContent { AniPlayerTheme { DiscoverScreen(client, User(id = "qa", username = "QA"), {}) } }
        await("作品 A")
    }
    @Test fun roomsArrivingBeforeCalendarStayBelowSearch() = checkRoomHeader(roomsFirst = true)

    @Test fun roomsArrivingAfterCalendarStayBelowSearch() = checkRoomHeader(roomsFirst = false)

    private fun checkRoomHeader(roomsFirst: Boolean) {
        val calendar = CatalogInteractionFixture.Pending("calendar", "").also { fixture.heldCalendar = it }
        val rooms = CatalogInteractionFixture.Pending("rooms", "").also { fixture.heldRooms = it }
        val oldGlass = ThemeState.liquidGlass
        val selected = mutableListOf<String>()
        ThemeState.setLiquidGlass(true, context)
        try {
            compose.setContent {
                AniPlayerTheme {
                    Box(Modifier.width(390.dp).height(660.dp)) {
                        DiscoverScreen(client, User(id = "qa", username = "QA"), { selected.add(it.id) })
                    }
                }
            }
            await("搜索")
            compose.waitForIdle()
            fun listing() {
                // Exercise a scrollable grid. A short catalog cannot retain a displaced anchor.
                val cards = (1..30).joinToString(",") { """{"id":$it,"title":"今日放送 $it"}""" }
                calendar.complete("""{"items":[$cards]}""")
                await("今日放送 1")
            }
            if (!roomsFirst) listing()
            rooms.complete("""{"rooms":[{"id":"watch-a","name":"周末放映","host_connected":true,"members":2}]}""")
            await("周末放映")
            val firstSearch = compose.onNodeWithText("搜索", useUnmergedTree = true).fetchSemanticsNode().boundsInRoot
            val heading = compose.onNodeWithText("一起看 · 1 个房间").fetchSemanticsNode().boundsInRoot
            assertTrue("initial heading $heading is covered by $firstSearch", heading.top >= firstSearch.bottom)
            if (roomsFirst) listing()
            compose.waitForIdle()
            val search = compose.onNodeWithText("搜索").fetchSemanticsNode().boundsInRoot
            val room = compose.onNodeWithText("周末放映")
            val row = room.assertIsDisplayed().fetchSemanticsNode().boundsInRoot
            assertTrue("room $row overlaps the fixed search header $search", row.top >= search.bottom)
            room.performTouchInput { click() }
            compose.runOnIdle { assertEquals(listOf("watch-a"), selected) }
        } finally {
            ThemeState.setLiquidGlass(oldGlass, context)
        }
    }

    private fun screenshot(name: String) {
        compose.waitForIdle()
        val bitmap = InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot()
        val directory = java.io.File(context.getExternalFilesDir(null), "catalog-interaction").apply { mkdirs() }
        java.io.File(directory, "$name.png").outputStream().use { bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it) }
        bitmap.recycle()
    }
    private fun closeSheet() { compose.onNodeWithContentDescription("关闭追番面板").performClick(); compose.waitForIdle() }

    @Test fun reopeningSameWorkRejectsOlderSuccessfulPreview() {
        discover()
        compose.onNodeWithText("作品 A").performClick()
        val old = preview(0)
        closeSheet()
        compose.onNodeWithText("作品 A").performClick()
        val current = preview(1)
        current.complete(fixture.detail(42, "当前重新打开的预览"))
        await("当前重新打开的预览")
        old.complete(fixture.detail(42, "过期的首次预览"))
        settle(old)
        compose.onNodeWithText("当前重新打开的预览").assertIsDisplayed()
        compose.onNodeWithText("过期的首次预览").assertDoesNotExist()
        compose.onNode(hasText("资源要求") and hasSetTextAction()).performScrollTo().performClick()
        screenshot("discover-requirements-focused")
        InstrumentationRegistry.getInstrumentation().sendKeyDownUpSync(android.view.KeyEvent.KEYCODE_BACK)
    }

    @Test fun retryFromClosedInstanceCannotClearNewLoadingOrPublishOldFailure() {
        discover()
        compose.onNodeWithText("作品 A").performClick()
        preview(0).complete("{\"error\":\"首次读取失败\"}", 503)
        await("重新读取")
        compose.onNodeWithText("重新读取").performClick()
        val oldRetry = preview(1)
        closeSheet()
        compose.onNodeWithText("作品 A").performClick()
        val current = preview(2)
        oldRetry.complete("{\"error\":\"过期重试失败\"}", 503)
        settle(oldRetry)
        compose.onNodeWithText("正在读取作品…").assertIsDisplayed()
        compose.onNodeWithText("重新读取").assertDoesNotExist()
        current.complete(fixture.detail(42, "本次读取成功"))
        await("本次读取成功")
        compose.onNodeWithText("本次读取成功").assertIsDisplayed()
    }

    @Test fun subgroupAtoBtoARejectsOldLoadingAndErrorCompletions() {
        discover()
        compose.onNodeWithText("作品 A").performClick()
        preview(0).complete(fixture.detail(42, "手动追番作品"))
        await("手动追番作品")
        compose.onNode(isToggleable()).performClick()
        compose.onNodeWithText("A 组").performScrollTo().performClick()
        val oldA = preview(1)
        compose.onNodeWithText("B 组").performScrollTo().performClick()
        val oldB = preview(2)
        compose.onNodeWithText("A 组").performScrollTo().performClick()
        val currentA = preview(3)
        oldA.complete("{\"error\":\"过期 A 组错误\"}", 503)
        oldB.complete(fixture.detail(42, "过期 B 组作品", "过期 B 组资源"))
        settle(oldA); settle(oldB)
        compose.onNodeWithText("正在读取 RSS…").performScrollTo().assertIsDisplayed()
        currentA.complete(fixture.detail(42, "手动追番作品", "当前 A 组资源"))
        await("当前 A 组资源")
        compose.onNodeWithText("当前 A 组资源").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("RSS 预览获取失败", substring = true).assertDoesNotExist()
        compose.onNodeWithText("过期 B 组资源").assertDoesNotExist()
    }

    @Test fun submittedSubscriptionSuccessDoesNotAppearInAnotherWorksSheet() = subscriptionFeedbackStaysScoped(200)
    @Test fun submittedSubscriptionFailureDoesNotAppearInAnotherWorksSheet() = subscriptionFeedbackStaysScoped(400)
    private fun subscriptionFeedbackStaysScoped(status: Int) {
        discover()
        compose.onNodeWithText("作品 A").performClick()
        preview(0).complete(fixture.detail(42, "A 的订阅面板"))
        await("A 的订阅面板")
        compose.onNode(hasText("追番") and hasClickAction()).performScrollTo().performClick()
        compose.waitUntil(12_000) { fixture.subscriptions.isNotEmpty() }
        val submitted = fixture.subscriptions.single()
        closeSheet()
        compose.onNodeWithText("作品 B").performClick()
        preview(1).complete(fixture.detail(43, "B 的订阅面板"))
        await("B 的订阅面板")
        submitted.complete(if (status == 200) "{\"ok\":true}" else "{\"error\":\"A 的订阅失败\"}", status)
        settle(submitted)
        compose.onNodeWithText("B 的订阅面板").assertIsDisplayed()
        compose.onNodeWithText("已加入后台任务", substring = true).assertDoesNotExist()
        compose.onNodeWithText("A 的订阅失败", substring = true).assertDoesNotExist()
        compose.onNode(hasText("追番") and hasClickAction()).performScrollTo().assertIsEnabled()
    }

    @Test fun narrowExpandedDetailKeepsInstallmentAndResourceActionsReachable() = expandedDetail(320)
    @Test fun wideExpandedDetailKeepsHeroActionsAndEpisodeViewportReachable() = expandedDetail(840)
    @Test fun resourceReplacementGroupsAndFooterRemainReachableWithEnlargedFonts() {
        ThemeState.applyUiFontScale(context, 1.3f)
        compose.setContent {
            val density = LocalDensity.current
            CompositionLocalProvider(LocalDensity provides Density(density.density, 1.3f)) {
                AniPlayerTheme { EpisodeActionSheet(client, 42, fixture.missing, {}, {}) }
            }
        }
        await("云端换源")
        compose.onNodeWithText("云端换源").performScrollTo().performClick()
        val group = "长名字字幕组 10 · 完整资源名称"
        await(group)
        compose.onNodeWithText(group).performScrollTo().assertIsDisplayed().performClick()
        compose.waitUntil(12_000) { fixture.replacementPreviews.any { org.json.JSONObject(it).optLong("subgroup_id") == 10L } }
        fixture.replacementPreviews.forEach {
            val body = org.json.JSONObject(it)
            assertTrue("Layout verification never submits replacement", body.optBoolean("dry_run"))
            assertEquals(42, body.getInt("bangumi_id"))
            assertEquals(83.0, body.getJSONArray("episodes").getDouble(0), .001)
        }
        compose.onNodeWithText("提交换源").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("返回").assertIsDisplayed()
        val bitmap = androidx.test.platform.app.InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot()
        val directory = java.io.File(context.getExternalFilesDir(null), "catalog-interaction").apply { mkdirs() }
        java.io.File(directory, "resource-replacement-large-font.png").outputStream().use { bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it) }
        bitmap.recycle()
    }
    private fun expandedDetail(width: Int) {
        ThemeState.applyUiFontScale(context, 1.3f)
        client.libraryStore.refresh()
        client.detailStore.load(42)
        compose.setContent {
            val density = LocalDensity.current
            val config = Configuration(LocalConfiguration.current).apply { screenWidthDp = width }
            CompositionLocalProvider(LocalDensity provides Density(density.density, 1.3f), LocalConfiguration provides config) {
                AniPlayerTheme {
                    Box(Modifier.width(width.dp).height(600.dp)) { DetailScreen(client, {}, {}, {}) }
                }
            }
        }
        await(fixture.summary)
        compose.onNodeWithText(fixture.summary).performClick()
        compose.waitForIdle()
        // Check viewport/action reachability before measuring the expanded text.
        fun ensureFollowReachable() {
            val follow = compose.onNodeWithText("追番")
            if (runCatching { follow.assertIsDisplayed() }.isFailure) follow.performScrollTo().assertIsDisplayed()
        }
        if (width >= 840) ensureFollowReachable()
        compose.onNodeWithText("剧集列表").assertIsDisplayed()
        compose.onNodeWithText("第二篇章").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("第 11 集资源操作").performScrollTo().assertIsDisplayed()
        if (width < 840) ensureFollowReachable()
        val summaryLayouts = mutableListOf<TextLayoutResult>()
        val layoutAction = compose.onNodeWithText(fixture.summary).fetchSemanticsNode().config[SemanticsActions.GetTextLayoutResult].action
        assertTrue(layoutAction?.invoke(summaryLayouts) == true)
        // Twelve explicit paragraphs, potentially wrapped, must retain the approved 12-line expansion.
        assertEquals(12, summaryLayouts.single().lineCount)
        screenshot("detail-expanded-$width")
        compose.onNodeWithContentDescription("第 11 集资源操作").performScrollTo().performClick()
        await("第 11 集 · 待补资源")
        compose.onNodeWithText("第 11 集 · 待补资源").assertIsDisplayed()
    }
}
