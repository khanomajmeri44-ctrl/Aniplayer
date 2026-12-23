package app.aniplayer.shared.playback

import app.aniplayer.shared.model.OkResponse
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.model.SubtitlesPayload
import app.aniplayer.shared.model.TranscodeControl
import app.aniplayer.shared.model.TranscodeSource
import app.aniplayer.shared.model.TranscodeStart
import app.aniplayer.shared.model.TranscodeStatus
import app.aniplayer.shared.model.VideoFile
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.model.WatchProgressPayload
import app.aniplayer.shared.model.WatchProgressSaved
import app.aniplayer.shared.model.WatchProgressUpdate
import app.aniplayer.shared.repository.PlaybackRepository
import app.aniplayer.shared.store.PlaybackStore
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertTrue

/**
 * 长按快进模式选择与跳秒循环（Web 端 sync47 对齐）：直连源用周期跳秒
 * （playbackRate 倍速会把带宽需求抬到 N× 码率导致缓冲排空），HLS 转码源
 * 保持倍速、松手恢复原速。
 */
@OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
class PlayerHoldFastForwardTest {

    // ---------- 纯函数 ----------

    @Test
    fun skipTargetAdvancesByHoldSkipSeconds() {
        assertEquals(11.25, holdSkipTarget(10.0, 1_200.0))
    }

    @Test
    fun skipTargetClampsToDuration() {
        assertEquals(100.0, holdSkipTarget(99.5, 100.0))
    }

    @Test
    fun skipTargetWithoutDurationStillAdvances() {
        assertEquals(11.25, holdSkipTarget(10.0, 0.0))
    }

    @Test
    fun rateHoldOnlyForHlsSource() {
        assertTrue(isRateHoldSource(true))
        assertFalse(isRateHoldSource(false))
    }

    // ---------- 控制器 ----------

    @Test
    fun directSourceHoldSeeksPeriodicallyWithoutRateChange() = runTest {
        val player = FakePlayer()
        val coordinator = coordinator(FakeRepo(compatibilityRequired = false), player, this)
        val store = PlaybackStore(coordinator)
        coordinator.open(REQUEST)
        runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertFalse(ready.source.isHls)

        val controller = PlayerHoldFastForwardController(store, this)
        controller.start(ready)
        runCurrent()
        advanceTimeBy(PLAYER_HOLD_TICK_MS)
        runCurrent()
        advanceTimeBy(PLAYER_HOLD_TICK_MS)
        runCurrent()

        assertEquals(listOf(1.25, 2.5, 3.75), player.seeks)
        // 跳秒模式不得触碰倍速：openInternal 起播那一次 1.0 之外没有任何新调用。
        assertEquals(listOf(1.0f), player.rates)

        controller.stop()
        advanceTimeBy(PLAYER_HOLD_TICK_MS * 3)
        runCurrent()
        assertEquals(listOf(1.25, 2.5, 3.75), player.seeks, "stop() must end the tick loop")
        coordinator.shutdown()
    }

    @Test
    fun hlsSourceHoldChangesRateAndRestoresOnStop() = runTest {
        val player = FakePlayer()
        val coordinator = coordinator(FakeRepo(compatibilityRequired = true), player, this)
        val store = PlaybackStore(coordinator)
        coordinator.open(REQUEST)
        runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(ready.source.isHls)

        val controller = PlayerHoldFastForwardController(store, this)
        controller.start(ready)
        runCurrent()
        advanceTimeBy(PLAYER_HOLD_TICK_MS * 2)
        runCurrent()

        assertEquals(listOf(1.0f, PLAYER_HOLD_RATE), player.rates)
        assertEquals(emptyList(), player.seeks, "rate-hold mode must not seek")

        controller.stop()
        runCurrent()
        assertEquals(listOf(1.0f, PLAYER_HOLD_RATE, 1.0f), player.rates)
        coordinator.shutdown()
    }

    @Test
    fun skipLoopClampsAtDurationAndEnds() = runTest {
        val player = FakePlayer()
        val coordinator = coordinator(FakeRepo(compatibilityRequired = false), player, this)
        val store = PlaybackStore(coordinator)
        coordinator.open(REQUEST)
        runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)

        val controller = PlayerHoldFastForwardController(store, this)
        controller.start(ready)
        runCurrent()
        // 用户在长按期间外部 seek 到接近片尾（或跳秒累计逼近）。
        coordinator.seek(1_198.8)
        runCurrent()
        advanceTimeBy(PLAYER_HOLD_TICK_MS)
        runCurrent()

