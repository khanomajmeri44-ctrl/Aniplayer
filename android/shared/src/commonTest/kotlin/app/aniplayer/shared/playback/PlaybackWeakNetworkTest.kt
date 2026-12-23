package app.aniplayer.shared.playback

import app.aniplayer.shared.model.SubtitlesPayload
import app.aniplayer.shared.model.OkResponse
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackSource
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
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertTrue

/**
 * 弱网降档闭环回归（缺陷九）：降档决策必须消费平台上报的真实
 * 带宽与连续缓冲数据，而不是 throughputKbps=null / buffered=0。
 */
@OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
class PlaybackWeakNetworkTest {
    @Test
    fun lowBandwidthAndThinBufferDowngradesToNextTier() = runTest {
        val repository = FakeRepo()
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        assertIs<PlaybackViewState.Ready>(coordinator.state.value)

        // 平台上报：链路只测得 ~900kbps，且连续缓冲只有 1 秒
        // → 第二次缓冲事件触发逐级降档（p1080 → p720）。
        player.emit(PlatformPlayerEvent.Bandwidth(bytesPerSecond = 900_000.0 / 8))
        player.emit(PlatformPlayerEvent.BufferedAhead(seconds = 1.0))
        player.emit(PlatformPlayerEvent.Buffering(buffering = true))
        runCurrent()
        player.emit(PlatformPlayerEvent.Buffering(buffering = true))
        runCurrent()

        val downgradedStart = repository.starts.lastOrNull { it.profileId == "p720" }
        assertTrue(downgradedStart != null, "expected downgrade start to p720, got profiles=${repository.starts.map { it.profileId }}")
        coordinator.shutdown()
    }

    @Test
    fun healthyBufferDoesNotDowngradeDespiteStalls() = runTest {
        val repository = FakeRepo()
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()

        // 带宽偏低但缓冲充足（40 秒）：连续缓冲门槛不满足，不得降档。
        player.emit(PlatformPlayerEvent.Bandwidth(bytesPerSecond = 900_000.0 / 8))
        player.emit(PlatformPlayerEvent.BufferedAhead(seconds = 40.0))
        repeat(3) {
            player.emit(PlatformPlayerEvent.Buffering(buffering = true))
            runCurrent()
        }

        // 未降档：只有 AUTO 起播那一次 p1080，无任何更低档位。
        assertTrue(repository.starts.none { it.profileId == "p360" }, "should not downgrade to p360")
        assertTrue(repository.starts.none { it.profileId == "p480" }, "should not downgrade to p480")
        assertTrue(repository.starts.none { it.profileId == "p720" }, "should not downgrade to p720")
        assertEquals(1, repository.starts.count { it.profileId == "p1080" }, "initial auto start only")
        coordinator.shutdown()
    }

    @Test
    fun highBandwidthKeepsCurrentTier() = runTest {
        val repository = FakeRepo()
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()

        player.emit(PlatformPlayerEvent.Bandwidth(bytesPerSecond = 8_000_000.0 / 8))
        player.emit(PlatformPlayerEvent.BufferedAhead(seconds = 1.0))
        // 单次缓冲（低于 STALL_COUNT=2）：吞吐充足 + 卡顿未达阈值 → 不降档。
        player.emit(PlatformPlayerEvent.Buffering(buffering = true))
        runCurrent()

        assertTrue(repository.starts.none { it.profileId == "p360" }, "should not downgrade to p360")
        assertTrue(repository.starts.none { it.profileId == "p720" }, "should not downgrade to p720")
        assertEquals(1, repository.starts.count { it.profileId == "p1080" }, "initial auto start only")
        coordinator.shutdown()
    }

    @Test
    fun dataSaverModeStartsAtLowestTierEvenForCompatibleSource() = runTest {
        val repository = FakeRepo(compatibilityRequired = false)
        val coordinator = PlaybackCoordinator(
            repository = repository,
            player = FakePlayer(),
            scope = this,
            delayProvider = object : DelayProvider {
                override suspend fun delayMillis(milliseconds: Long): Unit = awaitCancellation()
            },
            playbackMode = PlaybackMode.DATA_SAVER,
        )
        coordinator.open(REQUEST)
        runCurrent()

        // 省流量：兼容源也必须走最低档转码（直传不受流量约束）。
        assertTrue(repository.starts.any { it.profileId == "p360" }, "expected p360 start, got ${repository.starts.map { it.profileId }}")
        coordinator.shutdown()
    }

    private fun coordinator(
        repository: FakeRepo,
        player: FakePlayer,
        scope: TestScope,
        startupStallGraceMs: Long = 0,
    ) = PlaybackCoordinator(
        repository = repository,
        player = player,
        scope = scope,
        delayProvider = object : DelayProvider {
            override suspend fun delayMillis(milliseconds: Long): Unit = awaitCancellation()
        },
        startupStallGraceMs = startupStallGraceMs,
    )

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

    private class FakeRepo(
        private val compatibilityRequired: Boolean = true,
    ) : PlaybackRepository {
        val starts = mutableListOf<TranscodeStart>()
        val stopped = mutableListOf<TranscodeControl>()
        var leaseCounter = 0

        override suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String): VideoMeta = VideoMeta(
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

        override suspend fun stopTranscode(control: TranscodeControl): OkResponse {
            stopped += control
            return OkResponse()
        }

        override suspend fun progress(): WatchProgressPayload = WatchProgressPayload(items = emptyMap())

        override suspend fun saveProgress(update: WatchProgressUpdate): WatchProgressSaved =
            WatchProgressSaved(item = app.aniplayer.shared.model.WatchProgress())

        override fun directVideoUrl(bangumiId: Int, episode: Double, file: Int, episodeKind: String): String = "/api/video"
        override fun absoluteUrl(path: String): String = "https://bangumi.example$path"

        override suspend fun subtitles(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = SubtitlesPayload()
        override fun subtitleVttUrl(bangumiId: Int, episode: Double, file: Int, subtitleId: String, offset: Double, sourceStartTime: Double, line: Int, size: Int, episodeKind: String): String = "api/subtitles/vtt?subtitle=$subtitleId"
    }

    private companion object {
        val REQUEST = PlaybackRequest(bangumiId = 1, episode = 1.0, file = 0, title = "弱网测试")
    }
}
