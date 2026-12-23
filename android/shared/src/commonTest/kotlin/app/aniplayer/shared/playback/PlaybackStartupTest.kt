package app.aniplayer.shared.playback

import app.aniplayer.shared.model.AniPlayerException
import app.aniplayer.shared.model.SubtitlesPayload
import app.aniplayer.shared.model.OkResponse
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.model.TranscodeControl
import app.aniplayer.shared.model.TranscodeSource
import app.aniplayer.shared.model.TranscodeStart
import app.aniplayer.shared.model.TranscodeStatus
import app.aniplayer.shared.model.VideoAudioTrack
import app.aniplayer.shared.model.VideoFile
import app.aniplayer.shared.model.VideoFileSummary
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.model.WatchProgressPayload
import app.aniplayer.shared.model.WatchProgressSaved
import app.aniplayer.shared.model.WatchProgressUpdate
import app.aniplayer.shared.repository.PlaybackRepository
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertTrue

/** Startup overlap and correct playback after buffering/seek. Fake I/O is not production acceptance. */
@OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
class PlaybackStartupTest {
    @Test
    fun originalPlaybackAndLocalTranscodeConsumeTheMetadataVersion() = runTest {
        val version = "a".repeat(64)
        val original = "https://bangumi.example/api/video?source_version=$version"
        val urls = mutableListOf<String>()
        val player = object : FakePlayer(), ClientTranscodePlatform {
            override suspend fun openClientTranscode(
                sourceUrl: String, file: VideoFile, durationSeconds: Double, resumeSeconds: Double,
            ): ClientTranscodeAsset {
                urls += sourceUrl
                return ClientTranscodeAsset("/local.m3u8") {}
            }
        }
        val direct = coordinator(FakeRepo(compatibilityRequired = false, sourceVersion = version), player, this)
        direct.open(REQUEST); runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(direct.state.value)
        assertEquals(original, ready.source.url)
        direct.shutdown()

        val local = PlaybackCoordinator(
            FakeRepo(sourceVersion = version, mediaDuration = 60.0), player, this,
            clientTranscodeAllowed = { true },
        )
        local.open(REQUEST.copy(originalQuality = true)); runCurrent()
        assertEquals(listOf(original), urls)
        local.shutdown()
    }

    @Test
    fun compatibleSeekKeepsTheSelectedVersionUntilTheViewerChangesSource() = runTest {
        val selected = "a".repeat(64)
        val other = "b".repeat(64)
        val repo = FakeRepo(sourceVersion = selected, absoluteFrontier = true)
        val c = coordinator(repo, FakePlayer(), this)

        c.open(REQUEST); runCurrent()
        repo.sourceVersion = other
        c.seek(600.0); runCurrent()
        c.reopen { it.copy(file = 1) }; runCurrent()

        c.shutdown()
        assertEquals(listOf(selected, selected, other), repo.starts.map { it.sourceVersion })
        assertEquals(listOf(0, 0, 1), repo.starts.map { it.file })
    }

    @Test
    fun sourcePickerUsesTheCurrentIndexOfTheVersionFromTheMenu() = runTest {
        val selected = "b".repeat(64)
        val repo = FakeRepo(sourceVersion = "a".repeat(64), absoluteFrontier = true)
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST); runCurrent()
        repo.selectedMeta = VideoMeta(file = VideoFile(index = 2, sourceVersion = selected, compatibilityRequired = true))
        c.selectSource(VideoFileSummary(index = 1, sourceVersion = selected)); runCurrent()
        assertEquals(2, assertIs<PlaybackViewState.Ready>(c.state.value).request.file)
        c.seek(600.0); runCurrent()
        c.shutdown()

