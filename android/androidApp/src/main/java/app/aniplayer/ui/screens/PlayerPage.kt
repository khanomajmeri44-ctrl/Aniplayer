package app.aniplayer.ui.screens

import android.app.Activity
import android.content.pm.ActivityInfo
import android.content.res.Configuration
import android.graphics.SurfaceTexture
import android.os.SystemClock
import android.provider.Settings
import android.view.TextureView
import android.view.WindowManager
import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.LockOpen
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.blur
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.foundation.focusable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.ProcessLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.aniplayer.playback.AndroidPlaybackTrace
import app.aniplayer.playback.AndroidPlatformPlayer
import app.aniplayer.subtitle.AiSubtitleCue
import app.aniplayer.subtitle.AiSubtitleVttParser
import app.aniplayer.subtitle.SubtitleStyleConfig
import app.aniplayer.subtitle.SubtitleStylePreset
import app.aniplayer.subtitle.normalizeSubtitleStyleSettings
import app.aniplayer.platform.PlaybackDisplayPrefs
import app.aniplayer.platform.PlayerImmersive
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.CatalogPayload
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.OpenSubtitlesRequest
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PreferencesPatch
import app.aniplayer.shared.model.ProductionStaff
import app.aniplayer.shared.model.SubtitlesPayload
import app.aniplayer.shared.model.VideoFileSummary
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.model.VoiceActor
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.shared.playback.PlayerHoldFastForwardController
import app.aniplayer.shared.store.LibraryViewState
import app.aniplayer.shared.store.WatchRoomEvent
import app.aniplayer.shared.store.WatchRoomViewState
import app.aniplayer.ui.playback.PlaybackDanmakuLayer
import app.aniplayer.ui.playback.PlayerStallWatchdog
import app.aniplayer.ui.playback.forPlayerScreen
import app.aniplayer.ui.playback.frozenFrameSource
import app.aniplayer.ui.playback.rememberEpisodeDanmaku
import app.aniplayer.ui.playback.rememberPlayerDanmakuPreferences
import app.aniplayer.ui.playback.rememberPlayerEpisodeResources
import app.aniplayer.ui.playback.rememberPlayerScreenState
import app.aniplayer.ui.playback.rememberPlayerSubtitleFontState
import app.aniplayer.ui.playback.rememberPlayerSubtitleSelection
import app.aniplayer.ui.screens.player.ClientTranscodeSetting
import app.aniplayer.ui.screens.player.BiliPlayerOverlay
import app.aniplayer.ui.screens.player.BiliPortraitDetailSection
import app.aniplayer.ui.screens.player.CollapsedBottomProgressBar
import app.aniplayer.ui.screens.player.DanmakuPanelContent
import app.aniplayer.ui.screens.player.DanmuSendPanelContent
import app.aniplayer.ui.screens.player.DoubleTapFeedback
import app.aniplayer.ui.screens.player.DoubleTapFeedbackHud
import app.aniplayer.ui.screens.player.EpisodesPanelContent
import app.aniplayer.ui.screens.player.ErrorOverlay
import app.aniplayer.ui.screens.player.FrozenPlaybackFrame
import app.aniplayer.ui.screens.player.GestureHudData
import app.aniplayer.ui.screens.player.GestureHudOverlay
import app.aniplayer.ui.screens.player.HoldRateCapsule
import app.aniplayer.ui.screens.player.HorizontalSeekHud
import app.aniplayer.ui.screens.player.HorizontalSeekPreview
import app.aniplayer.ui.screens.player.ModernGlassIconButton
import app.aniplayer.ui.screens.player.OverlayControlBg
import app.aniplayer.ui.screens.player.PersonDetailSheet
import app.aniplayer.ui.screens.player.PlayerAdaptiveSheetHost
import app.aniplayer.ui.screens.player.PlayerGestureLayer
import app.aniplayer.ui.screens.player.PlayerKeyAction
import app.aniplayer.ui.screens.player.PlayerSkeletonLoading
import app.aniplayer.ui.screens.player.resolvePlayerKeyAction
import app.aniplayer.ui.screens.player.restorePostPlayerOrientation
import app.aniplayer.ui.screens.player.QualityPanelContent
import app.aniplayer.ui.screens.player.QuickSettingsPanelContent
import app.aniplayer.ui.screens.player.SpeedPanelContent
import app.aniplayer.ui.screens.player.rememberDanmuSendController
import app.aniplayer.ui.screens.player.seriesTitle
import app.aniplayer.ui.screens.player.VideoAspectMode
import app.aniplayer.ui.screens.player.WatchPartyPanelContent
import app.aniplayer.ui.screens.player.portraitContainerAspect
import app.aniplayer.ui.screens.player.resolvePosterUrl
import app.aniplayer.ui.theme.GlassAlertDialog as AlertDialog
import app.aniplayer.ui.theme.LightBlue
import app.aniplayer.ui.theme.ScoreOrange
import coil3.compose.AsyncImage
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlin.math.abs

internal typealias SheetPanel = app.aniplayer.ui.screens.player.SheetPanel