        // 最后一跳截到片尾后循环结束，不再产生后续 seek。
        assertEquals(listOf(1.25, 1_198.8, 1_200.0), player.seeks)
        advanceTimeBy(PLAYER_HOLD_TICK_MS * 2)
        runCurrent()
        assertEquals(listOf(1.25, 1_198.8, 1_200.0), player.seeks)
        controller.stop()
        coordinator.shutdown()
    }

    @Test
    fun holdBlocksStallWatchdogRecoveryUntilReleased() = runTest {
        val player = FakePlayer()
        val coordinator = coordinator(FakeRepo(compatibilityRequired = false), player, this)
        val store = PlaybackStore(coordinator)
        coordinator.open(REQUEST)
        runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)

        val controller = PlayerHoldFastForwardController(store, this)
        controller.start(ready)
        runCurrent()
        // 跳秒越过缓冲前沿引发的 buffering 不是网络卡顿：看门狗不得重开。
        player.emit(PlatformPlayerEvent.Buffering(buffering = true))
        runCurrent()
        store.recoverStalledPlayback()
        runCurrent()
        assertEquals(1, player.prepares, "hold must block watchdog reopen")

        // 松手后看门狗恢复语义回归。
        controller.stop()
        runCurrent()
        store.recoverStalledPlayback()
        runCurrent()
        assertEquals(2, player.prepares, "after release watchdog recovery must work again")
        coordinator.shutdown()
    }

    private fun coordinator(
        repository: FakeRepo,
        player: FakePlayer,
        scope: TestScope,
    ) = PlaybackCoordinator(
        repository = repository,
        player = player,
        scope = scope,
        delayProvider = object : DelayProvider {
            override suspend fun delayMillis(milliseconds: Long): Unit = awaitCancellation()
        },
    )

    private class FakePlayer : PlatformPlayer {
        var listener: ((PlatformPlayerEvent) -> Unit)? = null
        val seeks = mutableListOf<Double>()
        val rates = mutableListOf<Float>()
        var prepares = 0

        override fun setEventListener(listener: ((PlatformPlayerEvent) -> Unit)?) { this.listener = listener }
        fun emit(event: PlatformPlayerEvent) { listener?.invoke(event) }
        override suspend fun prepare(source: PlaybackSource, resumePositionSeconds: Double) { prepares += 1 }
        override fun play() = Unit
        override fun pause() = Unit
        override fun seekTo(positionSeconds: Double) { seeks += positionSeconds }
        override fun setVolume(volume: Float) = Unit
        override fun setMuted(muted: Boolean) = Unit
        override fun setPlaybackRate(rate: Float) { rates += rate }
        override fun release() = Unit
    }

    private class FakeRepo(
        private val compatibilityRequired: Boolean,
    ) : PlaybackRepository {
        val starts = mutableListOf<TranscodeStart>()
        var leaseCounter = 0

        override suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String): VideoMeta = VideoMeta(
            duration = 1_200.0,
            file = VideoFile(
                height = 1080,
                compatibilityRequired = compatibilityRequired,
                qualityOptions = listOf(),
            ),
        )

        override suspend fun startTranscode(start: TranscodeStart): TranscodeStatus {
            starts += start
            leaseCounter += 1
            return TranscodeStatus(
                key = "lease-$leaseCounter",
                status = "ready",
                ready = true,
                playlistUrl = "/api/transcode/hls/lease-$leaseCounter/index.m3u8",
                source = TranscodeSource(duration = 1_200.0, startTime = start.startTime),
            )
        }

        override suspend fun transcodeStatus(key: String, clientId: String): TranscodeStatus =
            TranscodeStatus(key = key, status = "ready", ready = true, playlistUrl = "/x.m3u8")

        override suspend fun heartbeat(control: TranscodeControl): TranscodeStatus =
            TranscodeStatus(key = control.key, status = "ready", ready = true)

        override suspend fun stopTranscode(control: TranscodeControl): OkResponse = OkResponse()

        override suspend fun progress(): WatchProgressPayload = WatchProgressPayload(items = emptyMap())

        override suspend fun saveProgress(update: WatchProgressUpdate): WatchProgressSaved =
            WatchProgressSaved(item = app.aniplayer.shared.model.WatchProgress())

        override fun directVideoUrl(bangumiId: Int, episode: Double, file: Int, episodeKind: String): String = "/api/video"
        override fun absoluteUrl(path: String): String = "https://bangumi.example$path"

        override suspend fun subtitles(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = SubtitlesPayload()
        override fun subtitleVttUrl(bangumiId: Int, episode: Double, file: Int, subtitleId: String, offset: Double, sourceStartTime: Double, line: Int, size: Int, episodeKind: String): String = "api/subtitles/vtt?subtitle=$subtitleId"
    }

    private companion object {
        val REQUEST = PlaybackRequest(bangumiId = 1, episode = 1.0, file = 0, title = "快进测试")
    }
}
