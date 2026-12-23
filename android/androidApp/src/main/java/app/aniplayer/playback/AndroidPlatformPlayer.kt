package app.aniplayer.playback

import android.content.Context
import androidx.annotation.OptIn
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.HttpDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.playback.PlatformPlayer
import app.aniplayer.shared.playback.ClientTranscodePlatform
import app.aniplayer.shared.playback.PlatformPlayerEvent
import app.aniplayer.shared.playback.isPlaybackSourceConflict
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.CookieJar
import okhttp3.OkHttpClient
import kotlin.math.abs

@OptIn(UnstableApi::class)
class AndroidPlatformPlayer(context: Context, private val cookieJar: CookieJar) : PlatformPlayer, ClientTranscodePlatform {
    private val appContext = context.applicationContext
    // ExoPlayer only tolerates access on its application looper (main); the shared
    // coordinator runs on Dispatchers.Default, so every command marshals to Main.
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var eventListener: ((PlatformPlayerEvent) -> Unit)? = null
    private var exoPlayer: ExoPlayer? = null
    private var positionTicker: Job? = null
    private var pendingVolume = 1f
    private var pendingMuted = false
    private val sharedHttpClient by lazy {
        OkHttpClient.Builder().cookieJar(cookieJar).addInterceptor { chain ->
            chain.proceed(chain.request()).also { response ->
                if (response.code == 401) eventListener?.invoke(PlatformPlayerEvent.Unauthorized)
            }
        }.build()
    }
    private val clientTranscoder by lazy {
        AndroidClientTranscoder(appContext, sharedHttpClient)
    }

    override suspend fun openClientTranscode(
        sourceUrl: String, file: app.aniplayer.shared.model.VideoFile, durationSeconds: Double, resumeSeconds: Double,
    ) = clientTranscoder.openClientTranscode(sourceUrl, file, durationSeconds, resumeSeconds)

    fun currentPlayer(): ExoPlayer? = exoPlayer

    private val frameHold = AndroidPlaybackFrameHold()
    val heldPicture = frameHold.held
    val hasPicture = frameHold.hasPicture
    private var mediaRevision = 0L

    // 视频表面：用 TextureView 以支持重开加载时抓取最后一帧定格（SurfaceView 无法读取像素）。
    private var videoTextureView: android.view.TextureView? = null

    fun attachVideoTextureView(view: android.view.TextureView?) {
        if (videoTextureView === view) return
        videoTextureView = view
        frameHold.attach(view)
        exoPlayer?.let { it.setVideoTextureView(view) }
    }

    // 字幕渲染面：TextureView 切换（d386567）移除了旧 PlayerView 内置的 SubtitleView 后，
    // 软字幕 cue 解码出来没有任何消费端。这里由平台层持有视图，Compose 侧只负责挂载布局。
    // 仅在主线程访问：onCues 走 ExoPlayer 应用线程，Compose 工厂/prepare 也在主线程。
    private var subtitleView: android.view.View? = null
    private var latestCues: List<androidx.media3.common.text.Cue> = emptyList()
    private var firstCuesAtMs: Long = 0L
    private var subtitleStyleConfig: app.aniplayer.subtitle.SubtitleStyleConfig =
        app.aniplayer.subtitle.SubtitleStyleConfig()

    /**
     * 构造字幕视图（media3 SubtitleView），应用自定义字体、描边样式、比例字号与特殊字幕排版。
     * 返回 View 以免 media3 类型漏进 Compose 层。
     */
    fun newSubtitleView(context: Context): android.view.View {
        val view = androidx.media3.ui.SubtitleView(context)
        subtitleView = view
        view.addOnLayoutChangeListener { v, left, _, right, _, oldLeft, _, oldRight, _ ->
            val width = right - left
            if (width != oldRight - oldLeft) {
                v.translationX = width * (subtitleStyleConfig.offsetX.coerceIn(-40f, 40f) / 100f)
            }
        }
        applySubtitleStyleToView(view, subtitleStyleConfig)
        view.setCues(latestCues)
        return view
    }

