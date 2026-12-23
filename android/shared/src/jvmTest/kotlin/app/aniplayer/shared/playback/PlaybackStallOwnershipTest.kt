package app.aniplayer.shared.playback

import app.aniplayer.shared.model.*
import app.aniplayer.shared.repository.PlaybackRepository
import kotlinx.coroutines.*
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** Two real threads, with the explicit command inside the old check/act window. */
class PlaybackStallOwnershipTest {
    @Test fun explicitEpisodeOpenWinsAfterRecoveryValidatedTheOldSource() = exerciseExplicitCommand(close = false)
    @Test fun explicitCloseWinsAfterRecoveryValidatedTheOldSource() = exerciseExplicitCommand(close = true)

    private fun exerciseExplicitCommand(close: Boolean) {
        val dispatcher = Executors.newSingleThreadExecutor { Thread(it, "stall-recovery-test") }.asCoroutineDispatcher()
        val scope = CoroutineScope(SupervisorJob() + dispatcher)
        val checked = CountDownLatch(1)
        val release = CountDownLatch(1)
        val player = Player()
        val coordinator = PlaybackCoordinator(
            repository = Repository(), player = player, scope = scope,
            delayProvider = object : DelayProvider { override suspend fun delayMillis(milliseconds: Long) = awaitCancellation() },
            onSessionExpired = {},
            beforeStallRecoveryCommit = {
                checked.countDown()
                check(release.await(5, TimeUnit.SECONDS))
            },
        )
        fun waitFor(condition: () -> Boolean) = runBlocking {
            withTimeout(5_000) { while (!condition()) delay(5) }
        }
        try {
            coordinator.open(PlaybackRequest(1, 1.0, 0, "A"))
            waitFor { coordinator.state.value is PlaybackViewState.Ready }
            player.listener?.invoke(PlatformPlayerEvent.Buffering(true))
            waitFor { (coordinator.state.value as? PlaybackViewState.Ready)?.buffering == true }
            coordinator.recoverStalledPlayback()
            assertTrue(checked.await(5, TimeUnit.SECONDS))
            // The JUnit thread issues B while the recovery thread has checked A.
            if (close) coordinator.close() else coordinator.open(PlaybackRequest(1, 2.0, 0, "B"))
            release.countDown()
            if (close) {
                waitFor { coordinator.state.value == PlaybackViewState.Idle }
                assertEquals(1, player.prepared.size)
            } else {
                waitFor { (coordinator.state.value as? PlaybackViewState.Ready)?.request?.episode == 2.0 }
                assertEquals("https://fixture.invalid/episode-2.0", player.prepared.last().url)
                assertEquals(2, player.prepared.size)
            }
        } finally {
            release.countDown()
            runBlocking { coordinator.shutdown() }
            scope.cancel()
            dispatcher.close()
        }
    }

    private class Player : PlatformPlayer {
        @Volatile var listener: ((PlatformPlayerEvent) -> Unit)? = null
        val prepared = CopyOnWriteArrayList<PlaybackSource>()
        override fun setEventListener(listener: ((PlatformPlayerEvent) -> Unit)?) { this.listener = listener }
        override suspend fun prepare(source: PlaybackSource, resumePositionSeconds: Double) { prepared += source }
        override fun play() = Unit
        override fun pause() = Unit
        override fun seekTo(positionSeconds: Double) = Unit
        override fun setVolume(volume: Float) = Unit
        override fun setMuted(muted: Boolean) = Unit
        override fun release() = Unit
    }

    private class Repository : PlaybackRepository {
        override suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String) =
            VideoMeta(duration = 1_200.0, file = VideoFile(duration = 1_200.0, compatibilityRequired = false))
        override suspend fun progress() = WatchProgressPayload()
        override suspend fun saveProgress(update: WatchProgressUpdate) = WatchProgressSaved(item = WatchProgress())
        override suspend fun subtitles(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = SubtitlesPayload()
        override suspend fun startTranscode(start: TranscodeStart): TranscodeStatus = error("direct source")
        override suspend fun transcodeStatus(key: String, clientId: String): TranscodeStatus = error("direct source")
        override suspend fun heartbeat(control: TranscodeControl): TranscodeStatus = error("direct source")
        override suspend fun stopTranscode(control: TranscodeControl) = OkResponse()
        override fun directVideoUrl(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = "https://fixture.invalid/episode-$episode"
        override fun absoluteUrl(value: String) = value
        override fun subtitleVttUrl(bangumiId: Int, episode: Double, file: Int, subtitleId: String,
            offset: Double, sourceStartTime: Double, line: Int, size: Int,
            episodeKind: String,
        ) = error("no subtitles")
    }
}
