package app.aniplayer.shared.playback

import app.aniplayer.shared.model.AniPlayerException
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackMediaKey
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.model.TranscodeControl
import app.aniplayer.shared.model.TranscodeStart
import app.aniplayer.shared.model.VideoFile
import app.aniplayer.shared.model.VideoFileSummary
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.model.WatchProgressUpdate
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.shared.network.platformEpochMillis
import app.aniplayer.shared.repository.PlaybackRepository
import io.ktor.http.encodeURLParameter
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

sealed interface PlaybackViewState {
    data object Idle : PlaybackViewState
    data class Loading(val request: PlaybackRequest, val message: String) : PlaybackViewState
    data class Ready(
        val request: PlaybackRequest,
        val source: PlaybackSource,
        val positionSeconds: Double,
        val durationSeconds: Double,
        val playing: Boolean,
        val buffering: Boolean,
        val volume: Float,
        val muted: Boolean,
        val playbackRate: Float = 1f,
        /** 当前位置之前的连续前向缓冲终点（绝对媒体秒），供进度条绘制预加载段。 */
        val bufferedSeconds: Double = 0.0,
        /** seek 跨编码前沿的重建进行中：UI 缓冲看门狗必须跳过，否则会按旧进度重开、丢掉用户的 seek。 */
        val rebuilding: Boolean = false,
        val audioOptions: PlaybackAudioOptions = PlaybackAudioOptions(),
    ) : PlaybackViewState
    data class Error(
        val request: PlaybackRequest?,
        val message: String,
        val positionSeconds: Double? = null,
        val canRetry: Boolean = true,
    ) : PlaybackViewState
}

/** 字幕显示偏好（偏移秒/垂直位置%/字号%），默认值与安卓端 PlaybackDisplayPrefs 一致。 */
data class SubtitleDisplayPrefs(val offsetSeconds: Double = 0.0, val linePercent: Int = 90, val sizePercent: Int = 100)