    /** 实时更新字幕字体、样式预设、字号比例与位置偏移，无需重启播放器。 */
    fun updateSubtitleStyle(config: app.aniplayer.subtitle.SubtitleStyleConfig) {
        subtitleStyleConfig = config
        (subtitleView as? androidx.media3.ui.SubtitleView)?.let { view ->
            applySubtitleStyleToView(view, config)
            if (latestCues.isNotEmpty() && !subtitleOverlaySuppressed) {
                view.setCues(restackCuesWithViewMetrics(latestCues))
            }
        }
    }

    @Volatile
    private var subtitleOverlaySuppressed: Boolean = false

    /** 当 AI 字幕由 Compose 1:1 渲染层接管时隐藏 Media3 原生 SubtitleView，避免双份字幕叠影。 */
    fun setSubtitleOverlaySuppressed(suppressed: Boolean) {
        subtitleOverlaySuppressed = suppressed
        (subtitleView as? androidx.media3.ui.SubtitleView)?.let { view ->
            view.visibility = if (suppressed) android.view.View.GONE else android.view.View.VISIBLE
            if (suppressed) {
                view.setCues(emptyList())
            } else {
                view.setCues(restackCuesWithViewMetrics(latestCues))
            }
        }
    }

    private fun applySubtitleStyleToView(
        view: androidx.media3.ui.SubtitleView,
        config: app.aniplayer.subtitle.SubtitleStyleConfig,
    ) {
        view.setApplyEmbeddedStyles(true)
        view.setApplyEmbeddedFontSizes(true)
        view.setStyle(config.toCaptionStyle())
        val scale = (config.sizePercent / 100f).coerceIn(0.45f, 2.2f)
        view.setFractionalTextSize(androidx.media3.ui.SubtitleView.DEFAULT_TEXT_SIZE_FRACTION * scale)
        val bottomPad = ((100f - config.linePercent) / 100f).coerceIn(0.02f, 0.85f)
        view.setBottomPaddingFraction(bottomPad)
        view.translationX = if (view.width > 0) view.width * (config.offsetX.coerceIn(-40f, 40f) / 100f) else 0f
    }

    /** 字幕比例字号（与 applySubtitleStyleToView 的 setFractionalTextSize 同式）。 */
    private fun subtitleFontFraction(config: app.aniplayer.subtitle.SubtitleStyleConfig): Float =
        androidx.media3.ui.SubtitleView.DEFAULT_TEXT_SIZE_FRACTION *
            (config.sizePercent / 100f).coerceIn(0.45f, 2.2f)

    private fun restackCuesWithViewMetrics(cues: List<androidx.media3.common.text.Cue>): List<androidx.media3.common.text.Cue> {
        val view = subtitleView ?: return cues
        if (view.width <= 0 || view.height <= 0) return cues
        return app.aniplayer.subtitle.restackOverlappingCues(
            cues, view.width, view.height, subtitleFontFraction(subtitleStyleConfig),
        )
    }

    private fun clearSubtitleCues() {
        latestCues = emptyList()
        (subtitleView as? androidx.media3.ui.SubtitleView)?.setCues(emptyList())
    }

    /** 抓取当前视频帧：重开（切字幕/清晰度/换集）加载期间定格显示用。 */
    fun captureFrame(): android.graphics.Bitmap? {
        frameHold.transitioning()
        return heldPicture.value
    }

    override fun setEventListener(listener: ((PlatformPlayerEvent) -> Unit)?) {
        eventListener = listener
    }