@Composable
fun PlayerScreen(
    client: AniPlayerClient,
    platformPlayer: AndroidPlatformPlayer,
    inPictureInPicture: Boolean = false,
    onEnterPip: () -> Unit = {},
    onBack: () -> Unit,
    onOpenLocalBangumi: (Int) -> Unit = {},
    onSearchDiscover: (String) -> Unit = {},
) {
    val state by rememberPlayerScreenState(client.playbackStore.state)
    remember {
        println("[Perf] page: PLAYER OPEN")
        SystemClock.elapsedRealtime()
    }
    val heldPicture by platformPlayer.heldPicture.collectAsStateWithLifecycle()
    val hasPicture by platformPlayer.hasPicture.collectAsStateWithLifecycle()
    var frozenPlayback by remember { mutableStateOf<FrozenPlaybackFrame?>(null) }
    val context = LocalContext.current
    val activity = context as? Activity
    val scope = rememberCoroutineScope()
    val adaptive = app.aniplayer.ui.theme.LocalAdaptiveLayout.current

    var activeSheet by rememberSaveable { mutableStateOf(SheetPanel.NONE.name) }
    val currentSheet = SheetPanel.valueOf(activeSheet)
    var aspectModeName by rememberSaveable { mutableStateOf(VideoAspectMode.FIT.name) }
    val aspectMode = VideoAspectMode.valueOf(aspectModeName)

    val view = LocalView.current
    val configuration = LocalConfiguration.current
    // TV 默认强制走全屏影院横屏布局（含右侧抽屉）；手机/平板跟随屏幕方向。
    val isLandscape = configuration.orientation == Configuration.ORIENTATION_LANDSCAPE || adaptive.playerDefaultFullscreen

    val exitPlayer: () -> Unit = {
        restorePostPlayerOrientation(activity, adaptive.allowPortraitLock)
        onBack()
    }
    val backFromLandscape: () -> Unit = {
        restorePostPlayerOrientation(activity, adaptive.allowPortraitLock)
    }
    DisposableEffect(activity, view, isLandscape) {
        if (activity != null) {
            PlayerImmersive.enter(activity, view, hideNavigationBars = isLandscape)
        }
        onDispose {
            if (activity != null) {
                PlayerImmersive.exit(activity, view)
            }
        }
    }
    DisposableEffect(activity, adaptive.allowPortraitLock) {
        if (!inPictureInPicture) {
            activity?.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
        }
        onDispose {
            if (!inPictureInPicture) {
                restorePostPlayerOrientation(activity, adaptive.allowPortraitLock)
            }
        }
    }

    // 状态数据
    val episodeResources = rememberPlayerEpisodeResources(client, state)
    val resources by episodeResources.state.collectAsStateWithLifecycle()
    val meta = resources.metadata
    val catalog = resources.catalog
    val progressMap = resources.progress
    val subtitles = resources.subtitles
    val danmakuBootstrap = rememberPlayerDanmakuPreferences(client, context)
    val fonts = danmakuBootstrap.fonts
    val danmakuEnabled = danmakuBootstrap.preferences.enabled
    val danmakuSettings = danmakuBootstrap.preferences.settings
    val danmakuFontFamily = danmakuBootstrap.fontFamily
    val episodeDanmaku = rememberEpisodeDanmaku(client, state, danmakuEnabled)
    val danmaku by episodeDanmaku.payload.collectAsStateWithLifecycle()
    var danmakuWhiteStroke by remember { mutableStateOf(PlaybackDisplayPrefs.danmakuWhiteStroke(context)) }
    var songBadgeEnabled by remember { mutableStateOf(true) }
    LaunchedEffect(client) {
        runCatching { client.services.preferences().preferences.songBadgeEnabled }.getOrNull()?.let {
            songBadgeEnabled = it
        }
    }

    // 竖屏下方详情页数据
    var catalogItem by remember { mutableStateOf<CatalogItem?>(null) }
    var followed by remember { mutableStateOf(false) }
    var voiceCast by remember { mutableStateOf<List<VoiceActor>>(emptyList()) }
    var castLoaded by remember { mutableStateOf(false) }
    var productionStaff by remember { mutableStateOf<List<ProductionStaff>>(emptyList()) }
    var staffLoaded by remember { mutableStateOf(false) }
    var loadedPeopleBangumiId by remember { mutableIntStateOf(0) }
    var selectedPersonId by remember { mutableStateOf<Int?>(null) }
    var showAiSubsSheet by remember { mutableStateOf(false) }
    var showHardsubSheet by remember { mutableStateOf(false) }
    var followBusy by remember { mutableStateOf(false) }

    // 控制栏与锁屏状态
    var controlsVisible by rememberSaveable { mutableStateOf(true) }
    var controlsInteractionTick by remember { mutableIntStateOf(0) }
    var timelineScrubbing by remember { mutableStateOf(false) }
    var tvControlFocused by remember { mutableStateOf(false) }
    var isScreenLocked by rememberSaveable { mutableStateOf(false) }
    var lockButtonVisible by remember { mutableStateOf(true) }
    var lockHintTick by remember { mutableIntStateOf(0) }

    // 手势状态
    var brightness by remember { mutableFloatStateOf(1f) }
    var holdRateActive by remember { mutableStateOf(false) }
    val holdFastForward = remember(client.playbackStore) {
        PlayerHoldFastForwardController(client.playbackStore, scope)
    }
    val horizontalSeekPreview = remember { mutableStateOf<HorizontalSeekPreview?>(null) }
    val gestureHud = remember { mutableStateOf<GestureHudData?>(null) }
    val doubleTapFeedback = remember { mutableStateOf<DoubleTapFeedback?>(null) }

    LaunchedEffect(activity) {
        val window = activity?.window ?: return@LaunchedEffect
        val current = window.attributes.screenBrightness
        if (current < 0f) {
            runCatching {
                @Suppress("DEPRECATION")
                val system = Settings.System.getInt(
                    context.contentResolver,
                    Settings.System.SCREEN_BRIGHTNESS,
                    255,
                ) / 255f
                brightness = system.coerceIn(0.05f, 1f)
            }
        } else {
            brightness = current
        }
    }

    val subtitleSelection = rememberPlayerSubtitleSelection(client, context, state, subtitles)
    val subtitleId = subtitleSelection.selectedId
    val subtitleOffset = subtitleSelection.offset
    val subtitleLine = subtitleSelection.line
    val subtitleSize = subtitleSelection.size
    var subtitleFontId by remember { mutableStateOf(PlaybackDisplayPrefs.subtitleFontId(context)) }
    var subtitleStyleSettings by remember { mutableStateOf(PlaybackDisplayPrefs.subtitleStyleSettings(context)) }
    var subtitleStyleSyncJob by remember { mutableStateOf<kotlinx.coroutines.Job?>(null) }
    // 启动时从账号偏好拉取最新的 AI 字幕个性化样式，确保与「个性化」页及 Web 端实时一致。
    LaunchedEffect(client) {
        runCatching { client.services.preferences().preferences.subtitleStyle }
            .getOrNull()
            ?.let { remote ->
                val normalized = normalizeSubtitleStyleSettings(remote)
                subtitleStyleSettings = normalized
                subtitleFontId = normalized.fontId
                PlaybackDisplayPrefs.saveSubtitleStyleSettings(context, normalized)
                PlaybackDisplayPrefs.saveSubtitleFontId(context, normalized.fontId)
            }
    }
    val subtitleFontState = rememberPlayerSubtitleFontState(
        client = client,
        context = context,
        selectedFontId = subtitleFontId,
        serverFonts = fonts,
    )
    val selectedSubtitleItem = remember(subtitles, subtitleId) {
        subtitles?.subtitles?.firstOrNull { it.id == subtitleId }
    }
    val isAiGeneratedSubtitle = selectedSubtitleItem?.isAniPlayerAiSubtitle == true
    var aiSubtitleCues by remember { mutableStateOf<List<AiSubtitleCue>>(emptyList()) }
    LaunchedEffect(isAiGeneratedSubtitle) {
        platformPlayer.setSubtitleOverlaySuppressed(isAiGeneratedSubtitle)
        if (!isAiGeneratedSubtitle) {
            // 非本项目 AI 字幕保留原样式，不施加个性化 AI 样式覆盖。
            platformPlayer.updateSubtitleStyle(SubtitleStyleConfig())
        }
    }
    var toastMessage by remember { mutableStateOf("") }
    // 自增 tick 入键: 相同文案连发时 LaunchedEffect(toastMessage) 不会重启,
    // 新 toast 会被上一次的 3.2s 定时立即清除。
    var toastTick by remember { mutableIntStateOf(0) }

    LaunchedEffect(toastMessage, toastTick) {
        if (toastMessage.isNotBlank()) {
            delay(3200)
            toastMessage = ""
        }
    }

    val ready = state as? PlaybackViewState.Ready
    val request = ready?.request
    LaunchedEffect(
        isAiGeneratedSubtitle,
        subtitleId,
        request?.mediaKey,
    ) {
        if (!isAiGeneratedSubtitle || subtitleId.isNullOrBlank() || request == null) {
            aiSubtitleCues = emptyList()
            return@LaunchedEffect
        }
        val vttUrl = client.services.subtitleVttUrl(
            bangumiId = request.bangumiId,
            episode = request.episode,
            file = request.file,
            episodeKind = request.episodeKind,
            subtitleId = subtitleId,
            offset = 0.0,
            sourceStartTime = 0.0,
            line = 90,
            size = 100,
        )
        val parsed = runCatching {
            val bytes = client.services.subtitleVttBytes(vttUrl)
            AiSubtitleVttParser.parse(bytes.decodeToString())
        }.getOrDefault(emptyList())
        aiSubtitleCues = parsed
    }
    val acousticSegments = app.aniplayer.ui.playback.rememberEpisodeAcousticSegments(
        client = client,
        bangumiId = request?.bangumiId ?: 0,
        episode = request?.episode ?: 0.0,
        file = request?.file ?: 0,
        episodeKind = request?.episodeKind ?: "tv",
        enabled = songBadgeEnabled,
    )
    val danmuSend = rememberDanmuSendController(
        client = client,
        requestKey = request?.mediaKey,
    )

    LaunchedEffect(platformPlayer, client) {
        var previousReady: PlaybackViewState.Ready? = null
        client.playbackStore.state.collect { current ->
            when (current) {
                is PlaybackViewState.Ready -> previousReady = current
                is PlaybackViewState.Loading -> {
                    val previous = frozenFrameSource(previousReady, current) ?: return@collect
                    runCatching { platformPlayer.captureFrame() }.getOrNull()?.asImageBitmap()?.let { frame ->
                        frozenPlayback = FrozenPlaybackFrame(previous.forPlayerScreen() as PlaybackViewState.Ready, frame)
                        println("[Perf] frozen frame captured for reload")
                    }
                }
                PlaybackViewState.Idle -> previousReady = null
                is PlaybackViewState.Error -> Unit
            }
        }
    }
    LaunchedEffect(ready) {
        if (ready != null) frozenPlayback = null
    }

    val playingForKeepScreenOn = ready?.playing == true
    DisposableEffect(activity, playingForKeepScreenOn) {
        val window = activity?.window
        if (playingForKeepScreenOn) {
            window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        } else {
            window?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
        onDispose { window?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) }
    }

    LaunchedEffect(request?.bangumiId, isLandscape) {
        val bangumiId = request?.bangumiId ?: return@LaunchedEffect
        if (isLandscape) return@LaunchedEffect
        if (catalogItem?.id != bangumiId) {
            val stored = (client.libraryStore.state.value as? LibraryViewState.Content)
                ?.items?.firstOrNull { it.id == bangumiId }
            if (stored != null) {
                catalogItem = stored
                followed = stored.followedByUser
            } else {
                runCatching { client.services.catalog(false) }.onSuccess { payload: CatalogPayload ->
                    val item = payload.items.firstOrNull { it.id == bangumiId }
                    catalogItem = item
                    followed = item?.followedByUser ?: false
                }
            }
        }
        if (loadedPeopleBangumiId != bangumiId) {
            loadedPeopleBangumiId = bangumiId
            voiceCast = emptyList()
            castLoaded = false
            productionStaff = emptyList()
            staffLoaded = false
        }
        if (!staffLoaded) {
            runCatching { client.services.productionStaff(bangumiId) }
                .onSuccess {
                    if (it.state == "ready") productionStaff = it.items
                    staffLoaded = true
                }
                .onFailure { staffLoaded = true }
        }
        if (!castLoaded) {
            runCatching { client.services.voiceCast(bangumiId) }
                .onSuccess {
                    if (it.state == "ready") voiceCast = it.items
                    castLoaded = true
                }
                .onFailure { castLoaded = true }
        }
    }

    val toggleFollowAction: () -> Unit = toggleFollow@{
        val item = catalogItem ?: return@toggleFollow
        if (!followBusy) {
            followBusy = true
            val next = !followed
            followed = next
            scope.launch {
                runCatching { client.services.follow(item.id, next) }
                    .onFailure {
                        followed = !next
                        toastMessage = "追番状态更新失败，请稍后再试"; toastTick++
                    }
                    .also { followBusy = false }
            }
        }
    }

    val nextEpisode = remember(catalog, request?.mediaKey) {
        request?.let { catalog?.nextPlayableEpisode(it.episode, it.episodeKind) }
    }
    LaunchedEffect(nextEpisode, request?.mediaKey) {
        client.playbackStore.onEpisodeEnded = if (nextEpisode != null && request != null) {
            autoNext@{
                val roomRole = client.watchRoomStore.state.value.role
                if (roomRole == "guest") return@autoNext
                if (roomRole == "host") {
                    client.watchRoomStore.attachPlayback(
                        request.bangumiId, nextEpisode.episode, nextEpisode.file, episodeKind = nextEpisode.kind,
                    )
                }
                client.playbackStore.open(
                    request.copy(episode = nextEpisode.episode, episodeKind = nextEpisode.kind, file = nextEpisode.file, subtitleId = null, subtitleUrl = null),
                )
            }
        } else null
    }
    DisposableEffect(client) {
        onDispose {
            client.watchRoomStore.suspendForBrowse()
            client.playbackStore.close()
            AndroidPlaybackTrace.recorder.end()
        }
    }
    DisposableEffect(Unit) { onDispose { client.playbackStore.onEpisodeEnded = null } }

    PlayerStallWatchdog(client.playbackStore, ready)

    BackHandler(enabled = !inPictureInPicture) {
        when {
            currentSheet != SheetPanel.NONE -> activeSheet = SheetPanel.NONE.name
            adaptive.isTv && ready != null && controlsVisible && !isScreenLocked -> controlsVisible = false
            isLandscape && adaptive.allowPortraitLock -> backFromLandscape()
            else -> exitPlayer()
        }
    }

    LaunchedEffect(controlsVisible, controlsInteractionTick, ready?.buffering == true, timelineScrubbing, tvControlFocused) {
        if (!controlsVisible) return@LaunchedEffect
        if (ready?.buffering == true) return@LaunchedEffect
        if (timelineScrubbing || tvControlFocused) return@LaunchedEffect
        delay(3500)
        controlsVisible = false
    }

    // 锁屏时锁按钮短暂出现 2.8 秒后自动隐藏，点按屏幕再次唤出（B 站逻辑）
    LaunchedEffect(isScreenLocked, lockButtonVisible, lockHintTick) {
        if (!isScreenLocked) {
            lockButtonVisible = true
            return@LaunchedEffect
        }
        if (lockButtonVisible) {
            delay(2800)
            lockButtonVisible = false
        }
    }

    // 一起看状态与事件绑定
    val roomState by client.watchRoomStore.state.collectAsStateWithLifecycle()
    var roomName by rememberSaveable { mutableStateOf("") }
    var roomBusy by remember { mutableStateOf(false) }
    var roomError by remember { mutableStateOf("") }
    var roomClosedReason by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(client) {
        client.watchRoomStore.events.collect { event ->
            when (event) {
                is WatchRoomEvent.RoomClosed -> roomClosedReason = event.reason
                is WatchRoomEvent.Failure -> run { toastMessage = event.message; toastTick++ }
            }
        }
    }

    var lastPlaybackRequest by remember { mutableStateOf<PlaybackRequest?>(null) }
    LaunchedEffect(request) { if (request != null) lastPlaybackRequest = request }
    DisposableEffect(episodeResources) {
        val observer = object : DefaultLifecycleObserver {
            override fun onResume(owner: LifecycleOwner) {
                if (client.playbackStore.state.value is PlaybackViewState.Idle) {
                    lastPlaybackRequest?.let { client.playbackStore.open(it) }
                } else {
                    lastPlaybackRequest?.let {
                        episodeResources.refreshCatalog(onlyGrow = true)
                    }
                }
            }
        }
        ProcessLifecycleOwner.get().lifecycle.addObserver(observer)
        onDispose { ProcessLifecycleOwner.get().lifecycle.removeObserver(observer) }
    }

    val toggleOrientation: () -> Unit = {
        if (adaptive.isTv) {
            toastMessage = "电视模式默认全屏观影"; toastTick++
        } else {
            activity?.let { act ->
                act.requestedOrientation = if (isLandscape) {
                    ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
                } else {
                    ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
                }
            }
        }
    }

    val selectEpisodeAction: (Pair<Int, EpisodeMedia>) -> Unit = { target ->
        if (roomState.role == "guest") {
            toastMessage = "一起看中由房主切换剧集"; toastTick++
        } else {
            request?.let { cur ->
                if (roomState.role == "host") {
                    val animeTitle = catalogItem?.displayTitle?.takeIf(String::isNotBlank) ?: cur.seriesTitle(meta).ifBlank { "一起看" }
                    val epLabel = target.second.playbackLabel
                    client.watchRoomStore.attachPlayback(target.first, target.second.episode, target.second.file, "$animeTitle · $epLabel", target.second.kind)
                }
                client.playbackStore.open(
                    cur.copy(bangumiId = target.first, episode = target.second.episode, episodeKind = target.second.kind, file = target.second.file, subtitleId = null, subtitleUrl = null),
                )
            }
        }
    }

    val playerFocusRequester = remember { FocusRequester() }
    LaunchedEffect(
        currentSheet, showAiSubsSheet, showHardsubSheet, selectedPersonId, controlsVisible.takeIf { adaptive.isTv },
    ) {
        if (currentSheet == SheetPanel.NONE && !showAiSubsSheet && !showHardsubSheet && selectedPersonId == null) {
            runCatching { playerFocusRequester.requestFocus() }
        }
    }

    Box(
        Modifier
            .fillMaxSize()
            .background(Color.Black)
            .focusRequester(playerFocusRequester)
            .onFocusChanged { tvControlFocused = adaptive.isTv && it.hasFocus && !it.isFocused }
            .onPreviewKeyEvent { keyEvent ->
                if (keyEvent.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
                val hasModal = currentSheet != SheetPanel.NONE || showAiSubsSheet || showHardsubSheet || selectedPersonId != null
                val action = resolvePlayerKeyAction(
                    keyCode = keyEvent.nativeKeyEvent.keyCode,
                    hasOpenSheet = hasModal,
                    controlsVisible = controlsVisible,
                    isScreenLocked = isScreenLocked,
                )
                val currentReady = ready
                when (action) {
                    PlayerKeyAction.NONE -> false
                    PlayerKeyAction.LOCK_HINT -> {
                        lockButtonVisible = true
                        lockHintTick++
                        true
                    }
                    PlayerKeyAction.DISMISS_OVERLAY_OR_SHEET -> {
                        if (hasModal) {
                            activeSheet = SheetPanel.NONE.name
                            showAiSubsSheet = false
                            showHardsubSheet = false
                            selectedPersonId = null
                        } else {
                            controlsVisible = false
                        }
                        true
                    }
                    PlayerKeyAction.SHOW_CONTROLS -> {
                        controlsVisible = true
                        controlsInteractionTick++
                        true
                    }
                    PlayerKeyAction.OPEN_EPISODES -> {
                        activeSheet = SheetPanel.EPISODES.name
                        true
                    }
                    PlayerKeyAction.OPEN_SETTINGS -> {
                        activeSheet = SheetPanel.QUICK_SETTINGS.name
                        true
                    }
                    PlayerKeyAction.TOGGLE_DANMAKU -> {
                        danmakuBootstrap.preferences.toggle()
                        toastMessage = if (danmakuEnabled) "弹幕已关闭" else "弹幕已开启"; toastTick++
                        true
                    }
                    PlayerKeyAction.TOGGLE_FULLSCREEN -> {
                        toggleOrientation()
                        true
                    }
                    PlayerKeyAction.TOGGLE_PLAY_PAUSE -> {
                        if (currentReady != null) {
                            if (currentReady.playing) {
                                client.playbackStore.pause()
                                toastMessage = "已暂停"; toastTick++
                            } else {
                                client.playbackStore.play()
                                toastMessage = "继续播放"; toastTick++
                            }
                            controlsVisible = true
                            controlsInteractionTick++
                        }
                        true
                    }
                    PlayerKeyAction.SEEK_BACKWARD, PlayerKeyAction.SEEK_FORWARD -> {
                        val liveReady = client.playbackStore.state.value as? PlaybackViewState.Ready
                        if (liveReady != null && roomState.role != "guest") {
                            val delta = if (action == PlayerKeyAction.SEEK_FORWARD) 10.0 else -10.0
                            val targetPos = (liveReady.positionSeconds + delta).coerceIn(0.0, liveReady.durationSeconds.coerceAtLeast(0.0))
                            client.playbackStore.seek(targetPos)
                            toastMessage = if (delta > 0) "快进 10 秒" else "快退 10 秒"; toastTick++
                            controlsInteractionTick++
                        }
                        true
                    }
                    PlayerKeyAction.NEXT_EPISODE -> {
                        val nextEp = nextEpisode
                        val curReq = request
                        if (nextEp != null && curReq != null && roomState.role != "guest") {
                            selectEpisodeAction(curReq.bangumiId to nextEp)
                            toastMessage = "已切换至${nextEp.playbackLabel}"; toastTick++
                        }
                        true
                    }
                }
            }
            .focusable(),
    ) {
        when (val value = state) {
            PlaybackViewState.Idle -> PlayerSkeletonLoading(Modifier.fillMaxSize())
            is PlaybackViewState.Loading -> {
                val frozenSnapshot = frozenPlayback?.takeIf { it.ready.request.bangumiId == value.request.bangumiId }
                if (frozenSnapshot != null) {
                    val frozen = frozenSnapshot.ready
                    if (isLandscape) {
                        Box(Modifier.fillMaxSize().background(Color.Black)) {
                            Image(
                                bitmap = frozenSnapshot.frame,
                                contentDescription = null,
                                contentScale = ContentScale.Crop,
                                modifier = Modifier.fillMaxSize(),
                            )
                            Box(Modifier.fillMaxSize().background(Color.Black.copy(alpha = 0.35f)))
                            CircularProgressIndicator(
                                color = LightBlue,
                                strokeWidth = 3.5.dp,
                                modifier = Modifier.align(Alignment.Center).size(48.dp),
                            )
                        }
                    } else {
                        Column(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)) {
                            Box(
                                Modifier
                                    .fillMaxWidth()
                                    .background(Color.Black)
                                    .statusBarsPadding()
                                    .aspectRatio(16 / 9f),
                            ) {
                                Image(
                                    bitmap = frozenSnapshot.frame,
                                    contentDescription = null,
                                    contentScale = ContentScale.Crop,
                                    modifier = Modifier.fillMaxSize(),
                                )
                                Box(Modifier.fillMaxSize().background(Color.Black.copy(alpha = 0.35f)))
                                CircularProgressIndicator(
                                    color = LightBlue,
                                    strokeWidth = 3.5.dp,
                                    modifier = Modifier.align(Alignment.Center).size(48.dp),
                                )
                            }
                            BiliPortraitDetailSection(
                                client = client,
                                state = frozen,
                                catalog = catalog,
                                progressMap = progressMap,
                                catalogItem = catalogItem,
                                followed = followed,
                                followBusy = followBusy,
                                voiceCast = voiceCast,
                                castLoaded = castLoaded,
                                productionStaff = productionStaff,
                                staffLoaded = staffLoaded,
                                guestLocked = roomState.role == "guest",
                                onToggleFollow = toggleFollowAction,
                                onOpenSheet = { activeSheet = it.name },
                                onSelectEpisode = selectEpisodeAction,
                                onPersonClick = { selectedPersonId = it },
                            )
                        }
                    }
                } else {
                    PlayerSkeletonLoading(Modifier.fillMaxSize())
                }
            }
            is PlaybackViewState.Error -> ErrorOverlay(value, exitPlayer, client.playbackStore::retry)
            is PlaybackViewState.Ready -> {
                BoxWithConstraints(Modifier.fillMaxSize()) {
                    val metaAspect = run {
                        val w = meta?.file?.width?.takeIf { it > 0 }
                        val h = meta?.file?.height?.takeIf { it > 0 }
                        if (w != null && h != null) w.toFloat() / h.toFloat() else 16f / 9f
                    }
                    val portraitAspect = portraitContainerAspect(aspectMode, meta?.file?.width, meta?.file?.height)
                    val surfaceModifier = when (aspectMode) {
                        VideoAspectMode.FIT -> Modifier.aspectRatio(metaAspect)
                        VideoAspectMode.FILL -> Modifier.fillMaxSize()
                        VideoAspectMode.RATIO_16_9 -> Modifier.aspectRatio(16f / 9f)
                        VideoAspectMode.RATIO_4_3 -> Modifier.aspectRatio(4f / 3f)
                    }

                    val videoBox: @Composable BoxScope.() -> Unit = {
                        Box(Modifier.fillMaxSize().background(Color.Black), contentAlignment = Alignment.Center) {
                            AndroidView(
                                factory = { ctx ->
                                    TextureView(ctx).also { tv ->
                                        tv.isClickable = false
                                        tv.isLongClickable = false
                                        tv.isFocusable = false
                                        tv.surfaceTextureListener = object : TextureView.SurfaceTextureListener {
                                            override fun onSurfaceTextureAvailable(surface: SurfaceTexture, width: Int, height: Int) {
                                                platformPlayer.attachVideoTextureView(tv)
                                            }
                                            override fun onSurfaceTextureSizeChanged(surface: SurfaceTexture, width: Int, height: Int) {
                                                platformPlayer.attachVideoTextureView(tv)
                                            }
                                            override fun onSurfaceTextureDestroyed(surface: SurfaceTexture): Boolean {
                                                platformPlayer.attachVideoTextureView(null)
                                                return true
                                            }
                                            override fun onSurfaceTextureUpdated(surface: SurfaceTexture) {}
                                        }
                                        platformPlayer.attachVideoTextureView(tv)
                                    }
                                },
                                modifier = surfaceModifier,
                            )
                            heldPicture?.let { frame ->
                                Image(frame.asImageBitmap(), contentDescription = null, contentScale = ContentScale.FillBounds,
                                    modifier = surfaceModifier)
                            }
                            AndroidView(
                                factory = { ctx -> platformPlayer.newSubtitleView(ctx) },
                                modifier = surfaceModifier,
                            )
                            if (isAiGeneratedSubtitle && aiSubtitleCues.isNotEmpty()) {
                                val effectiveSec = value.positionSeconds - subtitleOffset.toDouble()
                                val activeAiCues = AiSubtitleVttParser.activeCues(aiSubtitleCues, effectiveSec)
                                if (activeAiCues.isNotEmpty()) {
                                    app.aniplayer.ui.components.AiSubtitleStage(
                                        cues = activeAiCues,
                                        settings = subtitleStyleSettings,
                                        typeface = subtitleFontState.typeface,
                                        modifier = surfaceModifier,
                                    )
                                }
                            }
                        }

                        if (value.buffering && !holdRateActive && !hasPicture && heldPicture == null) {
                            AsyncImage(
                                model = resolvePosterUrl(),
                                contentDescription = null,
                                contentScale = ContentScale.Crop,
                                modifier = Modifier.fillMaxSize().blur(8.dp),
                            )
                            Box(Modifier.fillMaxSize().background(Color.Black.copy(alpha = 0.45f)))
                        }

                        PlaybackDanmakuLayer(
                            client = client,
                            comments = danmaku?.comments.orEmpty(),
                            playing = value.playing,
                            playbackRate = value.playbackRate,
                            enabled = danmakuEnabled && danmaku?.state == "ready",
                            settings = danmakuSettings,
                            fontFamily = danmakuFontFamily,
                            whiteStroke = danmakuWhiteStroke,
                            modifier = Modifier.fillMaxSize(),
                        )
                        HoldRateCapsule(
                            visible = holdRateActive,
                            skipMode = holdFastForward.skipMode,
                            modifier = Modifier.align(Alignment.TopCenter).padding(top = 22.dp),
                        )

                        if (!inPictureInPicture && !isScreenLocked) {
                            PlayerGestureLayer(
                                client = client,
                                activity = activity,
                                isScreenLocked = isScreenLocked,
                                roomRole = roomState.role,
                                brightness = brightness,
                                onBrightnessChange = { brightness = it },
                                holdRateActive = holdRateActive,
                                onHoldRateActiveChange = { holdRateActive = it },
                                holdFastForward = holdFastForward,
                                horizontalSeekPreview = horizontalSeekPreview,
                                gestureHud = gestureHud,
                                doubleTapFeedback = doubleTapFeedback,
                                onToggleControls = {
                                    controlsVisible = !controlsVisible
                                    controlsInteractionTick++
                                },
                                onToast = { toastMessage = it; toastTick++ },
                            )
                        }

                        if (!inPictureInPicture && isScreenLocked) {
                            Box(
                                Modifier
                                    .fillMaxSize()
                                    .pointerInput(isScreenLocked) {
                                        detectTapGestures {
                                            lockButtonVisible = true
                                            lockHintTick++
                                            toastMessage = "屏幕已锁定，点击左侧挂锁图标解锁"; toastTick++
                                        }
                                    },
                            )
                        }

                        if (!inPictureInPicture) {
                            app.aniplayer.ui.playback.SongRecognitionLiquidBadge(
                                segments = acousticSegments,
                                positionSeconds = value.positionSeconds,
                                enabled = songBadgeEnabled,
                                modifier = Modifier
                                    .align(Alignment.TopEnd)
                                    .padding(top = 14.dp, end = 14.dp),
                            )
                        }

                        HorizontalSeekHud(
                            horizontalSeekPreview,
                            modifier = Modifier.align(Alignment.BottomCenter),
                        )
                        GestureHudOverlay(
                            gestureHud,
                            modifier = Modifier.align(Alignment.Center),
                        )
                        DoubleTapFeedbackHud(
                            doubleTapFeedback,
                            modifier = Modifier.align(Alignment.Center),
                        )

                        if (value.buffering && !holdRateActive && !hasPicture && heldPicture == null) {
                            CircularProgressIndicator(
                                color = LightBlue,
                                strokeWidth = 3.5.dp,
                                modifier = Modifier.size(48.dp).align(Alignment.Center),
                            )
                        }

                        // 控制层收起时底边 2dp 极细进度线
                        if (!controlsVisible && !inPictureInPicture) {
                            CollapsedBottomProgressBar(
                                playbackState = client.playbackStore.state,
                                modifier = Modifier.align(Alignment.BottomCenter),
                            )
                        }
                    }

                    val displayEp = catalog?.items?.firstOrNull { it.kind == value.request.episodeKind && it.episode == value.request.episode }?.displayNumber
                        ?: value.request.episode
                    val qualityText = "${request?.qualityHeight ?: meta?.file?.height ?: 1080}P"

                    if (isLandscape) {
                        Box(Modifier.fillMaxSize(), content = videoBox)

                        AnimatedVisibility(
                            visible = (if (isScreenLocked) lockButtonVisible else controlsVisible) && !inPictureInPicture,
                            enter = fadeIn() + slideInHorizontally { -it },
                            exit = fadeOut() + slideOutHorizontally { -it },
                            modifier = Modifier.align(Alignment.CenterStart).padding(start = 20.dp),
                        ) {
                            ModernGlassIconButton(
                                icon = if (isScreenLocked) Icons.Default.Lock else Icons.Default.LockOpen,
                                contentDescription = if (isScreenLocked) "解锁屏幕" else "锁定屏幕",
                                tint = if (isScreenLocked) ScoreOrange else Color.White,
                                onClick = {
                                    isScreenLocked = !isScreenLocked
                                    lockHintTick++
                                    toastMessage = if (isScreenLocked) "屏幕已锁定，防止误触" else "屏幕已解锁"; toastTick++
                                },
                            )
                        }

                        AnimatedVisibility(
                            visible = controlsVisible && !isScreenLocked && !inPictureInPicture,
                            enter = fadeIn(tween(220)),
                            exit = fadeOut(tween(180)),
                        ) {
                            BiliPlayerOverlay(
                                state = value,
                                client = client,
                                meta = meta,
                                isLandscape = true,
                                nextEpisode = nextEpisode,
                                displayEpisode = displayEp,
                                roomState = roomState,
                                qualityLabel = qualityText,
                                danmakuEnabled = danmakuEnabled,
                                aspectMode = aspectMode,
                                onToggleDanmaku = {
                                    danmakuBootstrap.preferences.toggle()
                                    toastMessage = if (danmakuEnabled) "弹幕已关闭" else "弹幕已开启"; toastTick++
                                },
                                onCycleAspectMode = {
                                    val modes = VideoAspectMode.entries
                                    val next = modes[(aspectMode.ordinal + 1) % modes.size]
                                    aspectModeName = next.name
                                    toastMessage = "画面比例：${next.label}"; toastTick++
                                },
                                onBack = exitPlayer,
                                onUserInteraction = { controlsInteractionTick++ },
                                onScrubbingChanged = { timelineScrubbing = it },
                                onToggleOrientation = toggleOrientation,
                                onPip = onEnterPip,
                                onOpenSheet = { activeSheet = it.name },
                                onNextEpisode = {
                                    nextEpisode?.let { ep ->
                                        request?.let { cur ->
                                            selectEpisodeAction(cur.bangumiId to ep)
                                        }
                                    }
                                },
                            )
                        }
                    } else {
                        Column(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)) {
                            // 竖屏：顶部状态栏区域使用纯黑色填充，与视频区域自然衔接，
                            // 视频内容整体位于状态栏之下，不再压在状态栏底下。
                            Box(
                                Modifier
                                    .fillMaxWidth()
                                    .background(Color.Black)
                                    .statusBarsPadding()
                                    .aspectRatio(portraitAspect),
                                content = videoBox,
                            )
                            BiliPortraitDetailSection(
                                client = client,
                                state = value,
                                catalog = catalog,
                                progressMap = progressMap,
                                catalogItem = catalogItem,
                                followed = followed,
                                followBusy = followBusy,
                                voiceCast = voiceCast,
                                castLoaded = castLoaded,
                                productionStaff = productionStaff,
                                staffLoaded = staffLoaded,
                                guestLocked = roomState.role == "guest",
                                onToggleFollow = toggleFollowAction,
                                onOpenSheet = { activeSheet = it.name },
                                onSelectEpisode = selectEpisodeAction,
                                onPersonClick = { selectedPersonId = it },
                            )
                        }

                        Box(Modifier.fillMaxWidth().statusBarsPadding().aspectRatio(portraitAspect)) {
                            AnimatedVisibility(
                                visible = (if (isScreenLocked) lockButtonVisible else controlsVisible) && !inPictureInPicture,
                                enter = fadeIn() + slideInHorizontally { -it },
                                exit = fadeOut() + slideOutHorizontally { -it },
                                modifier = Modifier.align(Alignment.CenterStart).padding(start = 12.dp),
                            ) {
                                ModernGlassIconButton(
                                    icon = if (isScreenLocked) Icons.Default.Lock else Icons.Default.LockOpen,
                                    contentDescription = if (isScreenLocked) "解锁屏幕" else "锁定屏幕",
                                    tint = if (isScreenLocked) ScoreOrange else Color.White,
                                    buttonSize = 38.dp,
                                    iconSize = 18.dp,
                                    onClick = {
                                        isScreenLocked = !isScreenLocked
                                        lockHintTick++
                                        toastMessage = if (isScreenLocked) "屏幕已锁定，防止误触" else "屏幕已解锁"; toastTick++
                                    },
                                )
                            }

                            AnimatedVisibility(
                                visible = controlsVisible && !isScreenLocked && !inPictureInPicture,
                                enter = fadeIn(tween(220)),
                                exit = fadeOut(tween(180)),
                            ) {
                                BiliPlayerOverlay(
                                    state = value,
                                    client = client,
                                    meta = meta,
                                    isLandscape = false,
                                    nextEpisode = nextEpisode,
                                    displayEpisode = displayEp,
                                    roomState = roomState,
                                    qualityLabel = qualityText,
                                    danmakuEnabled = danmakuEnabled,
                                    aspectMode = aspectMode,
                                    onToggleDanmaku = {
                                        danmakuBootstrap.preferences.toggle()
                                        toastMessage = if (danmakuEnabled) "弹幕已关闭" else "弹幕已开启"; toastTick++
                                    },
                                    onCycleAspectMode = {
                                        val modes = VideoAspectMode.entries
                                        val next = modes[(aspectMode.ordinal + 1) % modes.size]
                                        aspectModeName = next.name
                                        toastMessage = "画面比例：${next.label}"; toastTick++
                                    },
                                    onBack = exitPlayer,
                                    onUserInteraction = { controlsInteractionTick++ },
                                    onScrubbingChanged = { timelineScrubbing = it },
                                    onToggleOrientation = toggleOrientation,
                                    onPip = onEnterPip,
                                    onOpenSheet = { activeSheet = it.name },
                                    onNextEpisode = {
                                        nextEpisode?.let { ep ->
                                            request?.let { cur ->
                                                client.playbackStore.open(cur.copy(episode = ep.episode, episodeKind = ep.kind, file = ep.file, subtitleId = null, subtitleUrl = null))
                                            }
                                        }
                                    },
                                )
                            }
                        }
                    }

                    AnimatedVisibility(
                        visible = toastMessage.isNotBlank(),
                        enter = fadeIn() + slideInVertically { it / 2 },
                        exit = fadeOut() + slideOutVertically { it / 2 },
                        modifier = Modifier
                            .align(Alignment.BottomCenter)
                            .padding(bottom = if (isLandscape) 40.dp else 24.dp),
                    ) {
                        Surface(
                            shape = RoundedCornerShape(20.dp),
                            color = Color(0xEE20262E),
                            modifier = Modifier.border(1.dp, LightBlue.copy(alpha = 0.35f), RoundedCornerShape(20.dp)),
                        ) {
                            Text(
                                toastMessage,
                                color = Color.White,
                                style = MaterialTheme.typography.labelMedium,
                                modifier = Modifier.padding(horizontal = 18.dp, vertical = 9.dp),
                            )
                        }
                    }
                }
            }
        }
    }

    PlayerAdaptiveSheetHost(
        currentSheet = currentSheet,
        isLandscape = isLandscape,
        onDismiss = { activeSheet = SheetPanel.NONE.name },
    ) { dismissWithAnim ->
        when (currentSheet) {
            SheetPanel.NONE -> Unit
            SheetPanel.EPISODES -> EpisodesPanelContent(
                client = client,
                catalog = catalog,
                progressMap = progressMap,
                current = request,
                guestLocked = roomState.role == "guest",
                onSelect = { target ->
                    if (roomState.role == "guest") {
                        toastMessage = "一起看中由房主切换剧集"; toastTick++
                    } else {
                        dismissWithAnim { selectEpisodeAction(target) }
                    }
                },
            )
            SheetPanel.QUALITY -> QualityPanelContent(
                meta = meta,
                ready = ready,
                onSelectQuality = { height, original ->
                    dismissWithAnim {
                        client.playbackStore.reopen { it.copy(qualityHeight = height, originalQuality = original) }
                    }
                },
                clientTranscodeSetting = {
                    ClientTranscodeSetting(client) { toastMessage = it; toastTick++ }
                },
                onSelectSource = source@{ source ->
                    if (client.watchRoomStore.state.value.role == "guest") {
                        toastMessage = "一起看中由房主切换来源"; toastTick++
                        return@source
                    }
                    dismissWithAnim {
                        request?.let { current ->
                            if (client.watchRoomStore.state.value.role == "host") {
                                client.watchRoomStore.attachPlayback(current.bangumiId, current.episode, source.index, episodeKind = current.episodeKind)
                            }
                            client.playbackStore.reopen { it.copy(file = source.index) }
                            scope.launch {
                                runCatching {
                                    client.services.patchPreferences(
                                        PreferencesPatch(episodeSources = mapOf(current.sourcePreferenceKey to source.sourceId)),
                                    )
                                }
                            }
                        }
                    }
                },
            )
            SheetPanel.SPEED -> SpeedPanelContent(
                currentRate = ready?.playbackRate,
                onSelectSpeed = { speed ->
                    client.playbackStore.setPlaybackRate(speed)
                    toastMessage = "已切换为 ${speed}x 倍速"; toastTick++
                    dismissWithAnim {}
                },
            )
            SheetPanel.QUICK_SETTINGS -> QuickSettingsPanelContent(
                meta = meta,
                ready = ready,
                subtitles = subtitles,
                subtitleId = subtitleId,
                subtitleOffset = subtitleOffset,
                subtitleLine = subtitleLine,
                subtitleSize = subtitleSize,
                aspectMode = aspectMode,
                onSelectAspectMode = {
                    aspectModeName = it.name
                    toastMessage = "画面比例：${it.label}"; toastTick++
                },
                onOpenDanmaku = { activeSheet = SheetPanel.DANMAKU.name },
                onSelectQuality = { height ->
                    dismissWithAnim {
                        client.playbackStore.reopen { it.copy(qualityHeight = height, originalQuality = false) }
                    }
                },
                onSelectSource = source@{ source ->
                    if (client.watchRoomStore.state.value.role == "guest") {
                        toastMessage = "一起看中由房主切换来源"; toastTick++
                        return@source
                    }
                    dismissWithAnim {
                        request?.let { current ->
                            if (client.watchRoomStore.state.value.role == "host") {
                                client.watchRoomStore.attachPlayback(current.bangumiId, current.episode, source.index, episodeKind = current.episodeKind)
                            }
                            client.playbackStore.reopen { it.copy(file = source.index) }
                            scope.launch {
                                runCatching {
                                    client.services.patchPreferences(
                                        PreferencesPatch(episodeSources = mapOf(current.sourcePreferenceKey to source.sourceId)),
                                    )
                                }
                            }
                        }
                    }
                },
                onSelectSpeed = { speed -> client.playbackStore.setPlaybackRate(speed) },
                onSelectAudio = { options, index ->
                    dismissWithAnim { client.playbackStore.selectAudioTrack(options, index) }
                },
                onSelectSubtitle = { selected -> subtitleSelection.select(selected, subtitles) },
                onAdjustSubtitle = { offset, line, size -> subtitleSelection.adjust(offset, line, size, subtitles) },
                subtitleFontOptions = subtitleFontState.options,
                subtitleFontId = subtitleFontId,
                subtitleFontLoading = subtitleFontState.loading,
                subtitleStylePreset = SubtitleStylePreset.fromKey(subtitleStyleSettings.preset),
                subtitleStyleSettings = subtitleStyleSettings.copy(
                    sizePercent = subtitleSize.toDouble(),
                    linePercent = subtitleLine.toDouble(),
                    fontId = subtitleFontId,
                ),
                preferHighFidelity = subtitleSelection.preferHighFidelity,
                onSelectSubtitleFont = { fontId ->
                    subtitleFontId = fontId
                    val updated = subtitleStyleSettings.copy(fontId = fontId)
                    subtitleStyleSettings = updated
                    PlaybackDisplayPrefs.saveSubtitleFontId(context, fontId)
                    PlaybackDisplayPrefs.saveSubtitleStyleSettings(context, updated)
                    val label = subtitleFontState.options.firstOrNull { it.id == fontId }?.label ?: fontId
                    toastMessage = "字幕字体：$label"; toastTick++
                },
                onSelectSubtitleStyle = { preset ->
                    val updated = preset.applyTo(subtitleStyleSettings)
                    subtitleStyleSettings = updated
                    PlaybackDisplayPrefs.saveSubtitleStyleSettings(context, updated)
                    toastMessage = "字幕样式：${preset.label}"; toastTick++
                },
                onChangeSubtitleStyleSettings = { updated ->
                    val merged = updated.copy(
                        sizePercent = subtitleSize.toDouble(),
                        linePercent = subtitleLine.toDouble(),
                        fontId = subtitleFontId,
                    )
                    subtitleStyleSettings = merged
                    PlaybackDisplayPrefs.saveSubtitleStyleSettings(context, merged)
                    subtitleStyleSyncJob?.cancel()
                    subtitleStyleSyncJob = scope.launch {
                        delay(500)
                        runCatching {
                            client.services.patchPreferences(PreferencesPatch(subtitleStyle = merged))
                        }
                    }
                },
                onResetSubtitleStyleSettings = {
                    val reset = app.aniplayer.shared.model.SubtitleStyleSettings()
                    subtitleStyleSettings = reset
                    subtitleFontId = ""
                    PlaybackDisplayPrefs.saveSubtitleStyleSettings(context, reset)
                    subtitleSelection.adjust(0f, reset.linePercent.toFloat(), reset.sizePercent.toFloat(), subtitles)
                    scope.launch {
                        runCatching {
                            client.services.patchPreferences(PreferencesPatch(subtitleStyle = reset))
                        }
                    }
                    toastMessage = "字幕样式已恢复默认"; toastTick++
                },
                onTogglePreferHighFidelity = { enabled ->
                    subtitleSelection.updatePreferHighFidelity(enabled, subtitles)
                    toastMessage = if (enabled) "特殊字幕自动使用高保真渲染" else "字幕默认极速软挂渲染"; toastTick++
                },
                onSelectSubtitleWithMode = { selected, forceHighFidelity ->
                    subtitleSelection.select(selected, subtitles, forceHighFidelity = forceHighFidelity)
                    toastMessage = when (forceHighFidelity) {
                        true -> "已切换为高保真特效渲染 (libass)"
                        false -> "已切换为极速软挂渲染 (本机字体)"
                        null -> "字幕已切换"
                    }; toastTick++
                },
                onSearchSubtitle = {
                    scope.launch {
                        request?.let {
                            toastMessage = runCatching {
                                client.services.searchOpenSubtitles(OpenSubtitlesRequest(it.bangumiId, it.episode, it.file, it.episodeKind))
                                episodeResources.refreshSubtitles()
                                "已重新搜索中文字幕"
                            }.getOrElse { err -> err.message ?: "搜索失败" }; toastTick++
                        }
                    }
                },
                onUploadSubtitle = { name, bytes ->
                    scope.launch {
                        request?.let { req ->
                            toastMessage = runCatching {
                                client.services.uploadSubtitle(req.bangumiId, req.episode, req.file, name, bytes, req.episodeKind)
                                episodeResources.refreshSubtitles()
                                "本地字幕已装载"
                            }.getOrElse { err -> err.message ?: "上传失败" }; toastTick++
                        }
                    }
                },
                onSubtitleImportFailed = { toastMessage = "字幕导入失败，请重试"; toastTick++ },
                onOpenAiSubs = if (request != null) {
                    {
                        activeSheet = SheetPanel.NONE.name
                        showAiSubsSheet = true
                    }
                } else null,
                onOpenHardsub = if (request != null) {
                    {
                        activeSheet = SheetPanel.NONE.name
                        showHardsubSheet = true
                    }
                } else null,
            )
            SheetPanel.DANMAKU -> DanmakuPanelContent(
                payload = danmaku,
                enabled = danmakuEnabled,
                settings = danmakuSettings,
                fonts = fonts,
                whiteStroke = danmakuWhiteStroke,
                onWhiteStroke = {
                    danmakuWhiteStroke = it
                    PlaybackDisplayPrefs.saveDanmakuWhiteStroke(context, it)
                },
                onToggle = { danmakuBootstrap.preferences.toggle() },
                onSettings = { danmakuBootstrap.preferences.updateSettings(it) },
                onRefresh = {
                    episodeDanmaku.refresh { result ->
                        result.onSuccess {
                            toastMessage = if (it.state == "ready") "弹幕已同步（${it.count} 条）" else "刷新完成：${it.message ?: "暂无弹幕"}"; toastTick++
                        }.onFailure { toastMessage = it.message ?: "刷新失败"; toastTick++ }
                    }
                },
                onSelectCandidate = { cid ->
                    episodeDanmaku.choose(cid) { result ->
                        result.onSuccess {
                            toastMessage = if (it.state == "ready") "已匹配并装载 ${it.count} 条弹幕" else "正在装载匹配弹幕"; toastTick++
                        }.onFailure { toastMessage = it.message ?: "匹配失败"; toastTick++ }
                    }
                },
            )
            SheetPanel.DANMU_SEND -> DanmuSendPanelContent(controller = danmuSend)
            SheetPanel.WATCH_PARTY -> {
                val libraryState by client.libraryStore.state.collectAsStateWithLifecycle()
                val libraryItems = (libraryState as? app.aniplayer.shared.store.LibraryViewState.Content)?.items ?: emptyList()
                WatchPartyPanelContent(
                    roomState = roomState,
                    busy = roomBusy,
                    name = roomName,
                    error = roomError,
                    onNameChange = { roomName = it },
                    onCreate = {
                        val req = request ?: return@WatchPartyPanelContent
                        scope.launch {
                            roomBusy = true
                            roomError = ""
                            runCatching {
                                client.watchRoomStore.createRoom(
                                    name = roomName.trim(),
                                    title = "${req.seriesTitle(meta).ifBlank { "一起看" }} · " + (catalog?.items?.firstOrNull {
                                        it.episode == req.episode && it.kind == req.episodeKind
                                    }?.playbackLabel ?: if (req.episodeKind == "sp") "SP ${req.episode.compact}" else "第 ${req.episode.compact} 集"),
                                    episodeKind = req.episodeKind,
                                    bangumiId = req.bangumiId,
                                    episode = req.episode,
                                    file = req.file,
                                )
                            }.onSuccess {
                                activeSheet = SheetPanel.NONE.name
                                roomName = ""
                                toastMessage = "一起看房间已开辟，邀好友同步观影吧"; toastTick++
                            }.onFailure { err ->
                                roomError = err.message ?: "创建失败，请稍后重试"
                            }
                            roomBusy = false
                        }
                    },
                    onLeave = {
                        client.watchRoomStore.leave()
                        activeSheet = SheetPanel.NONE.name
                    },
                    onCloseRoom = {
                        scope.launch {
                            client.watchRoomStore.closeRoom()
                            activeSheet = SheetPanel.NONE.name
                            toastMessage = "房间已解散"; toastTick++
                        }
                    },
                    libraryItems = libraryItems,
                    currentBangumiId = request?.bangumiId ?: 0,
                    onLoadEpisodes = { id -> client.services.episodes(id) },
                    onSwitchAnime = { targetBangumiId, targetEpisode, targetFile, animeTitle, roomTitle, episodeKind ->
                        client.watchRoomStore.attachPlayback(targetBangumiId, targetEpisode, targetFile, roomTitle, episodeKind)
                        client.detailStore.load(targetBangumiId)
                        client.playbackStore.open(
                            PlaybackRequest(targetBangumiId, targetEpisode, targetFile, animeTitle, episodeKind = episodeKind),
                        )
                        activeSheet = SheetPanel.NONE.name
                        toastMessage = "已切换房间至 $roomTitle"; toastTick++
                    },
                )
            }
        }
    }

    roomClosedReason?.let { reason ->
        AlertDialog(
            onDismissRequest = { roomClosedReason = null },
            title = { Text("一起看房间已结束") },
            text = { Text(reason) },
            confirmButton = {
                Button(onClick = { roomClosedReason = null }) { Text("知道了") }
            },
        )
    }

    if (showAiSubsSheet) {
        request?.let { req ->
            AiSubtitleSheet(
                client = client,
                bangumiId = req.bangumiId,
                episode = req.episode,
                file = req.file,
                episodeKind = req.episodeKind,
                onDismiss = { showAiSubsSheet = false },
                onSubtitleReady = { subId ->
                    episodeResources.refreshSubtitles { fresh ->
                        val active = (client.playbackStore.state.value as? PlaybackViewState.Ready)?.request
                        if (active?.mediaKey != req.mediaKey) return@refreshSubtitles
                        if (fresh?.subtitles?.any { it.id == subId } == true) {
                            subtitleSelection.select(subId, fresh)
                            toastMessage = "已选择 AI 双语字幕"
                        } else {
                            toastMessage = "未能加载所选字幕，请刷新后重试"
                        }
                        toastTick++
                    }
                },
            )
        }
    }

    if (showHardsubSheet) {
        request?.let { req ->
            HardsubTranslateSheet(
                client = client,
                bangumiId = req.bangumiId,
                episode = req.episode,
                file = req.file,
                episodeKind = req.episodeKind,
                onDismiss = { showHardsubSheet = false },
            )
        }
    }

    selectedPersonId?.let { pid ->
        PersonDetailSheet(
            client = client,
            personId = pid,
            onDismiss = { selectedPersonId = null },
            onOpenLocal = { localId ->
                selectedPersonId = null
                restorePostPlayerOrientation(activity, adaptive.allowPortraitLock)
                onOpenLocalBangumi(localId)
            },
            onSearchDiscover = { query ->
                selectedPersonId = null
                restorePostPlayerOrientation(activity, adaptive.allowPortraitLock)
                onSearchDiscover(query)
            },
        )
    }
}

