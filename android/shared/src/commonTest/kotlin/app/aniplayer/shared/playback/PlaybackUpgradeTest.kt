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
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertTrue

/**
 * 弱网降档后的自动升档恢复（与 Web 端释放降档语义对齐）：网络回稳后
 * 冷却期满 + 缓冲充分 + 零卡顿 + 吞吐支撑 → 逐级回升一档。
 */
@OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
class PlaybackUpgradeTest {
    @Test
    fun healthyBufferAfterCooldownUpgradesBackOneTier() = runTest {
        var now = 1_000_000L
        val repository = FakeRepo()
        val player = FakePlayer()
        val coordinator = PlaybackCoordinator(
            repository = repository,
            player = player,
            scope = this,
            delayProvider = object : DelayProvider {
                override suspend fun delayMillis(milliseconds: Long): Unit = awaitCancellation()
            },
            nowMillis = { now },
            // 假时钟下默认 10s 起播宽限会永久生效，显式关闭（弱网测试同款）。
            startupStallGraceMs = 0,
        )
        coordinator.open(REQUEST)
        runCurrent()
        assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals(listOf("p1080"), repository.starts.map { it.profileId }, "AUTO starts at highest tier")

        // 弱网：低吞吐 + 浅缓冲 + 缓冲事件 → p1080 → p720。
        player.emit(PlatformPlayerEvent.Bandwidth(bytesPerSecond = 900_000.0 / 8))
        player.emit(PlatformPlayerEvent.BufferedAhead(seconds = 1.0))
        player.emit(PlatformPlayerEvent.Buffering(buffering = true))
        runCurrent()
        assertEquals(listOf("p1080", "p720"), repository.starts.map { it.profileId })

        // 冷却期内即使缓冲健康也不升（防来回跳档）。
        player.emit(PlatformPlayerEvent.Bandwidth(bytesPerSecond = 20_000_000.0 / 8))
        player.emit(PlatformPlayerEvent.BufferedAhead(seconds = 40.0))
        runCurrent()
        assertEquals(listOf("p1080", "p720"), repository.starts.map { it.profileId }, "cooldown must block upgrade")

        // 冷却期满 + 缓冲 40s + 零卡顿 + 高吞吐（EWMA 需连续样本收敛）→ p720 → p1080。
        now += 16_000
        player.emit(PlatformPlayerEvent.BufferedAhead(seconds = 40.0))
        runCurrent()
        assertEquals(listOf("p1080", "p720"), repository.starts.map { it.profileId }, "stale throughput cannot authorize upgrade")
        repeat(3) {
            player.emit(PlatformPlayerEvent.Bandwidth(bytesPerSecond = 20_000_000.0 / 8))
            runCurrent()
        }
        assertEquals(
            listOf("p1080", "p720", "p1080"),
            repository.starts.map { it.profileId },
            "healthy buffer after cooldown must upgrade one tier",
        )
        coordinator.shutdown()
    }

    @Test
    fun stallAfterDowngradeBlocksUpgrade() = runTest {
        var now = 1_000_000L
        val repository = FakeRepo()
        val player = FakePlayer()
        val coordinator = PlaybackCoordinator(
            repository = repository,
            player = player,
            scope = this,
            delayProvider = object : DelayProvider {
                override suspend fun delayMillis(milliseconds: Long): Unit = awaitCancellation()
            },
            nowMillis = { now },
            startupStallGraceMs = 0,
        )
        coordinator.open(REQUEST)
        runCurrent()
        // 降档到 p720。
        player.emit(PlatformPlayerEvent.Bandwidth(bytesPerSecond = 900_000.0 / 8))
        player.emit(PlatformPlayerEvent.BufferedAhead(seconds = 1.0))
        player.emit(PlatformPlayerEvent.Buffering(buffering = true))
        runCurrent()
        assertEquals(listOf("p1080", "p720"), repository.starts.map { it.profileId })

        // 降档后、冷却期内又出现一次卡顿（记入 30s 滚动窗口），随后恢复。
        player.emit(PlatformPlayerEvent.Buffering(buffering = true))
        runCurrent()
        player.emit(PlatformPlayerEvent.Buffering(buffering = false))
        runCurrent()
        assertEquals(listOf("p1080", "p720"), repository.starts.map { it.profileId })

        // 冷却期满、缓冲健康，但 30s 窗口内有过卡顿：升档必须被挡住。
        now += 16_000
        player.emit(PlatformPlayerEvent.Bandwidth(bytesPerSecond = 8_000_000.0 / 8))
        player.emit(PlatformPlayerEvent.BufferedAhead(seconds = 40.0))
        runCurrent()
        assertEquals(listOf("p1080", "p720"), repository.starts.map { it.profileId }, "recent stall must block upgrade")
        coordinator.shutdown()
    }