    override suspend fun prepare(source: PlaybackSource, resumePositionSeconds: Double) {
        withContext(Dispatchers.Main.immediate) {
            val player = ensurePlayer()
            val trace = AndroidPlaybackTrace.recorder.current()?.prepare(
                source.sourceStartSeconds, resumePositionSeconds, source.isHls, source.subtitleUrl != null,
                android.net.Uri.parse(source.url).let { "${it.scheme}://${it.authority}" },
            )
            val item = MediaItem.Builder()
                .setMediaId((++mediaRevision).toString())
                .setUri(source.url)
                .setTag(trace)
                .apply {
                    if (source.isHls) setMimeType(MimeTypes.APPLICATION_M3U8)
                    source.subtitleUrl?.let { subtitleUrl ->
                        // 外挂 VTT：服务端已按偏移/位置/字号渲染，默认选中。
                        setSubtitleConfigurations(
                            listOf(
                                MediaItem.SubtitleConfiguration.Builder(android.net.Uri.parse(subtitleUrl))
                                    .setMimeType(MimeTypes.TEXT_VTT)
                                    .setSelectionFlags(androidx.media3.common.C.SELECTION_FLAG_DEFAULT)
                                    .build(),
                            ),
                        )
                    }
                }
                .build()
            // 官方快速起播路径：起始位置随 MediaItem 一起提交，避免
            // "prepare 从头缓冲 → seek 丢弃重缓冲" 的双重加载（恢复播放场景尤其明显）。
            val localResume = (resumePositionSeconds - source.sourceStartSeconds).coerceAtLeast(0.0)
            // 换集/重开后旧 cue 必须立即清掉：不等新 MediaItem 的首个 onCues，
            // 否则上一集的字幕会残留在新集画面上。
            clearSubtitleCues()
            frameHold.transitioning()
            clientTranscoder.observePlayback(null, 0, 1f, false)
            player.setMediaItem(item, (localResume * 1_000).toLong())
            player.prepare()
            startTicker(player)
        }
    }

    override fun play() = postCommand { player ->
        // 播到结尾（STATE_ENDED）后 play() 不会自动重播：显式归位再播。
        if (player.playbackState == Player.STATE_ENDED) {
            player.seekTo(0)
        }
        player.play()
    }

    override fun pause() = postCommand { it.pause() }

    override fun seekTo(positionSeconds: Double) = seek(positionSeconds, holdPicture = false)

    override fun seekInteractively(positionSeconds: Double) = seek(positionSeconds, holdPicture = true)

    private fun seek(positionSeconds: Double, holdPicture: Boolean) {
        val positionMs = (positionSeconds.coerceAtLeast(0.0) * 1_000).toLong()
        postCommand { player ->
            if (holdPicture && abs(player.currentPosition - positionMs) >= 40) frameHold.transitioning()
            player.seekTo(positionMs)
        }
    }

    override fun setVolume(volume: Float) {
        pendingVolume = volume.coerceIn(0f, 1f)
        val target = if (pendingMuted) 0f else pendingVolume
        postCommand { it.volume = target }
    }

    override fun setMuted(muted: Boolean) {
        pendingMuted = muted
        val target = if (muted) 0f else pendingVolume
        postCommand { it.volume = target }
    }

    override fun setPlaybackRate(rate: Float) {
        val safe = rate.coerceIn(0.25f, 4f)
        postCommand { it.setPlaybackSpeed(safe) }
    }

    override fun release() {
        // Capture the instance now: a queued release must never destroy a player
        // created afterwards by ensurePlayer().
        val player = exoPlayer ?: return
        scope.launch {
            player.release()
            if (exoPlayer === player) {
                exoPlayer = null
                frameHold.reset()
                clientTranscoder.observePlayback(null, 0, 1f, false)
            }
        }
    }

    fun destroy() {
        frameHold.reset()
        exoPlayer?.release()
        exoPlayer = null
        positionTicker?.cancel()
        positionTicker = null
        scope.cancel()
    }

    private fun postCommand(action: (ExoPlayer) -> Unit) {
        scope.launch { exoPlayer?.let(action) }
    }

    // 本轮 prepare 的起点（首帧/字幕埋点基准）。复用播放器实例时每次 prepare 更新。
    private var prepareAt = 0L