// ==================== 兼容门面（保持既有测试与外部引用签名不变） ====================

@Composable
internal fun PlayerTimelineControls(
    playbackState: StateFlow<PlaybackViewState>,
    compact: Boolean,
    enabled: Boolean,
    onSeek: (Double) -> Unit,
    onUserInteraction: () -> Unit,
    onScrubbingChanged: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    app.aniplayer.ui.screens.player.PlayerTimelineControls(
        playbackState = playbackState,
        compact = compact,
        enabled = enabled,
        onSeek = onSeek,
        onUserInteraction = onUserInteraction,
        onScrubbingChanged = onScrubbingChanged,
        modifier = modifier,
    )
}

@Composable
internal fun ModernPlayerOverlay(
    state: PlaybackViewState.Ready,
    client: AniPlayerClient,
    meta: VideoMeta?,
    isLandscape: Boolean,
    nextEpisode: EpisodeMedia?,
    displayEpisode: Double,
    roomState: WatchRoomViewState,
    qualityLabel: String,
    onBack: () -> Unit,
    onToggleOrientation: () -> Unit,
    onPip: () -> Unit,
    onOpenSheet: (SheetPanel) -> Unit,
    onNextEpisode: () -> Unit,
    onUserInteraction: () -> Unit = {},
    onScrubbingChanged: (Boolean) -> Unit,
) {
    BiliPlayerOverlay(
        state = state,
        client = client,
        meta = meta,
        isLandscape = isLandscape,
        nextEpisode = nextEpisode,
        displayEpisode = displayEpisode,
        roomState = roomState,
        qualityLabel = qualityLabel,
        onBack = onBack,
        onToggleOrientation = onToggleOrientation,
        onPip = onPip,
        onOpenSheet = onOpenSheet,
        onNextEpisode = onNextEpisode,
        onUserInteraction = onUserInteraction,
        onScrubbingChanged = onScrubbingChanged,
    )
}

