package app.aniplayer.ui.screens.player

import app.aniplayer.shared.model.AniPlayerException
import app.aniplayer.shared.model.DanmuAccountResult
import app.aniplayer.shared.model.DanmuPlayMatchResult
import app.aniplayer.shared.model.DanmuPlaySendResult
import app.aniplayer.shared.model.DanmuPlayStatus
import app.aniplayer.shared.model.PlaybackMediaKey
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CoroutineScope
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 发送弹幕控制器流程（对齐 web useWatchDanmuSend）：match→send 两段式、
 * 校验前置、409 触发登录态刷新、错误文案透传。Unconfined 使 launch 在
 * 无真实挂起的桩下同步完成，直接断言终态。
 */
class DanmuSendControllerTest {

    private class Fixture(
        var loggedIn: Boolean = true,
        var matchEpisodeId: Long = 800123456L,
        var sendError: Throwable? = null,
        var matchError: Throwable? = null,
    ) {
        val matches = mutableListOf<PlaybackMediaKey>()
        var media: PlaybackMediaKey? = PlaybackMediaKey(9, 12.5, 2, "sp")
        var acknowledged = true
        val sends = mutableListOf<Tuple5>()
        var statusCalls = 0
        var position = 123.4
        var matching: () -> Unit = {}

        fun controller() = DanmuSendController(
            scope = CoroutineScope(Dispatchers.Unconfined),
            playback = { media?.let { DanmuMoment(it, position) } },
            statusCall = { statusCalls++; DanmuPlayStatus(ok = true, loggedIn = loggedIn) },
            bindCall = { DanmuAccountResult(ok = true, loggedIn = true) },
            unbindCall = { DanmuAccountResult(ok = true, loggedIn = false) },
            matchCall = { key ->
                matches += key
                matching()
                matchError?.let { throw it }
                DanmuPlayMatchResult(ok = true, episodeId = matchEpisodeId)
            },
            sendCall = { episodeId, text, mode, color, position ->
                sends += Tuple5(episodeId, text, mode, color, position)
                sendError?.let { throw it }
                DanmuPlaySendResult(ok = true, sent = acknowledged)
            },
        )
    }

    private data class Tuple5(val episodeId: Long, val text: String, val mode: Int, val color: Int, val position: Double)

    @Test
    fun positionIsCapturedBeforeWaitingForMatch() {
        val fixture = Fixture()
        fixture.matching = { fixture.position += 35.0 }
        fixture.controller().send("当下", 0, 0xFFFFFF)
        assertEquals(123.4, fixture.sends.single().position, 0.001)
    }

    @Test
    fun `send resolves episode via match then posts at current position`() {
        val fixture = Fixture()
        val controller = fixture.controller()
        controller.send("前方高能", mode = 1, color = 0xFF7204)

        assertEquals(listOf(fixture.media), fixture.matches)
        assertEquals(1, fixture.sends.size)
        assertEquals(800123456L, fixture.sends.single().episodeId)
        assertEquals("前方高能", fixture.sends.single().text)
        assertEquals(1, fixture.sends.single().mode)
        assertEquals(0xFF7204, fixture.sends.single().color)
        assertEquals(123.4, fixture.sends.single().position, 0.001)
        assertFalse(controller.noteError)
        assertEquals("已发送到弹弹play（第 123 秒）", controller.note)
        assertFalse(controller.busy)
    }

    @Test
    fun `blank or overlong text fails fast without calling apis`() {
        val fixture = Fixture()
        val controller = fixture.controller()
        controller.send("   ", 0, 0xFFFFFF)
        assertTrue(controller.noteError)
        assertEquals("弹幕内容不能为空", controller.note)
        controller.send("字".repeat(101), 0, 0xFFFFFF)
        assertEquals("弹幕最多 100 字", controller.note)
        assertTrue(fixture.matches.isEmpty())
        assertTrue(fixture.sends.isEmpty())
    }

    @Test
    fun unavailableMediaDoesNotTriggerAMatch() {
        val fixture = Fixture()
        fixture.media = null
        val controller = fixture.controller()
        controller.send("弹幕", 0, 0xFFFFFF)
        assertTrue(controller.noteError)
        assertTrue(fixture.matches.isEmpty())
        assertTrue(fixture.sends.isEmpty())
    }

    @Test
    fun changedMediaAfterResolutionCancelsDelivery() {
        val starting = PlaybackMediaKey(10, 1.0, 0, "tv")
        for (other in listOf(null, starting.copy(episodeKind = "sp"), starting.copy(file = 1),
            starting.copy(episode = 1.5), starting.copy(bangumiId = 11))) {
            val fixture = Fixture()
            fixture.media = starting
            fixture.matching = { fixture.media = other }
            val controller = fixture.controller()
            controller.send("只在原剧集播放", 0, 0xFFFFFF) { error("Unsent draft") }
            assertEquals(listOf(starting), fixture.matches)
            assertTrue(fixture.sends.isEmpty())
            assertFalse(controller.busy)
        }
    }

    @Test
    fun clearDraftOnlyAfterAValidDestinationAndAcknowledgedPost() {
        val fixture = Fixture(matchEpisodeId = 0)
        var cleared = 0
        val controller = fixture.controller()
        fun submit() = controller.send("保留草稿", 0, 0xFFFFFF) { cleared++ }
        submit()
        assertTrue(fixture.sends.isEmpty())
        fixture.matchEpisodeId = 320L
        fixture.matchError = AniPlayerException.Http(status = 404, userMessage = "请先选择目标")
        submit()
        assertEquals(0, cleared)
        fixture.matchError = null
        fixture.acknowledged = false
        submit()
        assertEquals(0, cleared)
        assertTrue(controller.noteError)
        fixture.acknowledged = true
        submit()
        assertEquals(1, cleared)
        assertFalse(controller.noteError)
    }

    @Test
    fun `http 409 during send surfaces message and refreshes status`() {
        val fixture = Fixture()
        fixture.sendError = AniPlayerException.Http(status = 409, userMessage = "弹弹play登录已失效，请重新连接账号")
        fixture.loggedIn = false
        val controller = fixture.controller()
        controller.send("会失败的弹幕", 0, 0xFFFFFF)

        assertTrue(controller.noteError)
        assertEquals("弹弹play登录已失效，请重新连接账号", controller.note)
        // 409 → 自动刷新登录态（面板据此切回登录区）
        assertEquals(1, fixture.statusCalls)
        assertEquals(false, controller.loggedIn)
        assertFalse(controller.busy)
    }

    @Test
    fun `match not collected surfaces server message`() {
        val fixture = Fixture()
        fixture.matchError = AniPlayerException.Http(status = 404, userMessage = "弹弹play未收录该集, 无法发送弹幕")
        val controller = fixture.controller()
        controller.send("弹幕", 0, 0xFFFFFF)
        assertTrue(controller.noteError)
        assertEquals("弹弹play未收录该集, 无法发送弹幕", controller.note)
        assertTrue(fixture.sends.isEmpty())
    }

    @Test
    fun `refreshStatus and unbind update loggedIn`() {
        val fixture = Fixture(loggedIn = false)
        val controller = fixture.controller()
        assertNull(controller.loggedIn)
        controller.refreshStatus()
        assertEquals(false, controller.loggedIn)

        controller.bind("valid-token-abc")
        assertEquals(true, controller.loggedIn)
        assertEquals("弹弹play账号已连接", controller.note)

        controller.unbind()
        assertEquals(false, controller.loggedIn)
        assertFalse(controller.noteError)
    }
}
