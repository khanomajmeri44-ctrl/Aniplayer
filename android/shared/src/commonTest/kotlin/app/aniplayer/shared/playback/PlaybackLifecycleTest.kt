package app.aniplayer.shared.playback

import app.aniplayer.shared.model.OkResponse
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.model.TranscodeControl
import app.aniplayer.shared.model.TranscodeSource
import app.aniplayer.shared.model.TranscodeStart
import app.aniplayer.shared.model.TranscodeStatus
import app.aniplayer.shared.model.VideoFile
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.model.SubtitleItem
import app.aniplayer.shared.model.SubtitlesPayload
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.model.WatchProgressPayload
import app.aniplayer.shared.model.WatchProgressSaved
import app.aniplayer.shared.model.WatchProgressUpdate
import app.aniplayer.shared.repository.PlaybackRepository
import kotlinx.coroutines.async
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

@OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
class PlaybackLifecycleTest {
    @Test
    fun staleDirectFailureCleanupCannotStopOrPauseTheNewHlsEpisode() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this, canDirectPlayFile = { true })
        coordinator.open(REQUEST)
        runCurrent()
        assertTrue(!assertIs<PlaybackViewState.Ready>(coordinator.state.value).source.isHls)
        val gate = kotlinx.coroutines.CompletableDeferred<Unit>()
        repository.saveProgressGate = gate
        player.listener?.invoke(PlatformPlayerEvent.Failed("decoder failed"))
        runCurrent()
        repository.saveProgressGate = null
        val next = REQUEST.copy(episode = 4.0, qualityHeight = 480)
        coordinator.open(next)
        runCurrent()
        assertEquals(next, assertIs<PlaybackViewState.Ready>(coordinator.state.value).request)
        assertTrue(assertIs<PlaybackViewState.Ready>(coordinator.state.value).source.isHls)
        player.pauseCalled = false
        gate.complete(Unit)
        runCurrent()
        assertTrue(repository.stopped.none { it.key == "lease-1" }, "Old cleanup must not stop the new lease")
        assertTrue(!player.pauseCalled, "Old cleanup must not pause the new episode")
        assertEquals(next, assertIs<PlaybackViewState.Ready>(coordinator.state.value).request)
        coordinator.shutdown()
    }

    @Test
    fun growingHlsStallDoesNotRestartTheEncoderOrLosePosition() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        repository.heartbeatStatus = TranscodeStatus(status = "running", ready = true, transcodedUntil = 12.0)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this, startupStallGraceMs = 100_000)
        coordinator.open(REQUEST)
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Position(1.858, 1_200.0))
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()
        repeat(3) { coordinator.recoverStalledPlayback(); runCurrent() }
        assertEquals(1, player.prepareCalls, "A healthy slow producer must keep its source")
        assertEquals(1, repository.startCount)
        assertEquals(1.858, assertIs<PlaybackViewState.Ready>(coordinator.state.value).positionSeconds)
        coordinator.shutdown()
    }

    @Test
    fun directStallRecoveryIsBoundedUntilAnExplicitOpen() = runTest {
        val repository = FakeRepository(compatibilityRequired = false)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        repeat(3) {
            player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
            runCurrent()
            coordinator.recoverStalledPlayback()
            runCurrent()
        }
        assertEquals(2, player.prepareCalls, "A stuck source must not create an endless reprepare loop")
        coordinator.open(REQUEST)
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()
        coordinator.recoverStalledPlayback()
        runCurrent()
        assertEquals(4, player.prepareCalls, "An explicit user open owns a new retry budget")
        coordinator.shutdown()
    }

    @Test
    fun confirmedDeadHlsLeaseRecoversOnceAtTheLatestPosition() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        repository.heartbeatStatus = TranscodeStatus(status = "idle", ready = false)
        repository.heartbeatDelayMillis = 500
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this, startupStallGraceMs = 100_000)
        coordinator.open(REQUEST)
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Position(8.25, 1_200.0))
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()
        coordinator.recoverStalledPlayback()
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Position(9.75, 1_200.0))
        runCurrent()
        advanceTimeBy(501)
        runCurrent()
        assertEquals(2, player.prepareCalls)
        assertEquals(9.75, repository.startTimes.last())
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()
        coordinator.recoverStalledPlayback()
        runCurrent()
        assertEquals(2, player.prepareCalls)
        coordinator.shutdown()
    }

    @Test
    fun unknownLeaseAfterTimeoutDoesNotDiscardTheCurrentSource() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        repository.heartbeatDelayMillis = 5_000
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this, startupStallGraceMs = 100_000)
        coordinator.open(REQUEST)
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()
        coordinator.recoverStalledPlayback()
        runCurrent()
        advanceTimeBy(1_501)
        runCurrent()
        assertEquals(1, player.prepareCalls)
        assertTrue(assertIs<PlaybackViewState.Ready>(coordinator.state.value).buffering)
        coordinator.shutdown()
    }

    @Test
    fun pauseDuringLeaseCheckCannotRestartPlayback() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        repository.heartbeatStatus = TranscodeStatus(status = "idle", ready = false)
        repository.heartbeatDelayMillis = 500
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this, startupStallGraceMs = 100_000)
        coordinator.open(REQUEST)
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()
        coordinator.recoverStalledPlayback()
        runCurrent()
        coordinator.pause()
        advanceTimeBy(501)
        runCurrent()
        assertEquals(1, player.prepareCalls)
        assertTrue(!assertIs<PlaybackViewState.Ready>(coordinator.state.value).playing)
        coordinator.shutdown()
    }

    @Test
    fun episodeSwitchCancelsThePreviousStallCheck() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        repository.heartbeatStatus = TranscodeStatus(status = "idle", ready = false)
        repository.heartbeatDelayMillis = 500
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this, startupStallGraceMs = 100_000)
        coordinator.open(REQUEST)
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()
        coordinator.recoverStalledPlayback()
        runCurrent()
        val next = REQUEST.copy(episode = REQUEST.episode + 1)
        coordinator.open(next)
        runCurrent()
        advanceTimeBy(501)
        runCurrent()
        assertEquals(2, player.prepareCalls)
        assertEquals(next.episode, assertIs<PlaybackViewState.Ready>(coordinator.state.value).request.episode)
        coordinator.shutdown()
    }

    @Test
    fun resumesIncompleteEpisodeFromSavedPosition() {
        val progress = WatchProgress(position = 315.5, duration = 1_400.0)
        assertEquals(315.5, PlaybackCoordinator.resumePosition(progress, 1_400.0))
    }

    @Test
    fun completedOrNearEndEpisodeStartsFromBeginning() {
        assertEquals(0.0, PlaybackCoordinator.resumePosition(WatchProgress(position = 100.0, duration = 1_000.0, completed = true), 1_000.0))
        assertEquals(0.0, PlaybackCoordinator.resumePosition(WatchProgress(position = 950.0, duration = 1_000.0), 1_000.0))
    }

    @Test
    fun directPlaybackPreparesTheTrustedUrlAndPersistsOnClose() = runTest {
        val repository = FakeRepository(compatibilityRequired = false)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)

        coordinator.open(REQUEST)
        runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals("https://bangumi.example/api/video", ready.source.url.substringBefore('?'))
        assertTrue(player.playCalled)
        player.listener?.invoke(PlatformPlayerEvent.Position(120.0, 1_200.0))
        runCurrent()

        coordinator.shutdown()
        assertEquals(120.0, repository.saved.single().position)
        assertTrue(player.released)
    }

    @Test
    fun pausedPlaybackStopsRepeatingUnchangedProgressWrites() = runTest {
        val repository = FakeRepository(compatibilityRequired = false)
        val player = FakePlayer()
        // 用虚拟时间的真实 delay：让 15s 周期写入在测试里真正 tick。
        val coordinator = PlaybackCoordinator(
            repository = repository,
            player = player,
            scope = this,
            delayProvider = object : DelayProvider {
                override suspend fun delayMillis(milliseconds: Long) {
                    kotlinx.coroutines.delay(milliseconds)
                }
            },
        )
        coordinator.open(REQUEST)
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Position(30.0, 1_400.0))
        runCurrent()

        advanceTimeBy(15_001)
        runCurrent()
        val afterPlayingTick = repository.saved.size
        assertTrue(afterPlayingTick >= 1, "播放中 15s 周期应写入进度")

        coordinator.pause()
        runCurrent()
        val afterPause = repository.saved.size
        assertTrue(afterPause > afterPlayingTick, "暂停瞬间应保存一次进度")

        advanceTimeBy(60_001)
        runCurrent()
        assertEquals(afterPause, repository.saved.size, "暂停且位置未变时不应每 15s 重复写进度")
        coordinator.shutdown()
    }

    @Test
    fun compatibilityLeaseIsStoppedOnShutdown() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        val coordinator = coordinator(repository, FakePlayer(), this)

        coordinator.open(REQUEST)
        runCurrent()
        assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        coordinator.shutdown()

        assertEquals(listOf("lease-1"), repository.stopped.map { it.key })
    }

    @Test
    fun unauthorizedCleanupStopsActiveLeaseWithoutSavingProgress() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        val coordinator = coordinator(repository, FakePlayer(), this)
        coordinator.open(REQUEST)
        runCurrent()

        coordinator.handleUnauthorized()

        assertEquals(listOf("lease-1"), repository.stopped.map { it.key })
        assertTrue(repository.saved.isEmpty())
        assertIs<PlaybackViewState.Idle>(coordinator.state.value)
    }

    @Test
    fun closePausesPlayerBeforeNetworkCleanupCompletes() = runTest {
        val repository = FakeRepository(compatibilityRequired = false)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        // 进度上报挂起不返回：模拟弱网/服务器忙时的网络往返。
        val gate = async { awaitCancellation() }
        repository.saveProgressGate = gate

        coordinator.close()
        runCurrent()

        // 暂停必须先于网络清理落地：进度上报还挂着，声画必须已经停住。
        assertTrue(player.pauseCalled, "pause must land before in-flight network cleanup")
        assertTrue(repository.saved.isEmpty())
        assertTrue(!player.released, "release waits for network cleanup; pause is the immediate stop")

        repository.saveProgressGate = null
        gate.cancel()
        runCurrent()
        assertTrue(player.released)
        assertIs<PlaybackViewState.Idle>(coordinator.state.value)
    }

    @Test
    fun lateEndedEventAfterCloseDoesNotTriggerAutoNext() = runTest {
        val repository = FakeRepository(compatibilityRequired = false)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        var autoNextCalls = 0
        coordinator.onEpisodeEnded = { autoNextCalls += 1 }

        coordinator.close()
        runCurrent()
        assertIs<PlaybackViewState.Idle>(coordinator.state.value)

        // 关闭后排队的迟到 Ended 事件：不得触发连播，也不得把播放器拉起来。
        player.listener?.invoke(PlatformPlayerEvent.Ended)
        runCurrent()

        assertEquals(0, autoNextCalls)
        assertEquals(1, player.prepareCalls)
        assertTrue(repository.saved.none { it.episode != REQUEST.episode })
    }

    @Test
    fun backgroundWhilePlayingPausesAndForegroundResumes() = runTest {
        val repository = FakeRepository(compatibilityRequired = false)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()

        // 播放中锁屏/切后台: 暂停 + 存进度; 回前台自动毫秒级续播。
        coordinator.onBackground()
        runCurrent()
        assertTrue(player.pauseCalled)
        assertEquals(1, repository.saved.size)

        coordinator.onForeground()
        runCurrent()
        assertEquals(2, player.playCallCount, "foreground after background-pause must resume")

        // 锁屏广播 + onStop 连续两次 onBackground: 幂等, 不破坏续播意图。
        coordinator.onBackground()
        coordinator.onBackground()
        coordinator.onForeground()
        runCurrent()
        assertEquals(3, player.playCallCount)
        coordinator.shutdown()
    }

    @Test
    fun manualPauseStaysPausedAcrossBackgroundRoundTrip() = runTest {
        val repository = FakeRepository(compatibilityRequired = false)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        coordinator.pause()
        runCurrent()

        // 用户手动暂停后的锁屏/切后台/回前台: 保持暂停, 不自动续播。
        coordinator.onBackground()
        coordinator.onForeground()
        runCurrent()

        assertEquals(1, player.playCallCount, "manual pause must not auto-resume on foreground")
        coordinator.shutdown()
    }

    @Test
    fun playerUnauthorizedEventExpiresSessionAndStopsLease() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        val player = FakePlayer()
        var sessionExpired = 0
        val coordinator = coordinator(repository, player, this) { sessionExpired += 1 }
        coordinator.open(REQUEST)
        runCurrent()

        player.listener?.invoke(PlatformPlayerEvent.Unauthorized)
        runCurrent()

        assertEquals(1, sessionExpired)
        assertEquals(listOf("lease-1"), repository.stopped.map { it.key })
        assertIs<PlaybackViewState.Idle>(coordinator.state.value)
    }

    @Test
    fun seekBeyondEncodedFrontierRestartsTranscodeAtTarget() = runTest {
        val repository = FakeRepository(compatibilityRequired = true, transcodedUntil = 400.0)
        val coordinator = coordinator(repository, FakePlayer(), this)
        coordinator.open(REQUEST)
        runCurrent()

        // 800s 越过编码前沿 400s：必须以新 start_time 重启转码
        coordinator.seek(800.0)
        // 重建期间保持 Ready+buffering：UI 不闪回全屏加载骨架；
        // rebuilding=true 让 UI 缓冲看门狗跳过（重开只会拿旧进度、回滚用户 seek）
        val during = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(during.buffering)
        assertTrue(during.rebuilding)
        runCurrent()

        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals(800.0, ready.source.sourceStartSeconds)
        assertTrue(!ready.rebuilding)
        assertTrue(repository.startTimes.contains(800.0))
        assertEquals(listOf("lease-1"), repository.stopped.map { it.key })
        coordinator.shutdown()
    }

    @Test
    fun roomPauseDuringSeekStaysPausedWhenTheReplacementAttaches() = runTest {
        val player = FakePlayer()
        val coordinator = coordinator(FakeRepository(compatibilityRequired = true), player, this)
        coordinator.open(REQUEST)
        runCurrent()
        val original = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(coordinator.applyRoomPlayback(original, true, 800.0, 1f))
        val rebuilding = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(rebuilding.rebuilding)
        assertTrue(coordinator.applyRoomPlayback(rebuilding, false, null, 1f))
        runCurrent()
        assertFalse(assertIs<PlaybackViewState.Ready>(coordinator.state.value).playing)
        assertEquals(1, player.playCallCount)
        assertFalse(coordinator.applyRoomPlayback(original, true, null, 1f))
        coordinator.shutdown()
    }

    @Test
    fun newerRoomSeekSupersedesAnInFlightRebuildEvenInsideTheOldWindow() = runTest {
        val repository = FakeRepository(compatibilityRequired = true, transcodedUntil = 400.0)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        val original = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(coordinator.applyRoomPlayback(original, true, 800.0, 1f))
        val rebuilding = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(coordinator.applyRoomPlayback(rebuilding, true, 20.0, 1f))
        runCurrent()
        assertEquals(listOf(0.0, 20.0), repository.startTimes)
        assertEquals(20.0, assertIs<PlaybackViewState.Ready>(coordinator.state.value).positionSeconds)
        assertTrue(player.seeks.isEmpty())
        coordinator.shutdown()
    }

    @Test
    fun canceledRoomOpenCanBeReissuedAfterAConcurrentQualityChange() = runTest {
        val player = FakePlayer()
        val coordinator = coordinator(FakeRepository(compatibilityRequired = false), player, this)
        coordinator.open(REQUEST)
        runCurrent()
        val original = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        val next = REQUEST.copy(episode = REQUEST.episode + 1)
        assertTrue(coordinator.openRoomPlayback(original, next))
        coordinator.reopen { it.copy(qualityHeight = 480) }
        runCurrent()
        val replaced = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals(REQUEST.episode, replaced.request.episode)
        assertTrue(coordinator.openRoomPlayback(replaced, next))
        runCurrent()
        assertEquals(next, assertIs<PlaybackViewState.Ready>(coordinator.state.value).request)
        coordinator.shutdown()
    }

    @Test
    fun guestDoesNotReplayFromTheBeginningWhenItEndsAheadOfHost() = runTest {
        val player = FakePlayer()
        val coordinator = coordinator(FakeRepository(compatibilityRequired = false), player, this)
        coordinator.open(REQUEST)
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Ended)
        runCurrent()
        val ended = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(coordinator.applyRoomPlayback(ended, true, null, 1f))
        assertEquals(1, player.playCallCount)
        assertTrue(coordinator.applyRoomPlayback(ended, true, 20.0, 1f))
        assertEquals(listOf(20.0), player.seeks)
        assertEquals(2, player.playCallCount)
        coordinator.shutdown()
    }

    @Test
    fun backgroundRoomMoveWaitsForForegroundAndPreparesPaused() = runTest {
        val player = FakePlayer()
        val coordinator = coordinator(FakeRepository(compatibilityRequired = false), player, this)
        coordinator.open(REQUEST)
        runCurrent()
        coordinator.onBackground()
        val paused = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        val next = REQUEST.copy(episode = REQUEST.episode + 1)
        assertFalse(coordinator.openRoomPlayback(paused, next))
        assertFalse(coordinator.applyRoomPlayback(paused, false, null, 1f))
        coordinator.onForeground()
        assertEquals(1, player.playCallCount)
        assertTrue(coordinator.openRoomPlayback(paused, next))
        runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals(next, ready.request)
        assertFalse(ready.playing)
        coordinator.shutdown()
    }

    @Test
    fun seekWithinEncodedWindowSeeksNativelyWithoutRestartingTranscode() = runTest {
        val repository = FakeRepository(compatibilityRequired = true, transcodedUntil = 900.0)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        val preparesBefore = player.prepareCalls

        // 600s 在编码前沿 900s 内：原生 seek，不停 ffmpeg、不重启转码
        coordinator.seek(600.0)
        runCurrent()

        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals(600.0, ready.positionSeconds)
        assertTrue(!ready.rebuilding)
        assertEquals(listOf(600.0), player.seeks)
        assertEquals(preparesBefore, player.prepareCalls)
        assertTrue(repository.startTimes.size == 1)
        coordinator.shutdown()
    }

    @Test
    fun qualityLockedStallsNeverRestartTranscode() = runTest {
        val repository = FakeRepository(compatibilityRequired = true, transcodedUntil = 400.0)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST.copy(qualityHeight = 1080))
        runCurrent()
        assertIs<PlaybackViewState.Ready>(coordinator.state.value)

        // 弱网卡顿（低缓冲 + 30s 窗口内两次）：锁定清晰度时 profileId 恒为 null，
        // “降档重建”只会以同画质重启转码并循环往复——必须完全短路。
        player.listener?.invoke(PlatformPlayerEvent.BufferedAhead(2.0))
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()

        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(ready.request.qualityHeight == 1080)
        assertTrue(!ready.rebuilding)
        assertEquals(1, repository.startCount)
        assertTrue(repository.stopped.isEmpty())
        coordinator.shutdown()
    }

    @Test
    fun autoModeStallsStillDowngradeProfile() = runTest {
        val repository = FakeRepository(compatibilityRequired = true, transcodedUntil = 400.0)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        assertIs<PlaybackViewState.Ready>(coordinator.state.value)

        // 对照组：自动档（未锁清晰度）下同样的卡顿模式必须照常降一档重建。
        player.listener?.invoke(PlatformPlayerEvent.BufferedAhead(2.0))
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()

        assertEquals(2, repository.startCount)
        assertEquals(listOf("lease-1"), repository.stopped.map { it.key })
        coordinator.shutdown()
    }

    @Test
    fun failedCompatibilityStartReleasesItsLease() = runTest {
        val repository = FakeRepository(compatibilityRequired = true, transcodeFails = true)
        val coordinator = coordinator(repository, FakePlayer(), this)

        coordinator.open(REQUEST)
        runCurrent()

        val failure = assertIs<PlaybackViewState.Error>(coordinator.state.value)
        assertEquals("兼容播放准备失败，请稍后重试", failure.message)
        assertEquals(listOf("lease-1"), repository.stopped.map { it.key })
    }

    /** open 并行解析默认字幕：内嵌 ASS 简体轨的 VTT 附在首次 prepare 上，零额外重开。 */
    @Test
    fun openAttachesDefaultSubtitleVttOnFirstPrepare() = runTest {
        val repository = FakeRepository(
            compatibilityRequired = false,
            subtitlePayload = SubtitlesPayload(
                subtitles = listOf(
                    SubtitleItem(id = "tc", name = "内封字幕 · 繁體中文", language = "中文 - 繁体", renderMode = "burn", format = "ass"),
                    SubtitleItem(id = "sc", name = "内封字幕 · 简体中文", language = "中文 - 简体", renderMode = "burn", format = "ass"),
                ),
            ),
        )
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)

        coordinator.open(REQUEST)
        runCurrent()

        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(ready.request.subtitleUrl.orEmpty().endsWith("subtitle=sc&offset=0.0&line=90&size=100"))
        assertTrue(ready.source.subtitleUrl.orEmpty().startsWith("https://bangumi.example/api/subtitles/vtt"))
        assertEquals(1, player.prepareCalls)
        assertEquals(0, repository.startCount)
        coordinator.shutdown()
    }

    /** 慢字幕目录不得拖慢起播：超时按无字幕起播（UI 侧稍后和解补挂）。 */
    @Test
    fun slowSubtitleResolutionDoesNotBlockStart() = runTest {
        val repository = FakeRepository(
            compatibilityRequired = false,
            subtitleDelayMillis = 5_000,
        )
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)

        coordinator.open(REQUEST)
        runCurrent()
        // 虚拟时间推进过超时预算：起播不得等待慢字幕目录。
        advanceTimeBy(2_000)
        runCurrent()

        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals(null, ready.request.subtitleUrl)
        assertEquals(1, player.prepareCalls)
        // 排空慢字幕请求，避免遗留协程拖垮测试作用域。
        advanceTimeBy(5_000)
        runCurrent()
        coordinator.shutdown()
    }

    /** 设备直通：能力判定通过时无视服务端 compatibility_required 直放原片。 */
    @Test
    fun directOverridePlaysOriginalWhenDeviceCanDecode() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this, canDirectPlayFile = { true })

        coordinator.open(REQUEST)
        runCurrent()

        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals(false, ready.source.isHls)
        assertTrue(ready.source.url.startsWith("https://bangumi.example/api/video"))
        assertEquals(0, repository.startCount)
        coordinator.shutdown()
    }

    @Test
    fun retryKeepsTheCurrentAbsolutePositionAndPauseIntent() = runTest {
        val repository = FakeRepository(compatibilityRequired = false)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        val request = REQUEST.copy(originalQuality = true, subtitleId = "selected", subtitleUrl = "https://bangumi.example/subtitle.vtt")
        coordinator.open(request, autoplay = false)
        runCurrent()
        coordinator.seek(678.0)
        runCurrent()
        assertEquals(678.0, assertIs<PlaybackViewState.Ready>(coordinator.state.value).positionSeconds)
        player.listener?.invoke(PlatformPlayerEvent.Failed("media unavailable"))
        runCurrent()
        assertIs<PlaybackViewState.Error>(coordinator.state.value)
        coordinator.retry()
        runCurrent()
        val recovered = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals(678.0, recovered.positionSeconds)
        assertEquals(request, recovered.request)
        assertFalse(recovered.playing)
        coordinator.shutdown()
    }

    @Test
    fun originalLocalPlaybackSeeksWithoutServerAndRecoversAtLastPosition() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        val player = FakePlayer(localAvailable = true)
        val coordinator = coordinator(repository, player, this)

        coordinator.open(REQUEST.copy(originalQuality = true))
        runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals("aniplayer-transcode://test/index.m3u8", ready.source.url)
        assertEquals(0, repository.startCount)
        coordinator.seek(678.0)
        runCurrent()
        assertEquals(listOf(678.0), player.seeks)
        assertEquals(0, repository.startCount)

        player.listener?.invoke(PlatformPlayerEvent.Failed("local export failed"))
        runCurrent()
        assertTrue(assertIs<PlaybackViewState.Ready>(coordinator.state.value).source.url.contains("/api/transcode/hls/"))
        assertEquals(listOf(678.0), repository.startTimes)
        assertEquals(1, player.localAttempts)
        assertEquals(1, player.localClosed)
        coordinator.shutdown()
    }

    @Test
    fun originalDirectCompatibilityErrorTriesLocalAtCurrentPosition() = runTest {
        val repository = FakeRepository(compatibilityRequired = false)
        val player = FakePlayer(localAvailable = true)
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST.copy(originalQuality = true))
        runCurrent()
        assertTrue(!assertIs<PlaybackViewState.Ready>(coordinator.state.value).source.isHls)
        assertEquals(0, player.localAttempts)
        coordinator.seek(17.0)
        player.listener?.invoke(PlatformPlayerEvent.Failed("unsupported container", compatibilityFailure = true))
        runCurrent()

        assertTrue(assertIs<PlaybackViewState.Ready>(coordinator.state.value).source.url.startsWith("aniplayer-transcode:"))
        assertEquals(17.0, assertIs<PlaybackViewState.Ready>(coordinator.state.value).positionSeconds)
        assertEquals(1, player.localAttempts)
        assertEquals(0, repository.startCount)
        coordinator.shutdown()
    }

    @Test
    fun localConversionOnlyRunsForIncompatibleOriginalPlaybackWhenEnabled() = runTest {
        suspend fun checkRoute(compatible: Boolean, original: Boolean, enabled: Boolean, localAvailable: Boolean,
                               expectedLocal: Int, expectedServer: Int) {
            val repository = FakeRepository(compatibilityRequired = !compatible)
            val player = FakePlayer(localAvailable = localAvailable)
            val coordinator = coordinator(repository, player, this, clientTranscodeAllowed = { enabled })
            coordinator.open(REQUEST.copy(originalQuality = original))
            runCurrent()
            assertIs<PlaybackViewState.Ready>(coordinator.state.value)
            assertEquals(expectedLocal, player.localAttempts)
            assertEquals(expectedServer, repository.startCount)
            coordinator.shutdown()
        }

        checkRoute(compatible = true, original = true, enabled = true, localAvailable = true, 0, 0)
        checkRoute(compatible = false, original = false, enabled = true, localAvailable = true, 0, 1)
        checkRoute(compatible = false, original = true, enabled = false, localAvailable = true, 0, 1)
        checkRoute(compatible = false, original = true, enabled = true, localAvailable = false, 1, 1)
    }

    /** 直通解码失败：以同位置强制转码重开一次；再次失败进入 Error，不无限循环。 */
    @Test
    fun directOverrideFailureFallsBackToTranscodeOnce() = runTest {
        val repository = FakeRepository(compatibilityRequired = true)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this, canDirectPlayFile = { true })

        coordinator.open(REQUEST)
        runCurrent()
        assertIs<PlaybackViewState.Ready>(coordinator.state.value)

        player.listener?.invoke(PlatformPlayerEvent.Failed("decode error"))
        runCurrent()
        val recovered = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertEquals(true, recovered.source.isHls)
        assertEquals(1, repository.startCount)

        player.listener?.invoke(PlatformPlayerEvent.Failed("decode error again"))
        runCurrent()
        assertIs<PlaybackViewState.Error>(coordinator.state.value)
        assertEquals(1, repository.startCount)
    }

    /** 起播宽限：Ready 后窗口内的初始缓冲不进卡顿窗口（不触发降档重建）。 */
    @Test
    fun startupGraceSuppressesStallDowngradeWithinWindow() = runTest {
        val repository = FakeRepository(compatibilityRequired = true, transcodedUntil = 400.0)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this, startupStallGraceMs = 60_000)
        coordinator.open(REQUEST)
        runCurrent()

        player.listener?.invoke(PlatformPlayerEvent.BufferedAhead(2.0))
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
        runCurrent()

        assertEquals(1, repository.startCount)
        coordinator.shutdown()
    }

    /** 回前台保活路径：立即续播；租约健在 → 校验后不重开。 */
    @Test
    fun foregroundWithAliveLeaseResumesPlaybackWithoutRestart() = runTest {
        val repository = FakeRepository(compatibilityRequired = true, transcodedUntil = 400.0)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        assertIs<PlaybackViewState.Ready>(coordinator.state.value)

        coordinator.onBackground()
        runCurrent()
        coordinator.onForeground()
        runCurrent()

        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(ready.playing)
        assertTrue(player.playCalled)
        assertEquals(1, repository.heartbeatCalls)
        assertEquals(1, repository.startCount)
        coordinator.shutdown()
    }

    /** 后台冻结租约被回收：回前台立即续播，租约校验发现已死后按当前位置静默重开（自动续播、不进错误页）。 */
    @Test
    fun foregroundAfterLeaseReapedSilentlyRestartsAtPosition() = runTest {
        val repository = FakeRepository(compatibilityRequired = true, transcodedUntil = 400.0)
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        player.listener?.invoke(PlatformPlayerEvent.Position(300.0, 1_200.0))
        runCurrent()

        coordinator.onBackground()
        runCurrent()
        repository.heartbeatStatus = TranscodeStatus(status = "idle", ready = false)
        coordinator.onForeground()
        runCurrent()

        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(ready.playing)
        assertEquals(300.0, ready.positionSeconds)
        assertEquals(300.0, ready.source.sourceStartSeconds)
        assertEquals(listOf(0.0, 300.0), repository.startTimes)
        assertEquals(listOf("lease-1"), repository.stopped.map { it.key })
        coordinator.shutdown()
    }

    /** 租约校验超时（网络抖动 ≠ 租约死亡）：续播不受影响，也不重开。 */
    @Test
    fun foregroundLeaseCheckTimeoutStillResumesPlayback() = runTest {
        val repository = FakeRepository(compatibilityRequired = true, transcodedUntil = 400.0)
        repository.heartbeatDelayMillis = 5_000
        val player = FakePlayer()
        val coordinator = coordinator(repository, player, this)
        coordinator.open(REQUEST)
        runCurrent()
        assertIs<PlaybackViewState.Ready>(coordinator.state.value)

        coordinator.onBackground()
        runCurrent()
        coordinator.onForeground()
        runCurrent()

        val ready = assertIs<PlaybackViewState.Ready>(coordinator.state.value)
        assertTrue(ready.playing)
        assertTrue(player.playCalled)
        assertEquals(1, repository.startCount)
        // 排空挂起的心跳请求，避免遗留协程拖垮测试作用域。
        advanceTimeBy(6_000)
        runCurrent()
        coordinator.shutdown()
    }

    private fun coordinator(
        repository: FakeRepository,
        player: FakePlayer,
        scope: TestScope,
        canDirectPlayFile: ((VideoFile) -> Boolean)? = null,
        startupStallGraceMs: Long = 0,
        clientTranscodeAllowed: suspend () -> Boolean = { true },
        onSessionExpired: suspend () -> Unit = {},
    ) = PlaybackCoordinator(
        repository = repository,
        player = player,
        scope = scope,
        delayProvider = object : DelayProvider {
            override suspend fun delayMillis(milliseconds: Long): Unit = awaitCancellation()
        },
        onSessionExpired = onSessionExpired,
        canDirectPlayFile = canDirectPlayFile,
        startupStallGraceMs = startupStallGraceMs,
        clientTranscodeAllowed = clientTranscodeAllowed,
    )

    private class FakePlayer(private val localAvailable: Boolean = false) : PlatformPlayer, ClientTranscodePlatform {
        var localAttempts = 0
        var localClosed = 0
        override suspend fun openClientTranscode(
            sourceUrl: String, file: VideoFile, durationSeconds: Double, resumeSeconds: Double,
        ): ClientTranscodeAsset? {
            localAttempts += 1
            return if (localAvailable) ClientTranscodeAsset("aniplayer-transcode://test/index.m3u8") { localClosed++ } else null
        }

        var listener: ((PlatformPlayerEvent) -> Unit)? = null
        var playCallCount = 0
        var playCalled: Boolean
            get() = playCallCount > 0
            set(_) {}
        var pauseCalled = false
        var released = false
        var prepareCalls = 0
        val seeks = mutableListOf<Double>()
        override fun setEventListener(listener: ((PlatformPlayerEvent) -> Unit)?) { this.listener = listener }
        override suspend fun prepare(source: PlaybackSource, resumePositionSeconds: Double) { prepareCalls += 1 }
        override fun play() { playCallCount += 1 }
        override fun pause() { pauseCalled = true }
        override fun seekTo(positionSeconds: Double) { seeks += positionSeconds }
        override fun setVolume(volume: Float) = Unit
        override fun setMuted(muted: Boolean) = Unit
        override fun release() { released = true }
    }

    private class FakeRepository(
        private val compatibilityRequired: Boolean,
        private val transcodeFails: Boolean = false,
        private val transcodedUntil: Double = 0.0,
        private val subtitlePayload: SubtitlesPayload = SubtitlesPayload(),
        private val subtitleDelayMillis: Long = 0,
    ) : PlaybackRepository {
        val saved = mutableListOf<WatchProgressUpdate>()
        val stopped = mutableListOf<TranscodeControl>()
        val startTimes = mutableListOf<Double>()
        var startCount = 0
        /** 非 null 时 saveProgress 挂起不返回：模拟弱网下网络往返未完成。 */
        var saveProgressGate: kotlinx.coroutines.Deferred<Unit>? = null
        var heartbeatStatus = TranscodeStatus(status = "ready", ready = true, transcodedUntil = transcodedUntil)
        var heartbeatDelayMillis: Long = 0
        var heartbeatCalls = 0
        override suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = VideoMeta(
            bangumiId = bangumiId,
            episode = episode,
            duration = 1_200.0,
            file = VideoFile(index = file, duration = 1_200.0, compatibilityRequired = compatibilityRequired),
        )
        override suspend fun progress() = WatchProgressPayload()
        override suspend fun saveProgress(update: WatchProgressUpdate): WatchProgressSaved {
            saveProgressGate?.join()
            saved += update
            return WatchProgressSaved(item = WatchProgress())
        }
        override suspend fun startTranscode(start: TranscodeStart): TranscodeStatus {
            startCount += 1
            startTimes += start.startTime
            val key = "lease-$startCount"
            return TranscodeStatus(
                key = key,
                status = if (transcodeFails) "failed" else "ready",
                ready = !transcodeFails,
                playlistUrl = if (transcodeFails) null else "/api/transcode/hls/$key/index.m3u8",
                error = if (transcodeFails) "/private/server/path must not escape" else null,
                transcodedUntil = transcodedUntil,
                source = TranscodeSource(duration = 1_200.0, startTime = start.startTime),
            )
        }
        override suspend fun transcodeStatus(key: String, clientId: String) = error("not expected")
        override suspend fun heartbeat(control: TranscodeControl): TranscodeStatus {
            heartbeatCalls += 1
            if (heartbeatDelayMillis > 0) kotlinx.coroutines.delay(heartbeatDelayMillis)
            return heartbeatStatus
        }
        override suspend fun stopTranscode(control: TranscodeControl): OkResponse { stopped += control; return OkResponse() }
        override suspend fun subtitles(bangumiId: Int, episode: Double, file: Int, episodeKind: String): SubtitlesPayload {
            if (subtitleDelayMillis > 0) kotlinx.coroutines.delay(subtitleDelayMillis)
            return subtitlePayload
        }
        override fun directVideoUrl(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = "https://bangumi.example/api/video"
        override fun subtitleVttUrl(
            bangumiId: Int,
            episode: Double,
            file: Int,
            subtitleId: String,
            offset: Double,
            sourceStartTime: Double,
            line: Int,
            size: Int,
            episodeKind: String,
        ) = "api/subtitles/vtt?bangumi_id=$bangumiId&episode=$episode&file=$file&subtitle=$subtitleId&offset=$offset&line=$line&size=$size"
        override fun absoluteUrl(value: String) = when {
            value.startsWith("http") -> value
            value.startsWith("/") -> "https://bangumi.example$value"
            else -> "https://bangumi.example/$value"
        }
    }

    private companion object {
        val REQUEST = PlaybackRequest(7, 3.0, 0, "第 3 集")
    }
}