class PlaybackCoordinator(
    private val repository: PlaybackRepository,
    private val player: PlatformPlayer,
    private val scope: CoroutineScope,
    private val delayProvider: DelayProvider = CoroutineDelayProvider,
    private val playbackMode: PlaybackMode = PlaybackMode.AUTO,
    private val nowMillis: () -> Long = { platformEpochMillis() },
    /** 单集播放自然结束后的回调（连播/下一集由界面决定）。注意：保持在尾随 lambda 参数 onSessionExpired 之前。 */
    var onEpisodeEnded: (() -> Unit)? = null,
    private val onSessionExpired: suspend () -> Unit = {},
    private val clientTranscodeAllowed: suspend () -> Boolean = { true },
    /**
     * 设备直通判定：服务端 compatibility_required 按浏览器兼容性给出（HEVC/10bit
     * 一律要求转码），但安卓设备普遍具备 HEVC 硬解——满足该判定时无视兼容标记
     * 直放原片（原画+零转码等待）。null=完全跟随服务端判定。
     */
    private val canDirectPlayFile: ((VideoFile) -> Boolean)? = null,
    /** 直放实际解码失败（已回退转码）时上报，平台层可记忆以避免反复尝试。 */
    private val onDirectPlayFailure: ((VideoFile) -> Unit)? = null,
    /** 起播宽限窗口（测试注 0 恢复立即降档语义）。 */
    private val startupStallGraceMs: Long = STARTUP_STALL_GRACE_MS,
    /**
     * 用户上次手动选择的字幕语言键（"off"/"zh-0"/...，null=从未手动设置）。
     * 由平台层注入本地存储；open 时与字幕列表并行解析默认字幕。
     */
    private val subtitleLanguagePref: () -> String? = { null },
    /**
     * 用户字幕显示偏好（偏移秒/垂直位置%/字号%）：默认字幕 VTT 由服务端按这些
     * 参数烘进 cue settings，open 时解析默认字幕需要同一份值，由平台层注入。
     * 默认值与安卓端 PlaybackDisplayPrefs 一致（0/90/100）。
     */
    private val subtitleDisplayPrefs: () -> SubtitleDisplayPrefs = { SubtitleDisplayPrefs() },
    /** Test barrier before recovery commits; production uses the empty callback. */
    private val beforeStallRecoveryCommit: () -> Unit = {},
) {
    private val commandGate = PlaybackCommandGate()
    private val mutableState = MutableStateFlow<PlaybackViewState>(PlaybackViewState.Idle)
    val state: StateFlow<PlaybackViewState> = mutableState.asStateFlow()

    private var operation: Job? = null
    private var roomOpen: Pair<Long, PlaybackRequest>? = null
    private var selectedMetadata: Pair<PlaybackMediaKey, VideoMeta>? = null
    private var pendingSelection: Pair<PlaybackMediaKey, String>? = null
    private var nativePreparation: NativePreparation? = null
    private var sourceConflictRetried = false
    private var heartbeat: Job? = null
    private var progressWriter: Job? = null
    private var stallRecoveryCheck: Job? = null
    private var stallRecoveryUsed = false
    // 长按跳秒快进期间的缓冲是用户主动前跳越过缓冲前沿，不是网络卡顿：
    // 不记卡顿窗口（否则 30s 内两次即误降档重建）、不触发看门狗重开。
    @kotlin.concurrent.Volatile
    private var holdFastForwardActive = false

    fun setHoldFastForwardActive(active: Boolean) {
        holdFastForwardActive = active
        if (active) stallWindow.reset()
    }
    // open 协程写入、事件协程在 Failed 分支读取, 与 generation 同理需要 @Volatile
    // 保证跨线程可见性(2026-12-03 审查 D1)。
    @kotlin.concurrent.Volatile
    private var activeLocal: ClientTranscodeAsset? = null
    @kotlin.concurrent.Volatile
    private var activeLease: Lease? = null
    @kotlin.concurrent.Volatile
    private var audioPreference: AudioTrackPreference? = null
    // open/seek 等入口在调用方线程递增，事件协程在 scope 线程读取（ensureCurrent）：
    // 跨线程可见性必须由 @Volatile 保证，否则被取代的操作可能漏判过期、与新操作竞态。
    @kotlin.concurrent.Volatile
    private var generation = 0L
    private var hasPlayed = false
    // User intent survives buffering/isPlaying=false. Explicit commands own this flag.
    @kotlin.concurrent.Volatile
    private var playbackIntended = false
    private val mutableForeground = MutableStateFlow(true)
    internal val foreground = mutableForeground.asStateFlow()
    @kotlin.concurrent.Volatile
    private var preparedGeneration = -1L
    // 后台/锁屏导致的暂停: 回前台时据此自动续播。用户手动暂停的不自动续。
    private var pausedInBackground = false
    private var volume = 1f
    // 最近一次成功写入服务端的进度：暂停且位置未变的周期 tick 不再重复 PUT
    // （后台保活会话尤其明显——原先暂停后仍每 15s 发一次请求）。
    @kotlin.concurrent.Volatile
    private var lastPersistedPosition = Double.NaN
    @kotlin.concurrent.Volatile
    private var lastPersistedMedia: PlaybackMediaKey? = null
    private var muted = false
    private var speed = 1f
    private var lastRoomAppliedRate: Float? = null

    /** 服务端已编码到的绝对媒体秒数；窗口内的 seek 可原生跳转，无需重启转码。 */
    // 心跳协程（scope 线程）写、seek（调用方线程）读：与 generation 同类的跨线程
    // 可见性要求。失真只会让原生 seek 误走重建路径（体验降级），@Volatile 消除之。
    @kotlin.concurrent.Volatile
    private var encodedUntilSeconds = 0.0

    // 弱网策略：卡顿窗口驱动的保守降档（与 Web 端同参数）。
    private val stallWindow = StallWindow(nowMillis)
    private val throughputEstimator = ThroughputEstimator()
    private var lastBandwidthSampleAt: Long? = null
    private var bufferedAheadSeconds = 0.0
    // 写点在 openInternal/seek 的 finally(锁内), 读点在事件协程(无锁):
    // 过期 false 会让重建中的 seek 触发降档并以 seek 前旧位重启, 回滚用户进度。
    @kotlin.concurrent.Volatile
    private var seekingForRebuild = false
    private var pendingReopenPositionSeconds: Double? = null

    private var currentLadder: List<PlaybackProfileTier> = emptyList()
    private var activeProfileId: String? = null
    // 最近一次档位切换（降档或升档）的时刻：两类切换共用冷却计时，防来回跳档。
    private var lastProfileSwitchAtMs = 0L

    // 设备直通（无视服务端 compatibility_required 直放）状态：本次 open 是否
    // 走了直通、失败后是否已重试过一次（防循环）。
    @kotlin.concurrent.Volatile
    private var lastOpenUsedDirectOverride = false
    @kotlin.concurrent.Volatile
    private var directOverrideFile: VideoFile? = null
    // Ready 发出的时刻：起播宽限窗口内（首帧前的初始缓冲）不计网络卡顿——
    // 否则冷启动的首次缓冲会被 StallWindow 记为卡顿，30s 内两次即误降档重建
    // （与 Web 端「初始 waiting 不累计网络卡顿」语义对齐）。
    @kotlin.concurrent.Volatile
    private var readyAtMillis: Long = 0
    @kotlin.concurrent.Volatile
    private var directOverrideRetryUsed = false

    init {
        player.setEventListener { event ->
            val sourceGeneration = preparedGeneration
            scope.launch { if (sourceGeneration == generation) handlePlayerEvent(event, sourceGeneration) }
        }
    }

    fun open(request: PlaybackRequest, autoplay: Boolean = true) = commandGate.withLock { openLocked(request, autoplay) }
    fun retry() = commandGate.withLock {
        val failed = mutableState.value as? PlaybackViewState.Error ?: return@withLock
        val request = failed.request?.takeIf { failed.canRetry } ?: return@withLock
        refreshBoundSelection(request)
        sourceConflictRetried = false
        openLocked(request, playbackIntended, failed.positionSeconds, refreshSelection = false)
    }

    private fun openLocked(
        request: PlaybackRequest, autoplay: Boolean, position: Double? = null, refreshSelection: Boolean = true,
    ) {
        if (refreshSelection) clearSourceSelection()
        stallRecoveryUsed = false
        mutableForeground.value = true
        playbackIntended = autoplay
        activeProfileId = null
        currentLadder = emptyList()
        pendingReopenPositionSeconds = null
        operation?.cancel()
        seekingForRebuild = false
        val expectedGeneration = ++generation
        operation = scope.launch { openInternal(request, position, expectedGeneration) }
    }

    internal fun openRoomPlayback(
        expected: PlaybackViewState,
        request: PlaybackRequest,
        initialPosition: Double? = null,
    ): Boolean = commandGate.withLock {
        if (!mutableForeground.value || mutableState.value !== expected) return@withLock false
        if (operation?.isActive == true && roomOpen == (generation to request)) return@withLock true
        openLocked(request, autoplay = false, position = initialPosition)
        roomOpen = generation to request
        true
    }

    /** Redirect an in-flight guest Loading open directly to the host's live
     * position before wasting seconds transcoding from 0:00. */
    internal fun retargetRoomLoading(
        expected: PlaybackViewState.Loading,
        positionSeconds: Double,
    ): Boolean = commandGate.withLock {
        if (!mutableForeground.value || mutableState.value !== expected) return@withLock false
        openLocked(expected.request, autoplay = false, position = positionSeconds.coerceAtLeast(0.0))
        roomOpen = generation to expected.request
        true
    }

    internal fun restoreRoomPlaybackRate() = commandGate.withLock {
        val applied = lastRoomAppliedRate ?: return@withLock
        lastRoomAppliedRate = null
        val current = mutableState.value as? PlaybackViewState.Ready ?: return@withLock
        if (kotlin.math.abs(current.playbackRate - applied) < 0.01f && kotlin.math.abs(current.playbackRate - 1f) > 0.005f) {
            setPlaybackRate(1f)
        }
    }

    /** Apply the latest room intent as one player command, including a pause
     * received while a local HLS seek is still preparing its replacement. */
    internal fun applyRoomPlayback(
        expected: PlaybackViewState.Ready, playing: Boolean, position: Double?, playbackRate: Float,
    ): Boolean = commandGate.withLock {
        val current = mutableState.value as? PlaybackViewState.Ready ?: return@withLock false
        if (current.source !== expected.source || current.request != expected.request ||
            (generation != preparedGeneration && !current.rebuilding)
        ) return@withLock false
        if (!mutableForeground.value) {
            if (!playing) pausedInBackground = false
            return@withLock false
        }
        if (kotlin.math.abs(current.playbackRate - playbackRate) > 0.005f) {
            lastRoomAppliedRate = playbackRate
            setPlaybackRate(playbackRate)
        }
        if (!playing && (playbackIntended || current.playing)) pauseForRoomLocked()
        if (position != null) seekLocked(position, interactive = false)
        val atEnd = current.durationSeconds > 0 && (position ?: current.positionSeconds) >= current.durationSeconds - 0.05
        if (playing && !playbackIntended && !atEnd) {
            val seeking = (mutableState.value as? PlaybackViewState.Ready)?.rebuilding == true
            if (seeking) playbackIntended = true else playLocked()
        }
        true
    }

    private fun pauseForRoomLocked() {
        playbackIntended = false
        player.pause()
        updateReady { it.copy(playing = false) }
    }

    fun play() = commandGate.withLock { playLocked() }
    private fun playLocked() {
        playbackIntended = true
        player.play()
        hasPlayed = true
        updateReady { it.copy(playing = true) }
    }

    fun pause() = commandGate.withLock { pauseLocked() }
    private fun pauseLocked() {
        playbackIntended = false
        player.pause()
        updateReady { it.copy(playing = false) }
        scope.launch { persistProgress() }
    }

    fun seek(positionSeconds: Double) = commandGate.withLock { seekLocked(positionSeconds, interactive = true) }
    private fun seekLocked(positionSeconds: Double, interactive: Boolean) {
        val current = mutableState.value as? PlaybackViewState.Ready ?: return
        val target = positionSeconds.coerceIn(0.0, current.durationSeconds.takeIf { it > 0 } ?: Double.MAX_VALUE)
        fun applyLocalSeek(seconds: Double) {
            if (interactive) player.seekInteractively(seconds) else player.seekTo(seconds)
        }
        if (!current.source.isHls || activeLocal != null) {
            applyLocalSeek(target)
            mutableState.value = current.copy(positionSeconds = target, bufferedSeconds = target)
            return
        }
        // 深度流畅度核心：目标落在已编码窗口内时直接用播放器原生 seek，
        // 不停 ffmpeg、不重启转码（旧实现每次 HLS seek 都要重开，卡顿数秒）。
        val localTarget = target - current.source.sourceStartSeconds
        val encodedHorizon = encodedUntilSeconds
        if (!current.rebuilding && localTarget >= 0 && target <= encodedHorizon - 1.0) {
            stallWindow.reset() // 原生 seek 的短暂缓冲不是网络卡顿。
            applyLocalSeek(localTarget)
            mutableState.value = current.copy(positionSeconds = target, bufferedSeconds = target)
            return
        }
        // 越过编码前沿：重启转码（force seek），沿用既有租约清理流程。
        // 保持 Ready+buffering 态：拖动进度条跨前沿是常见操作，不能让整个
        // 播放器页面闪回加载骨架（那会被感知为“拖动坏了”）。
        // rebuilding 标志让 UI 缓冲看门狗跳过这段（重建可能超过看门狗阈值，
        // 且重开只会拿旧 positionSeconds，等于悄悄回滚用户的 seek）。
        // 加载中再次拖动是显式支持的：首次 seek 记住播放意图，重建完成后继续播；
        // 若被新 seek 取代，旧 finally 不得清 rebuilding 标志（否则新 seek 闪骨架）。
        seekingForRebuild = true
        updateReady { it.copy(buffering = true, playing = false, rebuilding = true) }
        stallWindow.reset()
        operation?.cancel()
        val expectedGeneration = ++generation
        operation = scope.launch {
            try {
                openInternal(current.request, target, expectedGeneration)
            } finally {
                if (expectedGeneration == generation) seekingForRebuild = false
            }
        }
    }

    fun setVolume(value: Float) {
        volume = value.coerceIn(0f, 1f)
        player.setVolume(volume)
        updateReady { it.copy(volume = volume) }
    }

    fun setMuted(value: Boolean) {
        muted = value
        player.setMuted(value)
        updateReady { it.copy(muted = value) }
    }

    fun setPlaybackRate(value: Float) {
        speed = value.coerceIn(0.25f, 4f)
        player.setPlaybackRate(speed)
        updateReady { it.copy(playbackRate = speed) }
    }

    /** Android's watchdog requests recovery; the lease owner decides whether it is safe.
     * A growing HLS encoder or an unknown network response must keep its source.
     * Recovery has one retry per explicit open, rather than an eight-second loop.
     */
    fun recoverStalledPlayback() = commandGate.withLock { recoverStalledPlaybackLocked() }
    private fun recoverStalledPlaybackLocked() {
        val current = mutableState.value as? PlaybackViewState.Ready ?: return
        if (!current.buffering || current.rebuilding || !playbackIntended || stallRecoveryUsed ||
            holdFastForwardActive || stallRecoveryCheck?.isActive == true) return
        val expectedGeneration = generation
        val lease = activeLease
        stallRecoveryCheck = scope.launch {
            if (current.source.isHls) {
                lease ?: return@launch
                val status = withTimeoutOrNull(FOREGROUND_LEASE_CHECK_MS) {
                    try {
                        repository.heartbeat(TranscodeControl(lease.key, lease.clientId))
                    } catch (cancelled: CancellationException) {
                        throw cancelled
                    } catch (_: Throwable) { null }
                } ?: return@launch
                if (status.ready || status.status !in DEAD_TRANSCODE_STATES) return@launch
            }
            if (generation != expectedGeneration || !playbackIntended) return@launch
            val still = mutableState.value as? PlaybackViewState.Ready ?: return@launch
            if (!still.buffering || still.rebuilding || still.source != current.source || activeLease != lease) return@launch
            beforeStallRecoveryCommit()
            commandGate.withLock {
                if (generation != expectedGeneration || !playbackIntended || stallRecoveryUsed) return@withLock
                val latest = mutableState.value as? PlaybackViewState.Ready ?: return@withLock
                if (!latest.buffering || latest.rebuilding || latest.source != current.source || activeLease != lease) return@withLock
                stallRecoveryUsed = true
                stallRecoveryCheck = null
                operation?.cancel()
                seekingForRebuild = false
                val nextGeneration = ++generation
                operation = scope.launch { openInternal(latest.request, latest.positionSeconds, nextGeneration) }
            }
        }
    }

    /** 以当前进度重开播放：清晰度、字幕烧录、多版本来源切换共用这一入口。
     *  支持在 Ready / Loading / Error 态下无缝换源并保留当前进度；同集换源保持定格帧重建、
     *  清理旧文件专属音轨与字幕 ID，避免闪屏重挂载或旧字幕拖慢新源起播。 */
    fun reopen(transform: (PlaybackRequest) -> PlaybackRequest) = commandGate.withLock { reopenLocked(transform = transform) }

    fun selectSource(file: VideoFileSummary) = commandGate.withLock {
        reopenLocked(file.sourceVersion) { it.copy(file = file.index) }
    }

    private fun reopenLocked(sourceVersion: String? = null, transform: (PlaybackRequest) -> PlaybackRequest) {
        val (baseRequest, preservedPosition, wasReady) = when (val current = mutableState.value) {
            is PlaybackViewState.Ready -> Triple(current.request, current.positionSeconds, true)
            is PlaybackViewState.Loading -> Triple(current.request, pendingReopenPositionSeconds ?: 0.0, false)
            is PlaybackViewState.Error -> {
                val req = current.request ?: return
                Triple(req, current.positionSeconds?.takeIf { it > 0.0 } ?: pendingReopenPositionSeconds ?: 0.0, false)
            }
            PlaybackViewState.Idle -> return
        }
        val transformed = transform(baseRequest)
        val sameEpisode = transformed.bangumiId == baseRequest.bangumiId &&
            transformed.episode == baseRequest.episode && transformed.episodeKind == baseRequest.episodeKind
        if (!sameEpisode) {
            // Source changes preserve the playhead. A different episode has its own
            // saved position, selected tracks and stream lease.
            openLocked(transformed.copy(subtitleId = null, subtitleUrl = null), playbackIntended)
            return
        }
        val selectedDifferentVersion = sourceVersion != null && sourceVersion != selectedMetadata?.second?.file?.sourceVersion
        val sourceFileChanged = transformed.file != baseRequest.file || selectedDifferentVersion
        if (sourceFileChanged) clearSourceSelection()
        if (sourceVersion != null) pendingSelection = transformed.mediaKey to sourceVersion
        val nextRequest = if (
            sourceFileChanged &&
            transformed.subtitleId == baseRequest.subtitleId &&
            transformed.subtitleUrl == baseRequest.subtitleUrl
        ) {
            transformed.copy(subtitleId = null, subtitleUrl = null)
        } else {
            transformed
        }
        stallRecoveryUsed = false
        stallWindow.reset()
        operation?.cancel()
        pendingReopenPositionSeconds = preservedPosition
        seekingForRebuild = sourceFileChanged && wasReady
        if (seekingForRebuild) {
            updateReady { it.copy(buffering = true, playing = false, rebuilding = true) }
        }
        val expectedGeneration = ++generation
        operation = scope.launch {
            try {
                openInternal(nextRequest, preservedPosition, expectedGeneration)
            } finally {
                if (expectedGeneration == generation) {
                    seekingForRebuild = false
                    pendingReopenPositionSeconds = null
                }
            }
        }
    }

    fun selectAudioTrack(options: PlaybackAudioOptions, streamIndex: Int?) = commandGate.withLock {
        val current = mutableState.value as? PlaybackViewState.Ready ?: return@withLock
        if (current.audioOptions !== options || generation != preparedGeneration) return@withLock
        val source = options.source ?: return@withLock
        audioPreference = if (streamIndex == null) null else {
            val track = options.tracks.singleOrNull { it.streamIndex == streamIndex } ?: return@withLock
            AudioTrackPreference(source, track, options.tracks)
        }
        if (options.selectedStreamIndex == streamIndex) return@withLock
        // Returning to Auto should let a compatible source use its legacy direct path again.
        if (streamIndex == null) activeProfileId = null
        reopenLocked { it }
    }

    fun close() = commandGate.withLock { closeLocked() }
    private fun closeLocked() {
        audioPreference = null
        clearSourceSelection()
        pendingReopenPositionSeconds = null
        playbackIntended = false
        // 立即掐掉连播回调：退出后任何迟到的 Ended 事件都不得再开下一集。
        onEpisodeEnded = null
        operation?.cancel()
        ++generation
        operation = scope.launch {
            cleanupActive(saveProgress = true, releasePlayer = true)
            mutableState.value = PlaybackViewState.Idle
        }
    }

    /**
     * 切出应用（后台）：保留 ExoPlayer 与转码租约——只暂停 + 存进度，
     * 转码心跳协程继续保活租约，回前台 play() 即可毫秒级续播。
     * 旧实现直接 close()（释放播放器+停租约+归 Idle），切回必须全量重开，耗时数秒。
     * 状态非 Ready（初始/失败/加载中）保持原 close 语义。
     */
    fun onBackground() = commandGate.withLock { onBackgroundLocked() }
    private fun onBackgroundLocked() {
        mutableForeground.value = false
        val current = mutableState.value as? PlaybackViewState.Ready
        if (current == null) {
            pausedInBackground = false
            close()
            return
        }
        // 只在「播放中→暂停」这个转移上记为后台暂停；已是暂停态(如用户手动暂停)
        // 时保持原标记不动——锁屏广播与 onStop 会连续触发两次, 幂等且不篡改意图。
        if (playbackIntended) pausedInBackground = true
        playbackIntended = false
        updateReady { it.copy(playing = false, buffering = false) }
        player.pause()
        scope.launch { runCatching { persistProgress() } }
    }

    /**
     * 回到前台：Ready 且暂停 → 立即续播（保活路径毫秒级；进程被杀重建则走既有自动重开）。
     * 同时并行校验转码租约：后台进程被系统冻结后心跳停摆，服务端 45s 即回收租约——
     * 旧会话只剩已编码分段，画面续播几秒到几分后会在编码前沿静默卡死/报错。
     * 校验发现租约已死时按当前位置静默重开（定格帧+转圈、自动续播），用户无需手动重载；
     * 租约健在或校验超时（网络抖动 ≠ 租约死亡）则不打扰，失败由播放器自身兜底。
     */
    fun onForeground() = commandGate.withLock { onForegroundLocked() }
    private fun onForegroundLocked() {
        mutableForeground.value = true
        val current = mutableState.value as? PlaybackViewState.Ready ?: return
        if (current.playing) return
        // 手动暂停（非后台/锁屏暂停）的回前台保持暂停，尊重用户意图。
        if (!pausedInBackground) return
        pausedInBackground = false
        resumePlaybackAfterForeground()
        val lease = activeLease
        if (!current.source.isHls || lease == null) return
        val expectedRequest = current.request
        val foregroundGeneration = generation
        scope.launch {
            var failure: String? = null
            val status = withTimeoutOrNull(FOREGROUND_LEASE_CHECK_MS) {
                try {
                    repository.heartbeat(TranscodeControl(lease.key, lease.clientId))
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (error: Throwable) {
                    failure = "${error::class.simpleName}: ${error.message}"
                    null
                }
            }
            val dead = status != null && !status.ready && status.status in DEAD_TRANSCODE_STATES
            println("[Perf] foreground lease check: status=${status?.status} ready=${status?.ready} dead=$dead failure=$failure")
            if (!dead) return@launch
            commandGate.withLock {
                val state = mutableState.value as? PlaybackViewState.Ready ?: return@withLock
                if (state.request != expectedRequest || generation != foregroundGeneration ||
                    activeLease != lease || !playbackIntended) return@withLock
                stallWindow.reset()
                operation?.cancel()
                seekingForRebuild = false
                val expectedGeneration = ++generation
                operation = scope.launch {
                    openInternal(state.request, state.positionSeconds, expectedGeneration)
                }
            }
        }
    }

    private fun resumePlaybackAfterForeground() {
        playbackIntended = true
        stallWindow.reset()
        updateReady { it.copy(playing = true, buffering = false) }
        player.play()
    }

    suspend fun handleUnauthorized() {
        commandGate.withLock {
            audioPreference = null
            clearSourceSelection()
            playbackIntended = false
            operation?.cancel()
            ++generation
        }
        withContext(NonCancellable) {
            cleanupActive(saveProgress = false, releasePlayer = true)
            mutableState.value = PlaybackViewState.Idle
        }
    }

    suspend fun shutdown() {
        commandGate.withLock {
            audioPreference = null
            clearSourceSelection()
            playbackIntended = false
            operation?.cancel()
            ++generation
        }
        withContext(NonCancellable) { cleanupActive(saveProgress = true, releasePlayer = true) }
        mutableState.value = PlaybackViewState.Idle
    }

    private suspend fun openInternal(
        requested: PlaybackRequest,
        forcedPosition: Double?,
        expectedGeneration: Long,
        forcedProfileId: String? = null,
        /** 设备直通失败后的强制转码重试：跳过直放分支。 */
        forceTranscode: Boolean = false,
        skipClientTranscode: Boolean = false,
    ) {
        var request = requested
        var newlyCreatedLease: Lease? = null
        var newlyCreatedLocal: ClientTranscodeAsset? = null
        var retryPosition = forcedPosition
        try {
            coroutineScope {
                val previousRequest = (mutableState.value as? PlaybackViewState.Ready)?.request
                val retainedProfile = activeProfileId.takeIf {
                    previousRequest?.mediaKey == request.mediaKey &&
                        previousRequest.qualityHeight == request.qualityHeight &&
                        previousRequest.originalQuality == request.originalQuality
                }
                val startAt = nowMillis()
                if (!forceTranscode) directOverrideRetryUsed = false
                cleanupActive(saveProgress = true, releasePlayer = false)
                ensureCurrent(expectedGeneration)
                if (!seekingForRebuild) {
                    mutableState.value = PlaybackViewState.Loading(request, "正在读取媒体信息…")
                }
                // 媒体信息与观看进度并行预取：恢复位置依赖 duration 但请求本身独立，
                // 串行会多一整个网络往返（远程场景数百毫秒）。
                val sourceIdentity = requested.mediaKey
                val (boundMetadata, explicitVersion) = commandGate.withLock {
                    ensureCurrent(expectedGeneration)
                    selectedMetadata?.takeIf { it.first == sourceIdentity }?.second to
                        pendingSelection?.takeIf { it.first == sourceIdentity }?.second
                }
                val metaDeferred = async {
                    when {
                        boundMetadata != null -> boundMetadata
                        explicitVersion != null -> checkSelectedSource(explicitVersion) {
                            repository.selectedVideoMeta(requested.bangumiId, requested.episode, requested.file, explicitVersion, requested.episodeKind)
                        }
                        else -> repository.videoMeta(requested.bangumiId, requested.episode, requested.file, requested.episodeKind)
                    }
                }
                val progressDeferred = if (forcedPosition == null) {
                    async { try { repository.progress() } catch (e: CancellationException) { throw e } catch (_: Throwable) { null } }
                } else null
                // 默认字幕并行解析：open 尚未带字幕选择时（详情页进入/换集/连播的常态），
                // 与 meta 同时取字幕列表并把默认轨的 VTT 直接附在首次 prepare 上——
                // 消除「先无字幕起播→列表到达→reopen 重建」的双重加载（E83 实测每 3.3s
                // 循环一次的 reopen 风暴即该路径与 Loading 态 effect 重启共振的产物）。
                val subtitleDeferred = if (request.subtitleId == null && request.subtitleUrl == null) {
                    async { resolveDefaultSubtitleUrl(requested, explicitVersion ?: boundMetadata?.file?.sourceVersion) }
                } else {
                    null
                }
                val meta = metaDeferred.await()
                if (explicitVersion != null) {
                    if (meta.file.sourceVersion != explicitVersion) throw SelectedSourceUnavailable()
                    request = requested.copy(file = meta.file.index)
                }
                commandGate.withLock {
                    ensureCurrent(expectedGeneration)
                    val resolvedIdentity = request.mediaKey
                    selectedMetadata = meta.takeIf { it.file.sourceVersion != null }?.let { resolvedIdentity to it }
                    pendingSelection = explicitVersion?.let { resolvedIdentity to it }
                }
                val audioOptions = playbackAudioOptions(request, meta.file, audioPreference)
                val audioStream = audioOptions.selectedStreamIndex
                println("[Perf] open: meta done +${nowMillis() - startAt}ms")
                val duration = (meta.duration.takeIf { it > 0 } ?: meta.file.duration).coerceAtLeast(0.0)
                val resume = forcedPosition?.let { pos ->
                    val safePos = if (pos.isFinite()) pos.coerceAtLeast(0.0) else 0.0
                    if (duration > 1.0) safePos.coerceAtMost(duration - 1.0) else safePos
                } ?: progressDeferred?.await()?.mediaItems?.values?.firstOrNull {
                    it.bangumiId == request.bangumiId && it.episode == request.episode &&
                        it.episodeKind == request.episodeKind && it.file == request.file
                }?.let { resumePosition(it, duration) } ?: 0.0
                retryPosition = resume
                // 烧录字幕必须走转码；直接播放仅在无字幕需求且源兼容时使用。
                // 省流量模式：即使源兼容也走最低档转码（直传不受流量约束）。
                // 自动模式保持直传优先，由吞吐/缓冲证据决定降档。
                val original = request.originalQuality || playbackMode == PlaybackMode.ORIGINAL
                val saverTier = if (!original && playbackMode == PlaybackMode.DATA_SAVER) {
                    PlaybackPolicy.initialProfileId(PlaybackMode.DATA_SAVER, PlaybackPolicy.ladderForSource(meta.file.height))
                } else {
                    null
                }
                // 设备直通：服务端 compatibility_required 按浏览器给出（HEVC/10bit 一律
                // 转码），安卓硬解普遍可用——能力判定通过时直放原片（原画+零转码等待）。
                val directOverride = audioStream == null && !forceTranscode && meta.file.compatibilityRequired &&
                    canDirectPlayFile?.invoke(meta.file) == true
                lastOpenUsedDirectOverride = directOverride
                directOverrideFile = if (directOverride) meta.file else null
                val subtitleDeadline = nowMillis() + DEFAULT_SUBTITLE_WAIT_MS
                val sourceDeferred = async {
                    fun originalUrl(): String {
                        val url = repository.directVideoUrl(request.bangumiId, request.episode, request.file, request.episodeKind)
                        return repository.absoluteUrl(withSourceVersion(url, meta.file.sourceVersion))
                    }

                    val useDirect = (!meta.file.compatibilityRequired || directOverride) &&
                        request.subtitleId == null && saverTier == null && request.qualityHeight == null &&
                        audioStream == null && !forceTranscode && retainedProfile == null && forcedProfileId == null
                    if (useDirect) {
                        activeProfileId = null
                        PlaybackSource(
                            url = originalUrl(),
                            sourceStartSeconds = 0.0,
                            durationSeconds = duration,
                            isHls = false,
                            subtitleUrl = null,
                        )
                    } else {
                        val localPlatform = player as? ClientTranscodePlatform
                        if (localPlatform != null && original && !skipClientTranscode && request.qualityHeight == null &&
                            request.subtitleId == null && audioStream == null && duration.isFinite() && duration > 0) {
                            newlyCreatedLocal = try {
                                if (withTimeoutOrNull(1500) { clientTranscodeAllowed() } == true) {
                                    localPlatform.openClientTranscode(
                                        originalUrl(),
                                        meta.file, duration, resume,
                                    )
                                } else null
                            } catch (cancelled: CancellationException) {
                                throw cancelled
                            } catch (_: Exception) {
                                null
                            }
                            newlyCreatedLocal?.let {
                                activeProfileId = null
                                return@async PlaybackSource(it.url, 0.0, duration, isHls = true)
                            }
                        }
                        if (!seekingForRebuild) {
                            mutableState.value = PlaybackViewState.Loading(request, "正在准备兼容播放…")
                        }
                        val clientId = clientId(expectedGeneration)
                        // 档位选择：用户锁定清晰度 > 显式档位 > 省流量最低档 >
                        // 自动模式保守起步；原画/手动走原 quality_height 路径。
                        val ladder = PlaybackPolicy.ladderForSource(meta.file.height)
                        currentLadder = ladder
                        val profileId = when {
                            request.qualityHeight != null || original -> null
                            forcedProfileId != null -> forcedProfileId
                            retainedProfile != null -> retainedProfile
                            playbackMode == PlaybackMode.DATA_SAVER ->
                                PlaybackPolicy.initialProfileId(PlaybackMode.DATA_SAVER, ladder)
                            playbackMode == PlaybackMode.AUTO ->
                                PlaybackPolicy.initialProfileId(PlaybackMode.AUTO, ladder)
                            else -> null
                        }
                        activeProfileId = profileId
                        val start = TranscodeStart(
                            bangumiId = request.bangumiId,
                            episode = request.episode,
                            episodeKind = request.episodeKind,
                            file = request.file,
                            qualityHeight = request.qualityHeight
                                ?: meta.file.height.takeIf { original }
                                ?: meta.file.qualityOptions.firstOrNull()?.height
                                ?: meta.file.height,
                            profileId = profileId,
                            startTime = resume,
                            subtitleId = request.subtitleId,
                            clientId = clientId,
                            audioStream = audioStream,
                            sourceVersion = meta.file.sourceVersion,
                        )
                        var status = checkSelectedSource(start.sourceVersion) { repository.startTranscode(start) }
                        encodedUntilSeconds = status.transcodedUntil
                        newlyCreatedLease = Lease(status.key, clientId)
                        var attempt = 0
                        // 轮询次数不是墙钟时间：给恢复一个明确截止。
                        val deadline = nowMillis() + TRANSCODE_DEADLINE_MS
                        while (!status.ready && status.status !in TERMINAL_TRANSCODE_STATES && attempt < MAX_TRANSCODE_POLLS) {
                            if (nowMillis() >= deadline) break
                            ensureCurrent(expectedGeneration)
                            delayProvider.delayMillis(if (status.status == "queued") 1_200 else 300)
                            ensureCurrent(expectedGeneration)
                            status = if (status.status == "queued" || attempt % 3 == 2) {
                                checkSelectedSource(start.sourceVersion) { repository.startTranscode(start) }
                            } else {
                                repository.transcodeStatus(status.key, clientId)
                            }
                            encodedUntilSeconds = status.transcodedUntil
                            attempt += 1
                        }
                        if (!status.ready || status.playlistUrl.isNullOrBlank()) {
                            throw app.aniplayer.shared.model.AniPlayerException.Playback(
                                if (status.status in TERMINAL_TRANSCODE_STATES) "兼容播放准备失败，请稍后重试" else "兼容播放准备超时，请稍后重试",
                            )
                        }
                        if (audioStream != null && status.source?.audioStream != audioStream) {
                            throw app.aniplayer.shared.model.AniPlayerException.Playback("兼容播放未能选中指定音轨，请重试")
                        }
                        val actualStart = status.source?.startTime ?: resume
                        val actualDuration = status.source?.duration ?: status.duration ?: duration
                        val playlistUrl = repository.absoluteUrl(status.playlistUrl)
                        PlaybackSource(
                            url = playlistUrl,
                            sourceStartSeconds = actualStart,
                            durationSeconds = actualDuration,
                            isHls = true,
                            subtitleUrl = null,
                        )
                    }
                } // source preparation overlaps subtitle discovery
                // Keep discovery alive throughout concurrent HLS preparation; do not cancel
                // a subtitle that can finish before a slow source. After source readiness,
                // only the unspent subtitle budget may delay prepare.
                val preparedSource = sourceDeferred.await()
                // 字幕解析限时等待：慢字幕目录不得拖慢起播；超时按无字幕起播，
                // UI 侧列表到达后仍会走和解逻辑（必要时一次性补挂）。
                val resolvedSubtitleUrl = subtitleDeferred?.let {
                    if (it.isCompleted) it.await() else {
                        withTimeoutOrNull((subtitleDeadline - nowMillis()).coerceAtLeast(0)) { it.await() }
                    }
                }
                // 超时后取消挂起的字幕请求：避免遗留协程与迟到的列表解析。
                if (resolvedSubtitleUrl == null) subtitleDeferred?.cancel()
                if (resolvedSubtitleUrl != null) {
                    println("[Perf] open: default subtitle resolved +${nowMillis() - startAt}ms")
                }
                val effectiveRequest = if (resolvedSubtitleUrl != null) request.copy(subtitleUrl = resolvedSubtitleUrl) else request
                println("[Perf] open: resume done +${nowMillis() - startAt}ms (resume=$resume)")
                ensureCurrent(expectedGeneration)

                ensureCurrent(expectedGeneration)
                activeLease = newlyCreatedLease
                newlyCreatedLease = null
                activeLocal = newlyCreatedLocal
                newlyCreatedLocal = null
                val source = preparedSource.copy(subtitleUrl = effectiveRequest.subtitleUrl?.let {
                    repository.absoluteUrl(subtitleUrlForSource(it, preparedSource.sourceStartSeconds, repository.absoluteUrl("/api/subtitles/vtt")))
                })
                ensureCurrent(expectedGeneration)
                println("[Perf] open: prepare start +${nowMillis() - startAt}ms (direct=${!source.isHls}, override=$directOverride)")
                commandGate.withLock {
                    ensureCurrent(expectedGeneration)
                    bufferedAheadSeconds = 0.0
                    lastBandwidthSampleAt = null
                    nativePreparation = NativePreparation(expectedGeneration, request, resume)
                    preparedGeneration = expectedGeneration
                }
                player.prepare(source, resume)
                commandGate.withLock {
                    ensureCurrent(expectedGeneration)
                    player.setVolume(volume)
                    player.setMuted(muted)
                    player.setPlaybackRate(speed)
                    hasPlayed = playbackIntended
                    readyAtMillis = nowMillis()
                    mutableState.value = PlaybackViewState.Ready(
                        request = effectiveRequest,
                        source = source,
                        positionSeconds = resume,
                        durationSeconds = source.durationSeconds,
                        playing = playbackIntended,
                        buffering = false,
                        volume = volume,
                        muted = muted,
                        playbackRate = speed,
                        audioOptions = audioOptions,
                    )
                    if (playbackIntended) player.play() else player.pause()
                    startMaintenanceJobs()
                }
            }
        } catch (cancelled: CancellationException) {
            withContext(NonCancellable) { newlyCreatedLease?.let { stopLease(it) } }
            newlyCreatedLocal?.close()
            throw cancelled
        } catch (error: Throwable) {
            newlyCreatedLocal?.close()
            newlyCreatedLease?.let { stopLease(it) }
            if (expectedGeneration == generation) {
                cleanupActive(saveProgress = false, releasePlayer = false, expectedGeneration = expectedGeneration)
                commandGate.withLock {
                    if (generation == expectedGeneration) {
                        val sourceUnavailable = error is SelectedSourceUnavailable
                        mutableState.value = PlaybackViewState.Error(
                            request, if (sourceUnavailable) SOURCE_RESELECT_MESSAGE else error.userFacingMessage(),
                            retryPosition, canRetry = !sourceUnavailable,
                        )
                    }
                }
            }
        }
    }

    /**
     * 默认软字幕的 VTT 绝对地址：取字幕列表→纯函数选轨（简中→泛中文→繁中→其他，
     * 含内嵌 ASS 的 VTT 转换）→按用户显示偏好构造服务端 VTT 地址。
     * 任何一步失败都返回 null（不阻塞起播，UI 侧稍后和解）。
     */
    private suspend fun resolveDefaultSubtitleUrl(request: PlaybackRequest, sourceVersion: String?): String? {
        val payload = try {
            if (sourceVersion != null) repository.selectedSubtitles(request.bangumiId, request.episode, request.file, sourceVersion, request.episodeKind)
            else repository.subtitles(request.bangumiId, request.episode, request.file, request.episodeKind)
        } catch (e: CancellationException) { throw e } catch (_: Throwable) { return null }
        val item = defaultSoftSubtitle(payload.subtitles, subtitleLanguagePref()) ?: return null
        val display = subtitleDisplayPrefs()
        // 保持相对地址：request.subtitleUrl 的既有契约是相对路径，由 prepare
        // 分支统一 absoluteUrl（双绝对化会破坏 host 校验）。
        val url = repository.subtitleVttUrl(
            bangumiId = request.bangumiId,
            episode = request.episode,
            file = request.file,
            episodeKind = request.episodeKind,
            subtitleId = item.id,
            offset = display.offsetSeconds,
            sourceStartTime = 0.0,
            line = display.linePercent,
            size = display.sizePercent,
        )
        return withSourceVersion(url, sourceVersion)
    }

    private fun withSourceVersion(url: String, sourceVersion: String?): String {
        if (sourceVersion == null) return url
        val separator = if ('?' in url) "&" else "?"
        return "$url${separator}source_version=${sourceVersion.encodeURLParameter()}"
    }

    /**
     * 缓冲事件驱动的保守降档：30 秒窗口内两次缓冲即降一档，30 秒冷却，
     * 网络回稳后由 [maybeUpgradeOnHealthyBuffer] 逐级回升。仅对 HLS 转码生效；
     * 直传源在自动模式下保持原样。
     */
    private fun maybeDowngradeOnStall() = commandGate.withLock { maybeDowngradeOnStallLocked() }
    private fun maybeDowngradeOnStallLocked() {
        val current = mutableState.value as? PlaybackViewState.Ready ?: return
        if (!current.source.isHls || current.request.originalQuality || activeLocal != null || currentLadder.isEmpty()) return
        if (current.request.qualityHeight != null) {
            // 用户锁定了清晰度：openInternal 里 qualityHeight 优先级高于 profileId，
            // “降档重建”只会以同一画质重启转码会话，且重建后 activeProfileId 归 null、
            // 冷却期过后再次触发——弱网下变成无限重启循环。锁定档位时禁用降档。
            return
        }
        if (current.rebuilding) {
            // seek 重建中(Ready.rebuilding): 事件协程可能仍读到过期的
            // seekingForRebuild=false, 此处以状态机 rebuilding 为准禁降档,
            // 否则降档会以 seek 前旧位重启会话、回滚用户进度(2026-11-30 审查)。
            return
        }
        if (activeProfileId == null) {
            // 直传/未选档的任务先落一个可降的起点（自动模式保守档）。
            if (playbackMode != PlaybackMode.AUTO) return
            activeProfileId = PlaybackPolicy.initialProfileId(PlaybackMode.AUTO, currentLadder)
                ?: return
        }
        val now = nowMillis()
        val decision = decideDowngrade(
            DowngradeInput(
                currentProfileId = activeProfileId,
                ladder = currentLadder,
                throughputKbps = throughputEstimator.kbps(),
                bufferedAheadSeconds = bufferedAheadSeconds,
                fragDownloadSeconds = null,
                fragMediaSeconds = null,
                recentStalls = stallWindow.record(),
                playbackRate = speed.toDouble(),
                cooldownActive = now - lastProfileSwitchAtMs < PlaybackPolicy.DOWNGRADE_COOLDOWN_MS,
            ),
        )
        val targetId = decision.targetId ?: return
        activeProfileId = targetId
        lastProfileSwitchAtMs = now
        stallWindow.reset()
        operation?.cancel()
        seekingForRebuild = false
        val expectedGeneration = ++generation
        operation = scope.launch {
            // forcedProfileId 必须传递目标档位：否则 openInternal 会按
            // 模式重新计算（如 AUTO→p480），降档重建退化为同档重启。
            openInternal(current.request, current.positionSeconds, expectedGeneration, targetId)
        }
    }

    /**
     * 健康缓冲驱动的自动升档：弱网降档后网络回稳时逐级回升（与 Web 端释放
     * 降档语义对齐）。仅 AUTO 模式 + 转码源 + 未锁定清晰度；要求缓冲充分、
     * 滚动窗口内零卡顿、吞吐足以支撑目标档位，且距上次档位切换已过冷却。
     * 由 BufferedAhead 事件驱动（缓冲增长期间约 250ms 一次，纯函数判定，廉价）。
     */
    private fun maybeUpgradeOnHealthyBuffer() = commandGate.withLock { maybeUpgradeOnHealthyBufferLocked() }
    private fun maybeUpgradeOnHealthyBufferLocked() {
        val current = mutableState.value as? PlaybackViewState.Ready ?: return
        if (!current.source.isHls || current.request.originalQuality || activeLocal != null || currentLadder.isEmpty()) return
        if (current.request.qualityHeight != null) return
        if (playbackMode != PlaybackMode.AUTO || activeProfileId == null) return
        // 缓冲未满 / 重建中 / 拖动重建 / 已暂停时不评估：升档重开只在这些
        // 状态里放大干扰，且 playbackIntended=false 时重建完也不会自动续播。
        if (current.buffering || current.rebuilding || seekingForRebuild || !playbackIntended) return
        val now = nowMillis()
        val sampledAt = lastBandwidthSampleAt ?: return
        if (now - sampledAt !in 0..PlaybackPolicy.UPGRADE_BANDWIDTH_MAX_AGE_MS) return
        val decision = decideUpgrade(
            UpgradeInput(
                currentProfileId = activeProfileId,
                ladder = currentLadder,
                throughputKbps = throughputEstimator.kbps(),
                bufferedAheadSeconds = bufferedAheadSeconds,
                recentStalls = stallWindow.count(),
                playbackRate = speed.toDouble(),
                cooldownActive = now - lastProfileSwitchAtMs < PlaybackPolicy.UPGRADE_SWITCH_COOLDOWN_MS,
            ),
        )
        val targetId = decision.targetId ?: return
        activeProfileId = targetId
        lastProfileSwitchAtMs = now
        operation?.cancel()
        seekingForRebuild = false
        val expectedGeneration = ++generation
        operation = scope.launch {
            // 与降档同款：必须显式传目标档位，否则重建会按模式重算档位。
            openInternal(current.request, current.positionSeconds, expectedGeneration, targetId)
        }
    }

    private fun startMaintenanceJobs() {
        heartbeat?.cancel()
        progressWriter?.cancel()
        activeLease?.let { lease ->
            heartbeat = scope.launch {
                while (true) {
                    delayProvider.delayMillis(HEARTBEAT_INTERVAL_MILLIS)
                    runCatching {
                        repository.heartbeat(TranscodeControl(lease.key, lease.clientId))
                            .also { encodedUntilSeconds = it.transcodedUntil }
                    }
                }
            }
        }
        progressWriter = scope.launch {
            while (true) {
                delayProvider.delayMillis(PROGRESS_INTERVAL_MILLIS)
                val current = mutableState.value as? PlaybackViewState.Ready ?: continue
                // 暂停且同一集位置没变（<1s）时服务端已有相同进度：跳过本次周期写入。
                // 暂停瞬间/后台/关闭路径仍会各写一次，进度不会丢。
                if (!current.playing &&
                    lastPersistedMedia == current.request.mediaKey &&
                    kotlin.math.abs(current.positionSeconds - lastPersistedPosition) < 1.0
                ) {
                    continue
                }
                persistProgress()
            }
        }
    }

    private suspend fun handlePlayerEvent(event: PlatformPlayerEvent, sourceGeneration: Long) {
        when (event) {
            is PlatformPlayerEvent.Position -> updateReady { current ->
                val absolutePosition = current.source.sourceStartSeconds + event.positionSeconds.coerceAtLeast(0.0)
                val duration = current.durationSeconds.takeIf { it > 0 } ?: event.durationSeconds
                current.copy(
                    positionSeconds = absolutePosition.coerceAtMost(duration),
                    durationSeconds = duration,
                    bufferedSeconds = (absolutePosition + bufferedAheadSeconds).coerceAtMost(duration),
                )
            }
            is PlatformPlayerEvent.Playing -> {
                hasPlayed = hasPlayed || event.playing
                updateReady { it.copy(playing = event.playing) }
            }
            is PlatformPlayerEvent.Buffering -> {
                updateReady { it.copy(buffering = event.buffering) }
                val inStartupGrace = readyAtMillis > 0 && nowMillis() - readyAtMillis < startupStallGraceMs
                if (event.buffering && !seekingForRebuild && !inStartupGrace && !holdFastForwardActive) maybeDowngradeOnStall()
            }
            is PlatformPlayerEvent.Bandwidth -> commandGate.withLock {
                if (event.bytesPerSecond.isFinite() && event.bytesPerSecond > 0) {
                    throughputEstimator.sampleBytesPerSecond(event.bytesPerSecond)
                    lastBandwidthSampleAt = nowMillis()
                    maybeUpgradeOnHealthyBufferLocked()
                }
            }
            is PlatformPlayerEvent.BufferedAhead -> {
                bufferedAheadSeconds = event.seconds.coerceAtLeast(0.0)
                updateReady { current ->
                    val duration = current.durationSeconds
                    current.copy(
                        bufferedSeconds = (current.positionSeconds + bufferedAheadSeconds)
                            .coerceIn(current.positionSeconds, duration.takeIf { it > 0 } ?: Double.MAX_VALUE),
                    )
                }
                // 缓冲健康时评估升档（弱网降档的恢复路径）。
                maybeUpgradeOnHealthyBuffer()
            }
            PlatformPlayerEvent.SourceChanged -> recoverChangedSource(sourceGeneration)
            is PlatformPlayerEvent.Failed -> {
                val current = mutableState.value as? PlaybackViewState.Ready
                // 设备直通失败兜底：能力判定说能解但实际解码失败（罕见机型/奇异流），
                // 以同位置强制转码重开一次；仅重试一次，避免失败循环。
                val original = current?.request?.originalQuality == true || playbackMode == PlaybackMode.ORIGINAL
                val retryDirect = current?.source?.isHls == false && !directOverrideRetryUsed &&
                    (lastOpenUsedDirectOverride || (original && event.compatibilityFailure))
                if (current != null && (activeLocal != null || retryDirect)) {
                    directOverrideRetryUsed = true
                    val localFailed = activeLocal != null
                    if (!localFailed) directOverrideFile?.let { onDirectPlayFailure?.invoke(it) }
                    val request = current.request
                    val position = current.positionSeconds
                    val failedGeneration = generation
                    cleanupActive(saveProgress = true, releasePlayer = false, expectedGeneration = failedGeneration)
                    commandGate.withLock {
                        if (generation != failedGeneration) return@withLock
                        operation?.cancel()
                        seekingForRebuild = false
                        val expectedGeneration = ++generation
                        operation = scope.launch {
                            openInternal(request, position, expectedGeneration, forceTranscode = true, skipClientTranscode = localFailed)
                        }
                    }
                    return
                }
                cleanupActive(saveProgress = true, releasePlayer = false, expectedGeneration = sourceGeneration)
                commandGate.withLock {
                    if (generation == sourceGeneration && mutableState.value !is PlaybackViewState.Error) {
                        val preparation = nativePreparation?.takeIf { it.generation == sourceGeneration }
                        mutableState.value = PlaybackViewState.Error(
                            current?.request ?: preparation?.request, event.message,
                            current?.positionSeconds ?: preparation?.position,
                        )
                    }
                }
            }
            PlatformPlayerEvent.Unauthorized -> {
                handleUnauthorized()
                onSessionExpired()
            }
            PlatformPlayerEvent.Ended -> {
                val current = mutableState.value as? PlaybackViewState.Ready ?: return
                if (current.rebuilding) return
                playbackIntended = false
                updateReady { it.copy(positionSeconds = it.durationSeconds, playing = false) }
                // 退出/关闭后排队的迟到事件不得再触发连播（会话已关时状态非 Ready）。
                if (mutableState.value is PlaybackViewState.Ready) {
                    persistProgress()
                    onEpisodeEnded?.invoke()
                }
            }
        }
    }

    private data class CleanupSnapshot(val lease: Lease?, val local: ClientTranscodeAsset?)

    private suspend fun cleanupActive(
        saveProgress: Boolean,
        releasePlayer: Boolean,
        expectedGeneration: Long? = null,
    ) {
        // Failure recovery can outlive a user's new open while saving progress.
        // Capture its lease before suspension and recheck ownership before every
        // subsequent mutation. Never hold the command gate across network I/O.
        val snapshot = commandGate.withLock {
            if (expectedGeneration != null && generation != expectedGeneration) return@withLock null
            stallRecoveryCheck?.cancel()
            stallRecoveryCheck = null
            heartbeat?.cancel()
            progressWriter?.cancel()
            heartbeat = null
            progressWriter = null
            // Exit stops sound immediately; replacement keeps the old source
            // until progress/lease cleanup completes.
            if (releasePlayer) player.pause()
            CleanupSnapshot(activeLease, activeLocal)
        } ?: return
        val lease = snapshot.lease
        if (saveProgress) persistProgress()
        if (expectedGeneration != null && generation != expectedGeneration) return
        lease?.let { stopLease(it) }
        commandGate.withLock {
            if (expectedGeneration != null && generation != expectedGeneration) return@withLock
            if (activeLease == lease) activeLease = null
            if (releasePlayer) player.release() else player.pause()
            if (activeLocal === snapshot.local) {
                activeLocal = null
                snapshot.local?.close()
            }
            hasPlayed = false
        }
    }

    private suspend fun persistProgress() {
        val current = mutableState.value as? PlaybackViewState.Ready ?: return
        if (!hasPlayed && current.positionSeconds <= 0) return
        runCatching {
            repository.saveProgress(
                WatchProgressUpdate(
                    bangumiId = current.request.bangumiId,
                    episode = current.request.episode,
                    episodeKind = current.request.episodeKind,
                    revision = platformEpochMillis(),
                    file = current.request.file,
                    position = current.positionSeconds.coerceAtLeast(0.0),
                    duration = current.durationSeconds.coerceAtLeast(0.0),
                ),
            )
        }.onSuccess {
            lastPersistedPosition = current.positionSeconds
            lastPersistedMedia = current.request.mediaKey
        }
    }

    private suspend fun stopLease(lease: Lease) {
        if (lease.key.isBlank()) return
        runCatching { repository.stopTranscode(TranscodeControl(lease.key, lease.clientId)) }
    }

    private fun updateReady(transform: (PlaybackViewState.Ready) -> PlaybackViewState.Ready) {
        val current = mutableState.value as? PlaybackViewState.Ready ?: return
        mutableState.value = transform(current)
    }

    private fun ensureCurrent(expectedGeneration: Long) {
        if (expectedGeneration != generation) throw CancellationException("stale playback request")
    }

    private fun clientId(value: Long): String = "aniplayer-mobile-${platformEpochMillis()}-$value"

    private data class Lease(val key: String, val clientId: String)

    private data class NativePreparation(val generation: Long, val request: PlaybackRequest, val position: Double)

    private fun refreshBoundSelection(request: PlaybackRequest): Boolean {
        val identity = request.mediaKey
        val version = pendingSelection?.takeIf { it.first == identity }?.second
            ?: selectedMetadata?.takeIf { it.first == identity }?.second?.file?.sourceVersion
            ?: return false
        pendingSelection = identity to version
        selectedMetadata = null
        return true
    }

    private suspend fun recoverChangedSource(sourceGeneration: Long) {
        val failedGeneration = commandGate.withLock {
            if (generation != sourceGeneration) return@withLock null
            val prepared = nativePreparation?.takeIf { it.generation == sourceGeneration } ?: return@withLock null
            val current = mutableState.value
            if (current is PlaybackViewState.Error && !current.canRetry) return@withLock null
            val position = (current as? PlaybackViewState.Ready)?.takeUnless { it.rebuilding }?.positionSeconds
                ?: prepared.position
            val canRevalidate = refreshBoundSelection(prepared.request)
            operation?.cancel()
            seekingForRebuild = false
            pendingReopenPositionSeconds = null
            val nextGeneration = ++generation
            if (canRevalidate && !sourceConflictRetried) {
                sourceConflictRetried = true
                // Stop writing progress for the old numeric index before refreshing it.
                mutableState.value = PlaybackViewState.Loading(prepared.request, "正在核对当前片源…")
                operation = scope.launch { openInternal(prepared.request, position, nextGeneration) }
                null
            } else {
                mutableState.value = PlaybackViewState.Error(
                    prepared.request,
                    if (canRevalidate) "片源暂时无法继续读取，请从当前进度重试" else SOURCE_RESELECT_MESSAGE,
                    position, canRetry = canRevalidate,
                )
                nextGeneration
            }
        }
        if (failedGeneration != null) {
            cleanupActive(saveProgress = false, releasePlayer = false, expectedGeneration = failedGeneration)
        }
    }

    private suspend fun <T> checkSelectedSource(version: String?, request: suspend () -> T): T {
        try {
            return request()
        } catch (failure: AniPlayerException.Http) {
            if (version != null && failure.status == 409) throw SelectedSourceUnavailable()
            throw failure
        }
    }

    private class SelectedSourceUnavailable : Exception()

    private fun clearSourceSelection() {
        selectedMetadata = null
        pendingSelection = null
        nativePreparation = null
        sourceConflictRetried = false
    }

    companion object {
        private const val SOURCE_RESELECT_MESSAGE = "片源已变化，请返回选集重新选择播放文件"

        /** open 时等待默认字幕解析的预算：超时按无字幕起播（UI 稍后和解补挂）。 */
        const val DEFAULT_SUBTITLE_WAIT_MS = 1_500L

        /** 起播宽限：Ready 后该窗口内的缓冲不进卡顿窗口（首帧前慢≠网络卡顿）。 */
        const val STARTUP_STALL_GRACE_MS = 10_000L

        /** 回前台租约校验预算：与续播并行、不阻塞恢复；超时按「未知」处理。 */
        const val FOREGROUND_LEASE_CHECK_MS = 1_500L

        /** 租约已死的心跳特征：被回收（idle）/失败/停止中的转码不可能继续供流。 */
        private val DEAD_TRANSCODE_STATES = setOf("idle", "failed", "stopped", "stopping")
        const val HEARTBEAT_INTERVAL_MILLIS = 8_000L
        const val PROGRESS_INTERVAL_MILLIS = 15_000L
        const val MAX_TRANSCODE_POLLS = 180

        /** 转码准备的墙钟截止：轮询次数之外必须有明确 deadline。 */
        const val TRANSCODE_DEADLINE_MS = 90_000L
        private val TERMINAL_TRANSCODE_STATES = setOf("failed", "stopped", "stopping")

        fun resumePosition(progress: WatchProgress, mediaDuration: Double): Double {
            val duration = mediaDuration.takeIf { it > 0 } ?: progress.duration
            // 「接近结尾归零」：余量取 min(90s, 片长 20%)。直接用 duration-90 会让
            // 片长 ≤90s 的内容余量为负——任何进度都判成接近结尾、永远从 0 起播。
            val nearEndMargin = kotlin.math.min(90.0, duration * 0.2)
            if (progress.completed || (duration > 0 && progress.position >= duration - nearEndMargin)) return 0.0
            return progress.position.coerceIn(0.0, duration.takeIf { it > 0 } ?: Double.MAX_VALUE)
        }
    }
}