    @Test
    fun dataSaverNeverUpgrades() = runTest {
        val repository = FakeRepo()
        val player = FakePlayer()
        val coordinator = PlaybackCoordinator(
            repository = repository,
            player = player,
            scope = this,
            delayProvider = object : DelayProvider {
                override suspend fun delayMillis(milliseconds: Long): Unit = awaitCancellation()
            },
            playbackMode = PlaybackMode.DATA_SAVER,
        )
        coordinator.open(REQUEST)
        runCurrent()
        assertTrue(repository.starts.any { it.profileId == "p360" }, "data saver starts at lowest tier")

        // 省流量是用户意图：缓冲再健康也不自动升档。
        player.emit(PlatformPlayerEvent.Bandwidth(bytesPerSecond = 8_000_000.0 / 8))
        player.emit(PlatformPlayerEvent.BufferedAhead(seconds = 40.0))
        runCurrent()
        assertTrue(repository.starts.none { it.profileId != "p360" }, "data saver must not upgrade")
        coordinator.shutdown()
    }

    @Test
    fun holdFastForwardBlocksDowngradeUntilReleased() = runTest {
        var now = 1_000_000L
        val repository = FakeRepo()
        val player = FakePlayer()
        val coordinator = PlaybackCoordinator(
            repository = repository,
            player = player,
            scope = this,
            delayProvider = object : DelayProvider {
                override suspend fun delayMillis(milliseconds: Long): Unit = awaitCancellation()
            },
            nowMillis = { now },
            startupStallGraceMs = 0,
        )
        coordinator.open(REQUEST)
        runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        val controller = PlayerHoldFastForwardController(PlaybackStore(coordinator), this)
        controller.start(ready)
        runCurrent()

        // 长按倍速期间的缓冲不得触发降档重建（按住中途定格+转圈是用户报告的卡顿源）。
        player.emit(PlatformPlayerEvent.Bandwidth(bytesPerSecond = 900_000.0 / 8))
        player.emit(PlatformPlayerEvent.BufferedAhead(seconds = 1.0))
        player.emit(PlatformPlayerEvent.Buffering(buffering = true))
        runCurrent()
        assertEquals(listOf("p1080"), repository.starts.map { it.profileId }, "hold must block downgrade rebuild")

        // 松手后恢复正常卡顿降档语义。
        controller.stop()
        runCurrent()
        player.emit(PlatformPlayerEvent.Buffering(buffering = true))
        runCurrent()
        assertEquals(listOf("p1080", "p720"), repository.starts.map { it.profileId })
        coordinator.shutdown()
    }

    private class FakePlayer : PlatformPlayer {
        var listener: ((PlatformPlayerEvent) -> Unit)? = null
        override fun setEventListener(listener: ((PlatformPlayerEvent) -> Unit)?) { this.listener = listener }
        fun emit(event: PlatformPlayerEvent) { listener?.invoke(event) }
        override suspend fun prepare(source: PlaybackSource, resumePositionSeconds: Double) = Unit
        override fun play() = Unit
        override fun pause() = Unit
        override fun seekTo(positionSeconds: Double) = Unit
        override fun setVolume(volume: Float) = Unit
        override fun setMuted(muted: Boolean) = Unit
        override fun release() = Unit
    }

    private class FakeRepo : PlaybackRepository {
        val starts = mutableListOf<TranscodeStart>()
        var leaseCounter = 0

        override suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String): VideoMeta = VideoMeta(
            duration = 1_200.0,
            file = VideoFile(
                height = 1080,
                compatibilityRequired = true,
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
        val REQUEST = PlaybackRequest(bangumiId = 1, episode = 1.0, file = 0, title = "升档测试")
    }
}