        assertEquals(listOf(1 to selected), repo.selectedLookups)
        assertEquals(listOf(0, 2, 2), repo.starts.map { it.file })
        assertEquals(listOf(selected, selected), repo.starts.drop(1).map { it.sourceVersion })
    }

    @Test
    fun retryRefreshesTheBoundFileAndResumesAfterItsIndexChanges() = runTest {
        val version = "a".repeat(64)
        val repo = FakeRepo(sourceVersion = version, absoluteFrontier = true)
        val player = FakePlayer()
        val c = coordinator(repo, player, this)
        c.open(REQUEST.copy(qualityHeight = 720)); runCurrent()
        player.emit(PlatformPlayerEvent.Position(42.0, 1200.0)); runCurrent()
        player.emit(PlatformPlayerEvent.Failed("connection interrupted")); runCurrent()

        repo.selectedMeta = VideoMeta(file = VideoFile(index = 2, sourceVersion = version, compatibilityRequired = true))
        c.retry(); runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(c.state.value)
        c.shutdown()

        assertEquals(listOf(0 to version), repo.selectedLookups)
        assertEquals(listOf(0, 2), repo.starts.map { it.file })
        assertEquals(42.0, ready.positionSeconds)
    }

    @Test
    fun retryRejectsAReplacementAtThePreviousIndex() = runTest {
        val version = "a".repeat(64)
        val repo = FakeRepo(sourceVersion = version, absoluteFrontier = true)
        val player = FakePlayer()
        val c = coordinator(repo, player, this)
        c.open(REQUEST.copy(qualityHeight = 720)); runCurrent()
        player.emit(PlatformPlayerEvent.Failed("connection interrupted")); runCurrent()

        repo.selectedFailure = AniPlayerException.Http(status = 409, userMessage = "片源已变化")
        repo.sourceVersion = "b".repeat(64)
        c.retry(); runCurrent()
        val error = assertIs<PlaybackViewState.Error>(c.state.value)
        c.shutdown()

        assertEquals(listOf(0 to version), repo.selectedLookups)
        assertEquals(listOf(version), repo.starts.map { it.sourceVersion })
        assertTrue(error.message.contains("重新选择"))
        assertFalse(error.canRetry)
    }

    @Test
    fun hlsConflictRevalidatesOnceAtTheCurrentPosition() = runTest {
        val version = "a".repeat(64)
        val repo = FakeRepo(sourceVersion = version, absoluteFrontier = true)
        val player = FakePlayer()
        val c = coordinator(repo, player, this)
        c.open(REQUEST.copy(qualityHeight = 720)); runCurrent()
        player.emit(PlatformPlayerEvent.Position(42.0, 1200.0)); runCurrent()
        repo.selectedMeta = VideoMeta(file = VideoFile(index = 2, sourceVersion = version, compatibilityRequired = true))

        player.emit(PlatformPlayerEvent.SourceChanged); runCurrent()
        val recovered = assertIs<PlaybackViewState.Ready>(c.state.value)
        assertEquals(42.0, recovered.positionSeconds)
        assertEquals(2, recovered.request.file)
        assertEquals(listOf(0 to version), repo.selectedLookups)
        assertEquals(emptyList(), repo.savedUpdates)
        assertEquals(listOf("lease-1"), repo.stopped.map { it.key })

        player.emit(PlatformPlayerEvent.SourceChanged); runCurrent()
        assertTrue(assertIs<PlaybackViewState.Error>(c.state.value).canRetry)
        assertEquals(listOf(0, 2), repo.starts.map { it.file })
        assertEquals(listOf(version, version), repo.starts.map { it.sourceVersion })
        assertEquals(listOf("lease-1", "lease-2"), repo.stopped.map { it.key })
        c.shutdown()
    }

    @Test
    fun sourceConflictDuringPrepareCannotPublishTheSupersededSource() = runTest {
        val version = "a".repeat(64)
        val repo = FakeRepo(sourceVersion = version, absoluteFrontier = true, savedPosition = 51.0)
        repo.selectedMeta = VideoMeta(file = VideoFile(index = 1, sourceVersion = version, compatibilityRequired = true))
        val player = object : FakePlayer() {
            var attempts = 0
            override suspend fun prepare(source: PlaybackSource, resumePositionSeconds: Double) {
                if (++attempts == 1) {
                    emit(PlatformPlayerEvent.SourceChanged)
                    awaitCancellation()
                }
            }
        }
        val c = coordinator(repo, player, this)
        c.open(REQUEST.copy(qualityHeight = 720)); runCurrent()
        val recovered = assertIs<PlaybackViewState.Ready>(c.state.value)
        assertEquals(1, recovered.request.file)
        assertEquals(51.0, recovered.positionSeconds)
        assertEquals(listOf(0 to version), repo.selectedLookups)
        assertEquals(listOf("lease-1"), repo.stopped.map { it.key })
        c.shutdown()
    }

    @Test
    fun transcodeStartConflictStopsUntilTheViewerChoosesANewSource() = runTest {
        val version = "a".repeat(64)
        val repo = FakeRepo(sourceVersion = version)
        repo.transcodeFailure = AniPlayerException.Http(status = 409, userMessage = "片源已变化")
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST.copy(qualityHeight = 720)); runCurrent()
        assertFalse(assertIs<PlaybackViewState.Error>(c.state.value).canRetry)
        c.retry(); runCurrent()
        assertEquals(listOf(version), repo.starts.map { it.sourceVersion })
        c.shutdown()
    }

    @Test
    fun httpConflictClassificationDistinguishesMediaFromSubtitleAndNetworkErrors() {
        assertTrue(isVersionedPlaybackResource("https://example.test/api/transcode/hls/key/index.m3u8?generation=g"))
        assertFalse(isVersionedPlaybackResource("https://example.test/api/transcode/hls/key/index.m3u8"))
        assertFalse(isVersionedPlaybackResource("https://example.test/api/subtitles/vtt?source_version=v"))
        assertTrue(isPlaybackSourceConflict(409, "https://example.test/api/video?source_version=v", null))
        assertTrue(isPlaybackSourceConflict(409, "https://example.test/api/transcode/hls/key/0.ts?generation=g", null))
        assertTrue(isPlaybackSourceConflict(-1, null, "source-changed"))
        assertFalse(isPlaybackSourceConflict(500, "https://example.test/api/video?source_version=v", "source-changed"))
        assertFalse(isPlaybackSourceConflict(409, "https://example.test/api/subtitles/vtt?source_version=v", "subtitle-changed"))
        assertFalse(isPlaybackSourceConflict(409, "https://example.test/api/subtitles/vtt?source_version=v", null))
        assertFalse(isPlaybackSourceConflict(409, "https://example.test/other?url=/api/video&source_version=v", null))
        assertFalse(isPlaybackSourceConflict(409, "https://example.test/api/video", null))
    }

    @Test
    fun explicitQualityMustTranscodeCompatibleSource() = runTest {
        val repo = FakeRepo(compatibilityRequired = false)
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST.copy(qualityHeight = 480)); runCurrent()
        val ready = c.state.value as PlaybackViewState.Ready
        val starts = repo.starts.toList()
        c.shutdown()
        assertTrue(ready.source.isHls && starts.any { it.qualityHeight == 480 },
            "480p requested but source.isHls=${ready.source.isHls}, starts=$starts")
    }

    @Test
    fun downgradeMustPreservePlayIntentDuringActualBuffering() = runTest {
        val repo = FakeRepo()
        val player = FakePlayer()
        val c = coordinator(repo, player, this)
        c.open(REQUEST); runCurrent()
        player.emit(PlatformPlayerEvent.Playing(false)); runCurrent()
        player.emit(PlatformPlayerEvent.BufferedAhead(1.0)); runCurrent()
        player.emit(PlatformPlayerEvent.Bandwidth(900_000.0 / 8)); runCurrent()
        player.emit(PlatformPlayerEvent.Buffering(true)); runCurrent()
        val ready = c.state.value as PlaybackViewState.Ready
        val profiles = repo.starts.map { it.profileId }
        c.shutdown()
        assertTrue(ready.playing, "downgrade profiles=$profiles recovered playing=${ready.playing}")
    }

    @Test
    fun absoluteEncodedFrontierMustNotAddSourceStartTwice() = runTest {
        val repo = FakeRepo(absoluteFrontier = true)
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST); runCurrent()
        c.seek(600.0); runCurrent()
        c.seek(900.0); runCurrent()
        val starts = repo.starts.map { it.startTime }
        c.shutdown()
        assertEquals(listOf(0.0, 600.0, 900.0), starts,
            "source start=600, backend absolute frontier=620; 900 must restart transcode")
    }

    @Test
    fun fallbackMustPreservePlayIntentAfterPlatformStopsOnError() = runTest {
        val repo = FakeRepo()
        val player = FakePlayer()
        val c = PlaybackCoordinator(repo, player, this,
            delayProvider = object : DelayProvider { override suspend fun delayMillis(milliseconds: Long): Unit = awaitCancellation() },
            canDirectPlayFile = { true })
        c.open(REQUEST); runCurrent()
        player.emit(PlatformPlayerEvent.Playing(false)); runCurrent()
        player.emit(PlatformPlayerEvent.Failed("decode error")); runCurrent()
        val ready = c.state.value as PlaybackViewState.Ready
        c.shutdown()
        assertTrue(ready.source.isHls && ready.playing,
            "fallback source.isHls=${ready.source.isHls}, playing=${ready.playing}")
    }

    @Test
    fun reopenMustKeepDowngradedTierForSameEpisode() = runTest {
        val repo = FakeRepo()
        val player = FakePlayer()
        val c = coordinator(repo, player, this)
        c.open(REQUEST); runCurrent()
        player.emit(PlatformPlayerEvent.BufferedAhead(1.0)); runCurrent()
        player.emit(PlatformPlayerEvent.Bandwidth(900_000.0 / 8)); runCurrent()
        player.emit(PlatformPlayerEvent.Buffering(true)); runCurrent()
        c.reopen { it }; runCurrent()
        val profiles = repo.starts.map { it.profileId }
        c.shutdown()
        assertEquals(listOf("p1080", "p720", "p720"), profiles)
    }


    @Test
    fun softSubtitleMustRebaseAfterNonzeroHlsSeek() = runTest {
        val repo = FakeRepo(absoluteFrontier = true)
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST.copy(subtitleUrl = "/api/subtitles/vtt?source_start=0.000")); runCurrent()
        c.seek(600.0); runCurrent()
        val ready = c.state.value as PlaybackViewState.Ready
        c.shutdown()
        assertEquals(600.0, ready.source.sourceStartSeconds)
        assertTrue(ready.source.subtitleUrl.orEmpty().contains("source_start=600.000"),
            "HLS source starts at 600 but subtitle URL remains ${ready.source.subtitleUrl}")
    }

    @Test fun subtitleDiscoveryAndTranscodePrepareOverlap() = runTest {
        val repo = FakeRepo(subtitleDelay = 1000, transcodeDelay = 2000)
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST); runCurrent()
        val earlyStart = repo.starts.size
        advanceTimeBy(2001); runCurrent()
        val ready = c.state.value as? PlaybackViewState.Ready
        c.shutdown()
        assertEquals(1, earlyStart, "transcode must start before slow subtitle discovery")
        assertTrue(ready != null, "2s transcode plus 1s subtitles must take 2s, not 3s")
        assertTrue(ready.source.subtitleUrl.orEmpty().contains("subtitle=zh"))
    }

    @Test fun closeCancelsAllPreparationChildren() = runTest {
        val repo = FakeRepo(metaDelay = 50000, subtitleDelay = 50000, progressDelay = 50000)
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST); runCurrent(); c.close(); runCurrent()
        val cancelled = repo.cancelled.toSet()
        c.shutdown()
        assertEquals(setOf("meta", "progress", "subtitles"), cancelled)
    }

    @Test fun explicitPauseDuringLoadingWinsOverAutoplay() = runTest {
        val repo = FakeRepo(transcodeDelay = 1000)
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST); runCurrent(); c.pause()
        advanceTimeBy(1001); runCurrent()
        val playing = (c.state.value as PlaybackViewState.Ready).playing
        c.shutdown(); assertEquals(false, playing)
    }

    @Test fun softSubtitleReopenKeepsPreviouslyDowngradedCompatibleSource() = runTest {
        val repo = FakeRepo(compatibilityRequired = false)
        val player = FakePlayer(); val c = coordinator(repo, player, this)
        c.open(REQUEST.copy(subtitleId = "burn")); runCurrent()
        player.emit(PlatformPlayerEvent.BufferedAhead(1.0))
        player.emit(PlatformPlayerEvent.Bandwidth(900_000.0 / 8))
        player.emit(PlatformPlayerEvent.Buffering(true)); runCurrent()
        c.reopen { it.copy(subtitleId = null, subtitleUrl = "/api/subtitles/vtt?source_start=0") }; runCurrent()
        val ready = c.state.value as PlaybackViewState.Ready
        val profiles = repo.starts.map { it.profileId }
        c.shutdown()
        assertTrue(ready.source.isHls, "retained p720 must not be bypassed by direct source")
        assertEquals(listOf("p1080", "p720", "p720"), profiles)
    }

    @Test fun subtitleFinishingBeforeSlowSourceIsNotCancelledByEarlyBudget() = runTest {
        val repo = FakeRepo(subtitleDelay = 1700, transcodeDelay = 2000)
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST); runCurrent(); advanceTimeBy(2001); runCurrent()
        val ready = c.state.value as PlaybackViewState.Ready
        c.shutdown()
        assertTrue(ready.source.subtitleUrl.orEmpty().contains("subtitle=zh"))
        assertEquals(1, repo.starts.size)
    }

    @Test fun oldEndedWhileNextEpisodeLoadingCannotCancelNewAutoplay() = runTest {
        val repo = FakeRepo(transcodeDelay = 1000)
        val player = FakePlayer(); val c = coordinator(repo, player, this)
        c.open(REQUEST); runCurrent(); advanceTimeBy(1001); runCurrent()
        var ended = 0; c.onEpisodeEnded = { ended++ }
        c.open(REQUEST.copy(episode = 2.0)); runCurrent()
        player.emit(PlatformPlayerEvent.Ended); runCurrent()
        advanceTimeBy(1001); runCurrent()
        val ready = c.state.value as PlaybackViewState.Ready
        c.shutdown()
        assertTrue(ready.playing); assertEquals(0, ended)
    }

    @Test fun cancelAfterAcquiringLeaseStopsItAndSubtitleTask() = runTest {
        val repo = FakeRepo(subtitleDelay = 50000)
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST); runCurrent()
        c.close(); runCurrent()
        val stopped = repo.stopped.toList(); val cancelled = repo.cancelled.toSet()
        c.shutdown()
        assertEquals(1, stopped.size); assertTrue("subtitles" in cancelled)
    }

    @Test fun sameNumberDifferentKindUsesOwnResumeAndTracksOnReopen() = runTest {
        val repo = FakeRepo(savedPosition = 125.0, specialPosition = 32.0)
        val playback = coordinator(repo, FakePlayer(), this)
        playback.open(REQUEST)
        runCurrent()
        assertEquals(125.0, assertIs<PlaybackViewState.Ready>(playback.state.value).positionSeconds)
        playback.reopen { it.copy(episodeKind = "sp") }
        runCurrent()
        val special = assertIs<PlaybackViewState.Ready>(playback.state.value)
        assertEquals(32.0, special.positionSeconds)
        assertEquals("sp", special.request.episodeKind)
        assertEquals(listOf("tv", "sp"), repo.starts.map { it.episodeKind })
        assertEquals(listOf("tv", "sp"), repo.metadataKinds)
        assertEquals(listOf("tv", "sp"), repo.subtitleKinds)
        assertTrue(special.source.subtitleUrl.orEmpty().contains("kind=sp"))
        playback.shutdown()
        assertEquals(setOf("tv", "sp"), repo.savedUpdates.map { it.episodeKind }.toSet())
        assertTrue(repo.savedUpdates.all { (it.revision ?: 0) > 0 })
    }

    @Test fun specialDirectSourceKeepsKindAndVersionWithoutTvHistory() = runTest {
        val version = "b".repeat(64)
        val repo = FakeRepo(compatibilityRequired = false, sourceVersion = version, savedPosition = 91.0)
        val playback = coordinator(repo, FakePlayer(), this)
        playback.open(REQUEST.copy(episodeKind = "sp"))
        runCurrent()
        val ready = assertIs<PlaybackViewState.Ready>(playback.state.value)
        assertEquals(0.0, ready.positionSeconds)
        assertEquals("https://bangumi.example/api/video?kind=sp&source_version=$version", ready.source.url)
        playback.shutdown()
    }

    @Test fun savedResumeUsesActualQuantizedHlsStartForDefaultSubtitle() = runTest {
        val repo = FakeRepo(savedPosition = 605.25, actualStart = 600.0)
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST); runCurrent()
        val ready = c.state.value as PlaybackViewState.Ready
        c.shutdown()
        assertEquals(605.25, ready.positionSeconds)
        assertEquals(605.25, repo.starts.single().startTime)
        assertEquals(600.0, ready.source.sourceStartSeconds)
        assertTrue(ready.source.subtitleUrl.orEmpty().contains("source_start=600.000"))
    }

    @Test
    fun explicitAudioKeepsPositionPauseAndTrackThroughSeekAndQuality() = runTest {
        val repo = FakeRepo(
            compatibilityRequired = false,
            absoluteFrontier = true,
            savedPosition = 120.0,
            audioByFile = mapOf(0 to listOf(VideoAudioTrack(1, language = "jpn"), VideoAudioTrack(4, language = "eng"))),
        )
        var localTranscodeAttempts = 0
        val player = object : FakePlayer(), ClientTranscodePlatform {
            override suspend fun openClientTranscode(
                sourceUrl: String, file: VideoFile, durationSeconds: Double, resumeSeconds: Double,
            ): ClientTranscodeAsset {
                localTranscodeAttempts++
                return ClientTranscodeAsset("/local.m3u8") {}
            }
        }
        val c = coordinator(repo, player, this)
        c.open(REQUEST.copy(originalQuality = true), autoplay = false); runCurrent()
        val direct = assertIs<PlaybackViewState.Ready>(c.state.value)
        assertEquals(false, direct.source.isHls)
        c.selectAudioTrack(direct.audioOptions, 4); runCurrent()
        val selected = assertIs<PlaybackViewState.Ready>(c.state.value)
        assertTrue(selected.source.isHls)
        assertEquals(false, selected.playing)
        assertEquals(120.0, selected.positionSeconds)
        assertEquals(4, selected.audioOptions.selectedStreamIndex)
        assertEquals(0, localTranscodeAttempts)
        assertEquals(4, repo.starts.single().audioStream)
        assertEquals(120.0, repo.starts.single().startTime)

        c.seek(180.0); runCurrent()
        c.reopen { it.copy(qualityHeight = 480, originalQuality = false) }; runCurrent()
        assertEquals(listOf(4, 4, 4), repo.starts.map { it.audioStream })
        assertEquals(listOf(120.0, 180.0, 180.0), repo.starts.map { it.startTime })
        val resized = assertIs<PlaybackViewState.Ready>(c.state.value)
        c.selectAudioTrack(resized.audioOptions, null); runCurrent()
        assertEquals(null, repo.starts.last().audioStream)
        assertEquals(null, assertIs<PlaybackViewState.Ready>(c.state.value).audioOptions.selectedStreamIndex)
        c.shutdown()
    }

    @Test
    fun sourceSwitchRemapsOnlyUniqueAudioAndIgnoresStaleMenu() = runTest {
        val japanese = VideoAudioTrack(1, language = "jpn")
        val dub = VideoAudioTrack(4, language = "eng", title = "English Dub")
        val repo = FakeRepo(
            compatibilityRequired = false,
            audioByFile = mapOf(
                0 to listOf(japanese, dub),
                1 to listOf(japanese.copy(streamIndex = 4), dub.copy(streamIndex = 7, language = "en", title = " english dub ")),
                2 to listOf(japanese, dub.copy(streamIndex = 6), dub.copy(streamIndex = 7)),
                3 to listOf(japanese, VideoAudioTrack(4, language = "fra")),
            ),
        )
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST); runCurrent()
        val first = assertIs<PlaybackViewState.Ready>(c.state.value).audioOptions
        c.selectAudioTrack(first, 4); runCurrent()
        c.reopen { it.copy(file = 1) }; runCurrent()
        val second = assertIs<PlaybackViewState.Ready>(c.state.value)
        assertEquals(7, second.audioOptions.selectedStreamIndex)
        assertEquals(listOf(4, 7), repo.starts.map { it.audioStream })

        c.selectAudioTrack(first, 1); runCurrent()
        assertEquals(7, assertIs<PlaybackViewState.Ready>(c.state.value).audioOptions.selectedStreamIndex)
        c.reopen { it.copy(file = 2) }; runCurrent()
        val ambiguous = assertIs<PlaybackViewState.Ready>(c.state.value)
        assertEquals(null, ambiguous.audioOptions.selectedStreamIndex)
        assertEquals(false, ambiguous.source.isHls)
        c.reopen { it.copy(file = 3) }; runCurrent()
        val missing = assertIs<PlaybackViewState.Ready>(c.state.value)
        assertEquals(null, missing.audioOptions.selectedStreamIndex)
        assertEquals(false, missing.source.isHls)
        c.reopen { it.copy(file = 0) }; runCurrent()
        assertEquals(4, repo.starts.last().audioStream)
        c.open(REQUEST.copy(episode = 2.0)); runCurrent()
        assertEquals(null, assertIs<PlaybackViewState.Ready>(c.state.value).audioOptions.selectedStreamIndex)
        assertEquals(listOf(4, 7, 4), repo.starts.map { it.audioStream })
        c.shutdown()
    }

    @Test
    fun explicitAudioRequiresTheServerToConfirmTheMappedStream() = runTest {
        val repo = FakeRepo(
            compatibilityRequired = false,
            echoAudioStream = false,
            audioByFile = mapOf(0 to listOf(VideoAudioTrack(1), VideoAudioTrack(4))),
        )
        val c = coordinator(repo, FakePlayer(), this)
        c.open(REQUEST); runCurrent()
        val direct = assertIs<PlaybackViewState.Ready>(c.state.value)
        c.selectAudioTrack(direct.audioOptions, 4); runCurrent()
        assertIs<PlaybackViewState.Error>(c.state.value)
        assertEquals(4, repo.starts.single().audioStream)
        assertEquals("lease-1", repo.stopped.single().key)
        c.shutdown()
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

    private open class FakePlayer : PlatformPlayer {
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
        private val absoluteFrontier: Boolean = false,
        val metaDelay: Long = 0, val progressDelay: Long = 0,
        val subtitleDelay: Long = 0, val transcodeDelay: Long = 0,
        val savedPosition: Double = 0.0, val actualStart: Double? = null,
        val specialPosition: Double? = null,
        val audioByFile: Map<Int, List<VideoAudioTrack>> = emptyMap(),
        val echoAudioStream: Boolean = true,
        var sourceVersion: String? = null,
        val mediaDuration: Double = 0.0,
    ) : PlaybackRepository {
        val starts = mutableListOf<TranscodeStart>()
        val subtitleKinds = mutableListOf<String>()
        val metadataKinds = mutableListOf<String>()
        val selectedLookups = mutableListOf<Pair<Int, String>>()
        var selectedMeta: VideoMeta? = null
        var selectedFailure: AniPlayerException.Http? = null
        var transcodeFailure: AniPlayerException.Http? = null
        val savedUpdates = mutableListOf<WatchProgressUpdate>()
        val stopped = mutableListOf<TranscodeControl>()
        var leaseCounter = 0
        val cancelled = mutableListOf<String>()
        private suspend fun wait(name: String, ms: Long) {
            try { delay(ms) } catch (e: CancellationException) { cancelled += name; throw e }
        }

        override suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String): VideoMeta {
            metadataKinds += episodeKind
            wait("meta", metaDelay)
            return VideoMeta(
            file = VideoFile(
                height = 1080,
                compatibilityRequired = compatibilityRequired,
                qualityOptions = listOf(),
                audioTracks = audioByFile[file].orEmpty(),
                sourceVersion = sourceVersion,
                duration = mediaDuration,
            ),
        )
        }

        override suspend fun startTranscode(start: TranscodeStart): TranscodeStatus {
            starts += start
            transcodeFailure?.let { throw it }
            wait("transcode", transcodeDelay)
            leaseCounter += 1
            return TranscodeStatus(
                key = "lease-$leaseCounter",
                status = "ready",
                ready = true,
                playlistUrl = "/api/transcode/hls/lease-$leaseCounter/index.m3u8",
                source = TranscodeSource(
                    duration = 1_200.0, startTime = actualStart ?: start.startTime,
                    audioStream = start.audioStream.takeIf { echoAudioStream },
                ),
                transcodedUntil = if (absoluteFrontier) start.startTime + 20.0 else 0.0,
            )
        }

        override suspend fun selectedVideoMeta(
            bangumiId: Int, episode: Double, file: Int, sourceVersion: String,
            episodeKind: String,
        ): VideoMeta {
            selectedLookups += file to sourceVersion
            selectedFailure?.let { throw it }
            return requireNotNull(selectedMeta)
        }

        override suspend fun transcodeStatus(key: String, clientId: String): TranscodeStatus =
            TranscodeStatus(key = key, status = "ready", ready = true, playlistUrl = "/x.m3u8")

        override suspend fun heartbeat(control: TranscodeControl): TranscodeStatus =
            TranscodeStatus(key = control.key, status = "ready", ready = true)

        override suspend fun stopTranscode(control: TranscodeControl): OkResponse {
            stopped += control
            return OkResponse()
        }

        override suspend fun progress(): WatchProgressPayload {
            wait("progress", progressDelay)
            val tv = app.aniplayer.shared.model.WatchProgress(
                bangumiId = 1, episode = 1.0, file = 0, position = savedPosition, duration = 1200.0,
            )
            return WatchProgressPayload(items = buildMap {
                put("1:1:0", tv)
                specialPosition?.let { put("1:1:0::sp", tv.copy(position = it)) }
            })
        }

        override suspend fun saveProgress(update: WatchProgressUpdate): WatchProgressSaved {
            savedUpdates += update
            return WatchProgressSaved(item = app.aniplayer.shared.model.WatchProgress())
        }

        override fun directVideoUrl(bangumiId: Int, episode: Double, file: Int, episodeKind: String): String = if (episodeKind == "sp") "/api/video?kind=sp" else "/api/video"
        override fun absoluteUrl(path: String): String = "https://bangumi.example$path"

        override suspend fun subtitles(bangumiId: Int, episode: Double, file: Int, episodeKind: String): SubtitlesPayload {
            subtitleKinds += episodeKind
            wait("subtitles", subtitleDelay)
            return SubtitlesPayload(subtitles = listOf(app.aniplayer.shared.model.SubtitleItem(id = "zh", language = "简体中文", format = "srt")))
        }
        override fun subtitleVttUrl(bangumiId: Int, episode: Double, file: Int, subtitleId: String, offset: Double, sourceStartTime: Double, line: Int, size: Int, episodeKind: String): String = "api/subtitles/vtt?subtitle=$subtitleId&kind=$episodeKind"
    }

    @Test
    fun sourceSwitchKeepsProgressClearsOldSubtitleAndRebuildsInPlace() = runTest {
        val repo = FakeRepo(savedPosition = 540.0, transcodeDelay = 100)
        val player = FakePlayer()
        val c = coordinator(repo, player, this)
        c.open(REQUEST.copy(subtitleId = "embedded-file-0"))
        advanceTimeBy(200); runCurrent()
        val ready0 = assertIs<PlaybackViewState.Ready>(c.state.value)
        assertEquals(540.0, ready0.positionSeconds)

        // Switching to file 1 keeps Ready(rebuilding=true) instead of flashing Loading,
        // clears file 0's stale subtitleId, and starts file 1 at 540.0s.
        c.reopen { it.copy(file = 1) }
        val mid = assertIs<PlaybackViewState.Ready>(c.state.value)
        assertTrue(mid.rebuilding && mid.buffering)

        // Rapid second switch while file 1 is still preparing preserves 540.0s to file 2!
        c.reopen { it.copy(file = 2) }
        advanceTimeBy(200); runCurrent()
        val ready2 = assertIs<PlaybackViewState.Ready>(c.state.value)
        assertEquals(2, ready2.request.file)
        assertEquals(540.0, ready2.positionSeconds)
        assertEquals(null, repo.starts.last().subtitleId)
        assertEquals(540.0, repo.starts.last().startTime)
        c.shutdown()
    }

    private companion object {
        val REQUEST = PlaybackRequest(bangumiId = 1, episode = 1.0, file = 0, title = "弱网测试")
    }
}