    private fun ensurePlayer(): ExoPlayer {
        // 实例复用：换集/切清晰度/重开只换 MediaItem，不再销毁重建 ExoPlayer——
        // 重建每次白付 100-300ms（解码器/轨道选择/表面重挂），是起播路径的纯开销。
        exoPlayer?.let { existing ->
            prepareAt = android.os.SystemClock.elapsedRealtime()
            firstCuesAtMs = 0L
            return existing
        }
        prepareAt = android.os.SystemClock.elapsedRealtime()
        firstCuesAtMs = 0L
        // 复用同一个 OkHttpClient：连接池在多次起播间保留，省掉重复的 TCP/TLS 握手。
        val normalDataSource = DefaultDataSource.Factory(appContext, OkHttpDataSource.Factory(sharedHttpClient))
        val dataSource = clientTranscoder.routingFactory(normalDataSource)
        // 自建带宽表（media3 1.11 不经 ExoPlayer 暴露 meter）：
        // 成功传输样本驱动，上报共享层弱网降档决策。
        val bandwidthMeter = androidx.media3.exoplayer.upstream.DefaultBandwidthMeter
            .Builder(appContext)
            .build()
        bandwidthMeter.addEventListener(
            android.os.Handler(android.os.Looper.getMainLooper()),
            object : androidx.media3.exoplayer.upstream.BandwidthMeter.EventListener {
                override fun onBandwidthSample(elapsedMs: Int, bytesTransferred: Long, bitrateEstimate: Long) {
                    if (bytesTransferred > 0 && elapsedMs > 0) {
                        eventListener?.invoke(
                            PlatformPlayerEvent.Bandwidth(bytesTransferred * 1000.0 / elapsedMs),
                        )
                    }
                }
            },
        )
        return ExoPlayer.Builder(appContext, PlaybackRenderersFactory(appContext))
            .setBandwidthMeter(bandwidthMeter)
            .setLoadControl(createPlaybackLoadControl())
            .setMediaSourceFactory(PlaybackMediaSourceFactory(appContext, dataSource))
            .build()
            .also { player ->
                player.volume = if (pendingMuted) 0f else pendingVolume
                player.addAnalyticsListener(object : androidx.media3.exoplayer.analytics.AnalyticsListener {
                    override fun onVideoDecoderInitialized(
                        eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime,
                        decoderName: String,
                        initializedTimestampMs: Long,
                        initializationDurationMs: Long,
                    ) {
                        traceFor(eventTime)?.once("video_decoder_initialized", mapOf(
                            "decoder" to decoderName, "initialization_ms" to initializationDurationMs,
                        ))
                    }

                    override fun onPlaybackStateChanged(
                        eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime,
                        state: Int,
                    ) {
                        if (state == Player.STATE_READY) {
                            traceFor(eventTime)?.once("player_ready", mapOf(
                                "buffered_ahead_ms" to (player.bufferedPosition - player.currentPosition).coerceAtLeast(0L),
                            ))
                        }
                    }

                    override fun onTimelineChanged(
                        eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime,
                        reason: Int,
                    ) {
                        val source = traceFor(eventTime) ?: return
                        val window = eventTime.timeline.getWindow(eventTime.windowIndex, androidx.media3.common.Timeline.Window())
                        source.mark("timeline_changed", mapOf(
                            "reason" to reason,
                            "duration_ms" to window.durationMs,
                            "default_position_ms" to window.defaultPositionMs,
                            "position_in_period_ms" to window.positionInFirstPeriodMs,
                            "dynamic" to window.isDynamic,
                            "live" to window.isLive,
                        ))
                    }

                    override fun onLoadStarted(
                        eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime,
                        loadEventInfo: androidx.media3.exoplayer.source.LoadEventInfo,
                        mediaLoadData: androidx.media3.exoplayer.source.MediaLoadData,
                        retryCount: Int,
                    ) {
                        traceLoad(eventTime, loadEventInfo, mediaLoadData, "load_started", mapOf("retry_count" to retryCount))
                        if (loadEventInfo.uri.toString().contains("subtitles/vtt")) {
                            traceFor(eventTime)?.once("subtitle_load_started")
                            return
                        }
                        val stage = when (mediaLoadData.dataType) {
                            androidx.media3.common.C.DATA_TYPE_MANIFEST -> "manifest_load_started"
                            androidx.media3.common.C.DATA_TYPE_MEDIA -> "media_load_started"
                            else -> return
                        }
                        traceFor(eventTime)?.once(stage)
                    }

                    override fun onRenderedFirstFrame(
                        eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime,
                        output: Any,
                        renderedFirstFrameUs: Long,
                    ) {
                        val mediaId = if (eventTime.windowIndex in 0 until eventTime.timeline.windowCount) {
                            eventTime.timeline.getWindow(eventTime.windowIndex, androidx.media3.common.Timeline.Window()).mediaItem.mediaId
                        } else null
                        if (mediaId != null && mediaId == player.currentMediaItem?.mediaId) frameHold.rendered(renderedFirstFrameUs)
                        traceFor(eventTime)?.once("first_frame")
                        println("[Perf] player: FIRST FRAME +${android.os.SystemClock.elapsedRealtime() - prepareAt}ms after prepare")
                    }

                    override fun onLoadCompleted(
                        eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime,
                        loadEventInfo: androidx.media3.exoplayer.source.LoadEventInfo,
                        mediaLoadData: androidx.media3.exoplayer.source.MediaLoadData,
                    ) {
                        traceLoad(eventTime, loadEventInfo, mediaLoadData, "load_completed")
                        // Keep VTT separate so a fast subtitle fetch cannot be
                        // mistaken for the first video media load.
                        if (loadEventInfo.uri.toString().contains("subtitles/vtt")) {
                            traceFor(eventTime)?.once("subtitle_loaded", mapOf(
                                "load_duration_ms" to loadEventInfo.loadDurationMs,
                                "loaded_bytes" to loadEventInfo.bytesLoaded,
                            ))
                            println("[Perf] subtitle: VTT LOADED +${android.os.SystemClock.elapsedRealtime() - prepareAt}ms after prepare")
                            return
                        }
                        val stage = when (mediaLoadData.dataType) {
                            androidx.media3.common.C.DATA_TYPE_MANIFEST -> "manifest_loaded"
                            androidx.media3.common.C.DATA_TYPE_MEDIA -> "media_loaded"
                            else -> null
                        }
                        if (stage != null) traceFor(eventTime)?.once(stage, mapOf(
                            "load_duration_ms" to loadEventInfo.loadDurationMs,
                            "loaded_bytes" to loadEventInfo.bytesLoaded,
                        ))
                    }

                    override fun onLoadCanceled(
                        eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime,
                        loadEventInfo: androidx.media3.exoplayer.source.LoadEventInfo,
                        mediaLoadData: androidx.media3.exoplayer.source.MediaLoadData,
                    ) {
                        traceLoad(eventTime, loadEventInfo, mediaLoadData, "load_canceled")
                    }

                    override fun onLoadError(
                        eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime,
                        loadEventInfo: androidx.media3.exoplayer.source.LoadEventInfo,
                        mediaLoadData: androidx.media3.exoplayer.source.MediaLoadData,
                        error: java.io.IOException,
                        wasCanceled: Boolean,
                    ) {
                        // Diagnostics only: Media3 owns retry and recovery.
                        // Exception messages/URLs/headers may contain credentials.
                        traceLoad(eventTime, loadEventInfo, mediaLoadData, "load_error", mapOf(
                            "error_class" to error.javaClass.simpleName,
                            "error_causes" to generateSequence(error.cause) { it.cause }.take(3).map { it.javaClass.simpleName }.toList(),
                            "was_canceled" to wasCanceled,
                        ))
                    }
                })
                player.addListener(object : Player.Listener {
                    override fun onPositionDiscontinuity(
                        oldPosition: Player.PositionInfo,
                        newPosition: Player.PositionInfo,
                        reason: Int,
                    ) {
                        // Record the player's real reason; a timeline reset must
                        // not be inferred as a user seek or a new source prepare.
                        (newPosition.mediaItem?.localConfiguration?.tag as? PlaybackStartupRecorder.Source)?.mark(
                            "position_discontinuity", mapOf(
                                "reason" to reason,
                                "old_local_seconds" to oldPosition.positionMs / 1000.0,
                                "new_local_seconds" to newPosition.positionMs / 1000.0,
                            ),
                        )
                    }

                    override fun onIsPlayingChanged(isPlaying: Boolean) {
                        eventListener?.invoke(PlatformPlayerEvent.Playing(isPlaying))
                    }

                    override fun onCues(cueGroup: androidx.media3.common.text.CueGroup) {
                        val sanitized = app.aniplayer.subtitle.sanitizeAndEnhanceCues(cueGroup.cues)
                        // 软字幕多行防重叠堆叠：需要视图尺寸估算文本行高（未布局时跳过）。
                        val enhanced = restackCuesWithViewMetrics(sanitized)
                        latestCues = enhanced
                        if (enhanced.isNotEmpty() && firstCuesAtMs == 0L) {
                            (player.currentMediaItem?.localConfiguration?.tag as? PlaybackStartupRecorder.Source)?.once("subtitle_cues")
                            firstCuesAtMs = android.os.SystemClock.elapsedRealtime()
                            println("[Perf] subtitle: FIRST CUES +${firstCuesAtMs - prepareAt}ms after prepare")
                        }
                        (subtitleView as? androidx.media3.ui.SubtitleView)?.setCues(enhanced)
                    }

                    override fun onPlaybackStateChanged(playbackState: Int) {
                        eventListener?.invoke(PlatformPlayerEvent.Buffering(playbackState == Player.STATE_BUFFERING))
                        if (playbackState == Player.STATE_ENDED) eventListener?.invoke(PlatformPlayerEvent.Ended)
                    }

                    override fun onPlayerError(error: PlaybackException) {
                        frameHold.transitioning()
                        val httpFailure = generateSequence<Throwable>(error) { it.cause }
                            .take(8).filterIsInstance<HttpDataSource.InvalidResponseCodeException>().firstOrNull()
                        if (httpFailure != null && isPlaybackSourceConflict(
                                httpFailure.responseCode, httpFailure.dataSpec.uri.toString(),
                                httpFailure.headerFields.entries.firstOrNull { it.key.equals("X-AB-Error", true) }
                                    ?.value?.firstOrNull(),
                            )
                        ) {
                            eventListener?.invoke(PlatformPlayerEvent.SourceChanged)
                            return
                        }
                        val compatibilityFailure = when (error.errorCode) {
                            PlaybackException.ERROR_CODE_PARSING_CONTAINER_UNSUPPORTED,
                            PlaybackException.ERROR_CODE_PARSING_CONTAINER_MALFORMED,
                            PlaybackException.ERROR_CODE_DECODER_QUERY_FAILED,
                            PlaybackException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED,
                            PlaybackException.ERROR_CODE_DECODER_INIT_FAILED,
                            PlaybackException.ERROR_CODE_DECODING_FAILED -> true
                            else -> false
                        }
                        eventListener?.invoke(
                            PlatformPlayerEvent.Failed("播放失败：${error.errorCodeName}", compatibilityFailure),
                        )
                    }
                })
                exoPlayer = player
                videoTextureView?.let { player.setVideoTextureView(it) }
            }
    }