@Composable
internal fun PortraitDetailSection(
    client: AniPlayerClient,
    state: PlaybackViewState.Ready,
    catalog: EpisodeCatalog?,
    progressMap: Map<String, WatchProgress>,
    catalogItem: CatalogItem?,
    followed: Boolean,
    followBusy: Boolean,
    voiceCast: List<VoiceActor>,
    castLoaded: Boolean,
    guestLocked: Boolean,
    onToggleFollow: () -> Unit,
    onOpenSheet: (SheetPanel) -> Unit,
    onSelectEpisode: (Pair<Int, EpisodeMedia>) -> Unit,
) {
    BiliPortraitDetailSection(
        client = client,
        state = state,
        catalog = catalog,
        progressMap = progressMap,
        catalogItem = catalogItem,
        followed = followed,
        followBusy = followBusy,
        voiceCast = voiceCast,
        castLoaded = castLoaded,
        guestLocked = guestLocked,
        onToggleFollow = onToggleFollow,
        onOpenSheet = onOpenSheet,
        onSelectEpisode = onSelectEpisode,
    )
}

@Composable
internal fun ModernQuickSettingsSheet(
    meta: VideoMeta?,
    ready: PlaybackViewState.Ready?,
    subtitles: SubtitlesPayload?,
    subtitleId: String?,
    subtitleOffset: Float,
    subtitleLine: Float,
    subtitleSize: Float,
    onSelectQuality: (Int) -> Unit,
    onSelectSource: (VideoFileSummary) -> Unit,
    onSelectSpeed: (Float) -> Unit,
    onSelectSubtitle: (String?) -> Unit,
    onAdjustSubtitle: (Float, Float, Float) -> Unit,
    onSearchSubtitle: () -> Unit,
    onUploadSubtitle: (String, ByteArray) -> Unit,
    onSubtitleImportFailed: () -> Unit = {},
    onOpenDanmaku: () -> Unit = {},
) {
    QuickSettingsPanelContent(
        meta = meta,
        ready = ready,
        subtitles = subtitles,
        subtitleId = subtitleId,
        subtitleOffset = subtitleOffset,
        subtitleLine = subtitleLine,
        subtitleSize = subtitleSize,
        onSelectQuality = onSelectQuality,
        onSelectSource = onSelectSource,
        onSelectSpeed = onSelectSpeed,
        onSelectSubtitle = onSelectSubtitle,
        onAdjustSubtitle = onAdjustSubtitle,
        onSearchSubtitle = onSearchSubtitle,
        onUploadSubtitle = onUploadSubtitle,
        onSubtitleImportFailed = onSubtitleImportFailed,
        onOpenDanmaku = onOpenDanmaku,
    )
}
