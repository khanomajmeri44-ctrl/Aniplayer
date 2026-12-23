package app.aniplayer.shared.store

import app.aniplayer.shared.model.MoveWatchRoomRequest
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.model.WatchRoom
import app.aniplayer.shared.model.WatchRoomState
import app.aniplayer.shared.playback.PlaybackViewState
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class WatchRoomSyncTest {
    private fun state(
        position: Double,
        playing: Boolean = true,
        buffering: Boolean = false,
        rate: Double = 1.0,
        serverTime: Double = 100.0,
    ) = WatchRoomState(
        position = position,
        duration = 1000.0,
        playing = playing,
        buffering = buffering,
        playbackRate = rate,
        serverTime = serverTime,
    )

    @Test
    fun pausedOrBufferingStateFreezesPosition() {
        assertEquals(30.0, WatchRoomSync.expectedPosition(state(30.0, playing = false), nowSeconds = 140.0))
        assertEquals(30.0, WatchRoomSync.expectedPosition(state(30.0, buffering = true), nowSeconds = 140.0))
    }

    @Test
    fun playingStateExtrapolatesWithRateAndClockSkew() {
        // 40s 基准 + 40s 墙钟差 × 1.25 倍速。
        assertEquals(90.0, WatchRoomSync.expectedPosition(state(40.0, rate = 1.25), nowSeconds = 140.0))
        // server_time 在本地时钟之前（延迟到达的旧帧）不产生负外推。
        assertEquals(40.0, WatchRoomSync.expectedPosition(state(40.0), nowSeconds = 30.0))
    }

    @Test
    fun correctorIgnoresSmallDrift() {
        val corrector = GuestCorrector()
        assertNull(corrector.shouldCorrect(state(30.0), localAbsolute = 30.8, nowSeconds = 100.0))
    }

    @Test
    fun correctorSeeksOnLargeDriftThenSupressesRetries() {
        val corrector = GuestCorrector()
        // 漂移 2.5s → 首次修正到期望位置。
        val target = corrector.shouldCorrect(state(30.0), localAbsolute = 27.5, nowSeconds = 100.0)
        assertEquals(30.0, target)
        // 1s 后仍漂移（未及追上）→ 重试间隔内抑制，不打断播放。
        assertNull(corrector.shouldCorrect(state(30.0), localAbsolute = 28.4, nowSeconds = 101.0))
        // 3s 后仍在漂移 → 再次允许修正（期望位置含时钟外推 33 + 3×1）。
        assertEquals(36.0, corrector.shouldCorrect(state(33.0), localAbsolute = 30.6, nowSeconds = 103.0))
    }

    @Test
    fun correctorTreatsHostJumpAsImmediate() {
        val corrector = GuestCorrector()
        assertEquals(30.0, corrector.shouldCorrect(state(30.0), localAbsolute = 28.5, nowSeconds = 100.0))
        // 房主跳到远处：即使处于重试抑制窗口也立即跟随（期望位置含时钟外推）。
        assertEquals(90.5, corrector.shouldCorrect(state(90.0), localAbsolute = 30.4, nowSeconds = 100.5))
    }

    @Test
    fun firstOrdinaryDriftDoesNotInterruptAnInProgressBuffer() {
        val corrector = GuestCorrector()
        assertNull(corrector.shouldCorrect(state(30.0), localAbsolute = 30.0, nowSeconds = 100.0))
        assertNull(corrector.shouldCorrect(
            state(32.0, serverTime = 102.0), localAbsolute = 30.0, nowSeconds = 102.0,
            playerPlaying = false, playerBuffering = true,
        ))
    }

    @Test
    fun heartbeatGapDuringLocalBufferingDoesNotLookLikeAHostSeek() {
        val corrector = GuestCorrector()
        assertEquals(30.0, corrector.shouldCorrect(state(30.0), localAbsolute = 20.0, nowSeconds = 100.0))
        assertNull(corrector.shouldCorrect(
            state(36.0, serverTime = 106.0), localAbsolute = 30.0, nowSeconds = 106.0,
            playerPlaying = false, playerBuffering = true,
        ))
        assertEquals(70.0, corrector.shouldCorrect(
            state(70.0, serverTime = 106.4), localAbsolute = 30.0, nowSeconds = 106.4,
            playerPlaying = false, playerBuffering = true,
        ))
    }

    @Test
    fun correctorResetForcesNextCorrection() {
        val corrector = GuestCorrector()
        assertEquals(30.0, corrector.shouldCorrect(state(30.0), localAbsolute = 27.0, nowSeconds = 100.0))
        corrector.reset()
        // reset 后视为首帧：同值漂移仍立即修正（重连/换集场景；浮点外推用 delta 断言）。
        val target = corrector.shouldCorrect(state(31.0), localAbsolute = 28.0, nowSeconds = 100.2)
        assertEquals(31.2, target ?: 0.0, 1e-9)
    }

    @Test
    fun correctorChasesSeamlesslyWithinBuffer() {
        val corrector = GuestCorrector()
        // 首帧直通：大跳落位 100（接受一次重新缓冲）。
        assertEquals(100.0, corrector.shouldCorrect(state(100.0), localAbsolute = 10.0, nowSeconds = 100.0))
        // 落位缓冲期间房主继续推进：缓冲中的普通漂移不追，等落位后再评估。
        assertNull(corrector.shouldCorrect(state(100.0), localAbsolute = 10.0, nowSeconds = 103.4,
            playerBuffering = true, bufferedEndSeconds = 10.0))
        // 播放恢复但缓冲还没长出来：不打断，继续播放攒缓冲。
        assertNull(corrector.shouldCorrect(state(100.0), localAbsolute = 100.0, nowSeconds = 103.8,
            playerPlaying = true, bufferedEndSeconds = 101.5))
        // 缓冲长到目标可直达（目标 ≤ 缓冲前沿-3）：原地无感 seek，不 rebuffer。
        assertEquals(105.1, corrector.shouldCorrect(state(100.0), localAbsolute = 102.0, nowSeconds = 105.1,
            playerPlaying = true, bufferedEndSeconds = 109.0) ?: 0.0, 1e-9)
        // 目标超出缓冲，但前沿-余量离当前不远：边缘跳攒进度（已缓冲内容，无感）。
        assertEquals(108.5, corrector.shouldCorrect(state(100.0), localAbsolute = 105.8, nowSeconds = 108.9,
            playerPlaying = true, bufferedEndSeconds = 111.5) ?: 0.0, 1e-9)
        // 攒够后下一次直达（重试间隔须先过去）。
        assertEquals(112.4, corrector.shouldCorrect(state(100.0), localAbsolute = 109.3, nowSeconds = 112.4,
            playerPlaying = true, bufferedEndSeconds = 116.0) ?: 0.0, 1e-9)
    }

    @Test
    fun correctorForcesAfterLongUnsettledChase() {
        val corrector = GuestCorrector()
        assertEquals(50.0, corrector.shouldCorrect(state(50.0), localAbsolute = 40.0, nowSeconds = 100.0))
        // 缓冲始终不足：每次评估都不产生修正（首帧心跳先桥接住房主位置差）。
        assertNull(corrector.shouldCorrect(state(50.0), localAbsolute = 52.5, nowSeconds = 102.5,
            playerPlaying = true, bufferedEndSeconds = 54.0))
        var now = 104.0
        while (now <= 118.0) {
            assertNull(corrector.shouldCorrect(state(50.0), localAbsolute = 50.0, nowSeconds = now,
                playerPlaying = true, bufferedEndSeconds = 52.0))
            now += 2.0
        }
        // 15s+ 未收敛：强制落位一次，摆脱死等。
        assertEquals(69.5, corrector.shouldCorrect(state(50.0), localAbsolute = 50.0, nowSeconds = 119.5,
            playerPlaying = true, bufferedEndSeconds = 52.0) ?: 0.0, 1e-9)
    }

    @Test
    fun correctorSeeksBackWhenGuestAhead() {
        val corrector = GuestCorrector()
        assertEquals(30.0, corrector.shouldCorrect(state(30.0), localAbsolute = 27.0, nowSeconds = 100.0))
        // 房主小幅回跳：宾客超前 → 直接落位（无缓冲信息时维持直接修正）。
        assertEquals(28.6, corrector.shouldCorrect(state(26.0), localAbsolute = 31.0, nowSeconds = 102.6) ?: 0.0, 1e-9)
    }

    @Test
    fun correctorFallsBackToDirectSeekWithoutBufferInfo() {
        val corrector = GuestCorrector()
        assertEquals(30.0, corrector.shouldCorrect(state(30.0), localAbsolute = 27.0, nowSeconds = 100.0))
        // 缓冲信息缺失（NaN）：普通漂移按原有直接落位处理。
        assertEquals(33.6, corrector.shouldCorrect(state(31.0), localAbsolute = 30.0, nowSeconds = 102.6) ?: 0.0, 1e-9)
    }

    @Test
    fun hostThrottleMatchesServerWindow() {
        var now = 1_000L
        val throttle = HostStateThrottle(nowMillis = { now })
        assertTrue(throttle.shouldSend())
        now += 39
        assertFalse(throttle.shouldSend())
        now += 1
        assertTrue(throttle.shouldSend())
        now += 1
        assertFalse(throttle.shouldSend())
    }

    @Test
    fun softPlaybackRateConvergesModerateDriftAndRespectsDeadzoneAndBounds() {
        assertEquals(1.0f, WatchRoomSync.softPlaybackRate(1.0, 0.10), 1e-4f)
        assertEquals(1.5f, WatchRoomSync.softPlaybackRate(1.5, -0.14), 1e-4f)
        assertEquals(1.05f, WatchRoomSync.softPlaybackRate(1.0, 1.0), 1e-4f)
        assertEquals(1.10f, WatchRoomSync.softPlaybackRate(1.0, 3.0), 1e-4f)
        assertEquals(0.92f, WatchRoomSync.softPlaybackRate(1.0, -3.0), 1e-4f)
        assertEquals(1.375f, WatchRoomSync.softPlaybackRate(1.25, 2.0), 1e-4f)
        assertEquals(1.0f, WatchRoomSync.softPlaybackRate(1.0, 4.5), 1e-4f)
        assertEquals(1.0f, WatchRoomSync.softPlaybackRate(1.0, Double.NaN), 1e-4f)
    }

    @Test
    fun guestPlaybackFollowerUsesSoftRateForSmallDriftStabilizesAfterJumpAndPausesAfterGrace() {
        val follower = GuestPlaybackFollower()
        val request = PlaybackRequest(bangumiId = 7, episode = 1.0, file = 0, title = "Ep 1")
        val source = PlaybackSource(
            url = "https://example/video.mp4",
            isHls = false,
            sourceStartSeconds = 0.0,
            durationSeconds = 1000.0,
        )
        fun ready(pos: Double, buffered: Double = pos + 10.0, playing: Boolean = true, buffering: Boolean = false) =
            PlaybackViewState.Ready(
                request = request,
                source = source,
                playing = playing,
                buffering = buffering,
                positionSeconds = pos,
                durationSeconds = 1000.0,
                bufferedSeconds = buffered,
                volume = 1f,
                muted = false,
            )

        // Initial join aligns immediately.
        val initial = follower.follow(state(50.0, serverTime = 100.0), ready(pos = 0.0), now = 100.0)
        assertEquals(50.0, initial?.position ?: -1.0, 1e-6)

        // Small 1.5s drift after stabilization window converges smoothly via rate with zero seek.
        val smooth = follower.follow(state(54.5, serverTime = 103.0), ready(pos = 53.0), now = 103.0)
        assertNull(smooth?.position)
        assertTrue((smooth?.rate ?: 1.0f) > 1.04f)

        // Host jump >4s seeks immediately, then stabilization window suppresses back-to-back seeks.
        val jumped = follower.follow(state(200.0, serverTime = 104.0), ready(pos = 54.0), now = 104.0)
        assertEquals(200.0, jumped?.position ?: -1.0, 1e-6)
        val warmup = follower.follow(state(201.0, serverTime = 105.0), ready(pos = 197.0), now = 105.0)
        assertNull(warmup?.position)

        // Short host stall <1.2s absorbed, then pauses once >=1.2s elapses.
        val absorbed = follower.follow(
            state(205.0, buffering = true, serverTime = 109.0), ready(pos = 204.5, buffered = 215.0), now = 109.0,
        )
        assertNull(absorbed)
        val paused = follower.follow(
            state(205.0, buffering = true, serverTime = 110.3), ready(pos = 205.0, buffered = 215.0), now = 110.3,
        )
        assertEquals(false, paused?.playing)
    }

    @Test
    fun moveWatchRoomRequestCarriesOptionalTitleAndSuspendedHostRoomState() {
        val json = Json { encodeDefaults = false }
        val withTitle = json.encodeToString(MoveWatchRoomRequest(12, 1.0, 0, "Anime B · 第 1 集"))
        assertTrue(withTitle.contains("\"bangumi_id\":12"))
        assertTrue(withTitle.contains("\"title\":\"Anime B · 第 1 集\""))
        val withoutTitle = json.encodeToString(MoveWatchRoomRequest(12, 1.0, 0))
        assertFalse(withoutTitle.contains("title"))
        val suspended = WatchRoomViewState(
            suspendedHostRoom = WatchRoom(id = "rm-1", name = "Night", bangumiId = 7, episode = 3.0),
        )
        assertEquals("rm-1", suspended.suspendedHostRoom?.id)
    }
}