    private fun traceFor(eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime): PlaybackStartupRecorder.Source? {
        if (eventTime.windowIndex !in 0 until eventTime.timeline.windowCount) return null
        return eventTime.timeline.getWindow(eventTime.windowIndex, androidx.media3.common.Timeline.Window())
            .mediaItem.localConfiguration?.tag as? PlaybackStartupRecorder.Source
    }

    private fun traceLoad(
        eventTime: androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime,
        load: androidx.media3.exoplayer.source.LoadEventInfo,
        media: androidx.media3.exoplayer.source.MediaLoadData,
        stage: String,
        extra: Map<String, Any> = emptyMap(),
    ) {
        val source = traceFor(eventTime) ?: return
        val resource = when {
            load.uri.path.orEmpty().contains("subtitles/vtt") -> "subtitle"
            media.dataType == androidx.media3.common.C.DATA_TYPE_MANIFEST -> "manifest"
            media.dataType == androidx.media3.common.C.DATA_TYPE_MEDIA -> "media"
            else -> "other"
        }
        // Repeated attempts keep their real task ID; unlike first-stage markers,
        // every completion, cancellation and error must remain observable.
        source.mark(stage, extra + mapOf(
            "resource" to resource,
            "load_task_id" to load.loadTaskId,
            "load_duration_ms" to load.loadDurationMs,
            "loaded_bytes" to load.bytesLoaded,
            "media_start_ms" to media.mediaStartTimeMs,
            "media_end_ms" to media.mediaEndTimeMs,
        ))
    }

    private fun startTicker(player: ExoPlayer) {
        positionTicker?.cancel()
        positionTicker = scope.launch {
            var lastPositionMs = -1L
            var lastDurationMs = -1L
            var lastPlaying = false
            var lastBuffering = false
            var lastBufferedAheadMs = -1L
            while (isActive && exoPlayer === player) {
                val positionMs = player.currentPosition.coerceAtLeast(0L)
                val duration = player.duration.takeIf { it > 0 } ?: 0L
                val playing = player.isPlaying
                val buffering = player.playbackState == Player.STATE_BUFFERING
                // Paused playback repeats the same sample every tick; emitting it
                // only churns the shared state flow without changing the UI.
                if (positionMs != lastPositionMs || duration != lastDurationMs ||
                    playing != lastPlaying || buffering != lastBuffering
                ) {
                    (player.currentMediaItem?.localConfiguration?.tag as? PlaybackStartupRecorder.Source)?.mark("position", mapOf(
                        "local_seconds" to positionMs / 1000.0,
                        "playing" to playing,
                        "buffering" to buffering,
                        "rate" to player.playbackParameters.speed.toDouble(),
                        "rendered_frames" to (player.videoDecoderCounters?.renderedOutputBufferCount ?: 0),
                        "dropped_frames" to (player.videoDecoderCounters?.droppedBufferCount ?: 0),
                        "rendered_audio_buffers" to (player.audioDecoderCounters?.renderedOutputBufferCount ?: 0),
                    ))
                    eventListener?.invoke(
                        PlatformPlayerEvent.Position(
                            positionSeconds = positionMs / 1_000.0,
                            durationSeconds = duration / 1_000.0,
                        ),
                    )
                    lastPositionMs = positionMs
                    lastDurationMs = duration
                    lastPlaying = playing
                    lastBuffering = buffering
                }
                // 连续前向缓冲：驱动共享层弱网降档决策（与 Web 端同语义）。
                val bufferedAheadMs = (player.bufferedPosition - positionMs).coerceAtLeast(0L)
                clientTranscoder.observePlayback(player.currentMediaItem?.localConfiguration?.uri,
                    bufferedAheadMs, player.playbackParameters.speed, player.playWhenReady)
                if (bufferedAheadMs != lastBufferedAheadMs) {
                    eventListener?.invoke(
                        PlatformPlayerEvent.BufferedAhead(bufferedAheadMs / 1_000.0),
                    )
                    lastBufferedAheadMs = bufferedAheadMs
                }
                delay(250)
            }
        }
    }
}
