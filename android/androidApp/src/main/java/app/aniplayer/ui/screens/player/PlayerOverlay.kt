package app.aniplayer.ui.screens.player

import app.aniplayer.ui.screens.episodeLabel
import android.content.pm.PackageManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.AspectRatio
import androidx.compose.material.icons.filled.ClosedCaption
import androidx.compose.material.icons.filled.ClosedCaptionDisabled
import androidx.compose.material.icons.filled.Fullscreen
import androidx.compose.material.icons.filled.FullscreenExit
import androidx.compose.material.icons.filled.Groups
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PictureInPictureAlt
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.SkipNext
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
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
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import app.aniplayer.R
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.shared.store.WatchRoomViewState
import app.aniplayer.ui.components.formatTime
import app.aniplayer.ui.playback.rememberPlaybackTimeline
import app.aniplayer.ui.screens.compact
import app.aniplayer.ui.theme.LightBlue
import app.aniplayer.ui.theme.cutoutTopInsets
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.roundToInt

/**
 * Bilibili 风格播放器控制层：
 * - 顶部栏：返回 + 标题/集数 + 一起看徽章；横屏显示系统实时时间、小窗、一起看、更多设置
 * - 底部栏：
 *   - 横屏双排：上排「当前时间 + 进度条 + 总时长」，下排「播放/下一集/弹幕开关/弹幕设置 — 倍速/清晰度/选集/比例/退出全屏」
 *   - 竖屏紧凑：细进度条 + 单行「播放/下一集/时间 — 弹幕/清晰度/全屏」，最大程度减少对 16:9 画面的遮挡
 */
@Composable
internal fun BiliPlayerOverlay(
    state: PlaybackViewState.Ready,
    client: AniPlayerClient,
    meta: VideoMeta?,
    isLandscape: Boolean,
    nextEpisode: EpisodeMedia?,
    displayEpisode: Double,
    roomState: WatchRoomViewState,
    qualityLabel: String,
    danmakuEnabled: Boolean = true,
    aspectMode: VideoAspectMode = VideoAspectMode.FIT,
    onToggleDanmaku: () -> Unit = {},
    onCycleAspectMode: () -> Unit = {},
    onBack: () -> Unit,
    onToggleOrientation: () -> Unit,
    onPip: () -> Unit,
    onOpenSheet: (SheetPanel) -> Unit,
    onNextEpisode: () -> Unit,
    onUserInteraction: () -> Unit = {},
    onScrubbingChanged: (Boolean) -> Unit,
) {
    val guestLocked = roomState.role == "guest"
    val context = LocalContext.current
    val supportsPip = remember(context) {
        context.packageManager.hasSystemFeature(PackageManager.FEATURE_PICTURE_IN_PICTURE)
    }

    Box(Modifier.fillMaxSize()) {
        // 顶部阴影渐变栏（竖屏收紧高度与浓度，减少对画面顶部的遮挡）
        Box(
            Modifier
                .fillMaxWidth()
                .height(if (isLandscape) 108.dp else 72.dp)
                .align(Alignment.TopCenter)
                .background(
                    Brush.verticalGradient(
                        0f to Color.Black.copy(alpha = if (isLandscape) 0.78f else 0.55f),
                        0.65f to Color.Black.copy(alpha = if (isLandscape) 0.36f else 0.22f),
                        1f to Color.Transparent,
                    ),
                ),
        )

        // 顶部操作行
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .align(Alignment.TopCenter)
                .cutoutTopInsets()
                .padding(horizontal = if (isLandscape) 16.dp else 10.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            ModernGlassIconButton(
                icon = Icons.AutoMirrored.Filled.ArrowBack,
                contentDescription = "返回",
                buttonSize = if (isLandscape) 42.dp else 38.dp,
                iconSize = if (isLandscape) 20.dp else 19.dp,
                onClick = {
                    if (isLandscape) onToggleOrientation() else onBack()
                },
            )

            Spacer(Modifier.width(10.dp))

            Column(Modifier.weight(1f)) {
                val title = playerHeading(state.request, roomState.room, meta)
                Text(
                    title,
                    color = Color.White,
                    style = if (isLandscape) MaterialTheme.typography.titleMedium else MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier.padding(top = 1.dp),
                ) {
                    val subtitle = episodeLabel(state.request.episodeKind, displayEpisode)
                    if (title != subtitle) {
                        Text(
                            subtitle,
                            color = Color.White.copy(alpha = 0.78f),
                            style = MaterialTheme.typography.labelSmall,
                        )
                    }
                    roomState.room?.let { room ->
                        Surface(
                            shape = CircleShape,
                            color = LightBlue.copy(alpha = 0.25f),
                            modifier = Modifier.border(0.8.dp, LightBlue.copy(alpha = 0.6f), CircleShape),
                        ) {
                            Row(
                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                Icon(Icons.Default.Groups, null, tint = LightBlue, modifier = Modifier.size(12.dp))
                                Text(
                                    "${room.name} · ${roomState.members}人" + if (roomState.role == "host") " (房主)" else "",
                                    color = Color.White,
                                    style = MaterialTheme.typography.labelSmall,
                                )
                            }
                        }
                    }
                }
            }

            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                if (isLandscape) {
                    LiveClockBadge()
                }
                ModernGlassIconButton(
                    icon = Icons.Default.Groups,
                    contentDescription = "一起看",
                    tint = if (roomState.room != null) LightBlue else Color.White,
                    buttonSize = if (isLandscape) 40.dp else 36.dp,
                    iconSize = 18.dp,
                    onClick = { onOpenSheet(SheetPanel.WATCH_PARTY) },
                )
                if (supportsPip) {
                    ModernGlassIconButton(
                        icon = Icons.Default.PictureInPictureAlt,
                        contentDescription = "小窗播放",
                        buttonSize = if (isLandscape) 40.dp else 36.dp,
                        iconSize = 18.dp,
                        onClick = onPip,
                    )
                }
                ModernGlassIconButton(
                    icon = Icons.Default.Tune,
                    contentDescription = "播放设置",
                    buttonSize = if (isLandscape) 40.dp else 36.dp,
                    iconSize = 18.dp,
                    onClick = { onOpenSheet(SheetPanel.QUICK_SETTINGS) },
                )
            }
        }

        // 底部阴影渐变栏
        Box(
            Modifier
                .fillMaxWidth()
                .height(if (isLandscape) 136.dp else 96.dp)
                .align(Alignment.BottomCenter)
                .background(
                    Brush.verticalGradient(
                        0f to Color.Transparent,
                        0.38f to Color.Black.copy(alpha = 0.45f),
                        1f to Color.Black.copy(alpha = 0.88f),
                    ),
                ),
        )

        // 底部控制区
        if (isLandscape) {
            LandscapeBottomControls(
                state = state,
                client = client,
                guestLocked = guestLocked,
                nextEpisode = nextEpisode,
                qualityLabel = qualityLabel,
                danmakuEnabled = danmakuEnabled,
                aspectMode = aspectMode,
                onToggleDanmaku = onToggleDanmaku,
                onCycleAspectMode = onCycleAspectMode,
                onToggleOrientation = onToggleOrientation,
                onOpenSheet = onOpenSheet,
                onNextEpisode = onNextEpisode,
                onUserInteraction = onUserInteraction,
                onScrubbingChanged = onScrubbingChanged,
                modifier = Modifier
                    .fillMaxWidth()
                    .align(Alignment.BottomCenter)
                    .navigationBarsPadding()
                    .padding(horizontal = 16.dp, vertical = 8.dp),
            )
        } else {
            PortraitBottomControls(
                state = state,
                client = client,
                guestLocked = guestLocked,
                nextEpisode = nextEpisode,
                qualityLabel = qualityLabel,
                danmakuEnabled = danmakuEnabled,
                onToggleDanmaku = onToggleDanmaku,
                onToggleOrientation = onToggleOrientation,
                onOpenSheet = onOpenSheet,
                onNextEpisode = onNextEpisode,
                onUserInteraction = onUserInteraction,
                onScrubbingChanged = onScrubbingChanged,
                modifier = Modifier
                    .fillMaxWidth()
                    .align(Alignment.BottomCenter)
                    .padding(horizontal = 10.dp, vertical = 4.dp),
            )
        }
    }
}

@Composable
private fun LiveClockBadge() {
    var clockText by remember { mutableStateOf("") }
    LaunchedEffect(Unit) {
        val formatter = SimpleDateFormat("HH:mm", Locale.getDefault())
        while (true) {
            clockText = formatter.format(Date())
            delay(15_000)
        }
    }
    if (clockText.isNotBlank()) {
        Text(
            clockText,
            color = Color.White.copy(alpha = 0.8f),
            style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.Medium,
            modifier = Modifier.padding(end = 4.dp),
        )
    }
}

@Composable
private fun LandscapeBottomControls(
    state: PlaybackViewState.Ready,
    client: AniPlayerClient,
    guestLocked: Boolean,
    nextEpisode: EpisodeMedia?,
    qualityLabel: String,
    danmakuEnabled: Boolean,
    aspectMode: VideoAspectMode,
    onToggleDanmaku: () -> Unit,
    onCycleAspectMode: () -> Unit,
    onToggleOrientation: () -> Unit,
    onOpenSheet: (SheetPanel) -> Unit,
    onNextEpisode: () -> Unit,
    onUserInteraction: () -> Unit,
    onScrubbingChanged: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(modifier) {
        // Bilibili 横屏上排：时间 + 全宽进度条 + 总时长
        PlayerTimelineControls(
            playbackState = client.playbackStore.state,
            compact = false,
            enabled = !guestLocked,
            inlineTimeRow = true,
            onSeek = { target ->
                if (client.watchRoomStore.state.value.role != "guest") client.playbackStore.seek(target)
            },
            onUserInteraction = onUserInteraction,
            onScrubbingChanged = onScrubbingChanged,
            modifier = Modifier.fillMaxWidth(),
        )

        Spacer(Modifier.height(4.dp))

        // Bilibili 横屏下排：左侧播控固定、右侧退出全屏固定，中间功能芯片区自适应且窄屏可横向滚动，避免退出全屏按钮溢出
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(
                onClick = {
                    onUserInteraction()
                    if (!guestLocked) {
                        if (state.playing) client.playbackStore.pause() else client.playbackStore.play()
                    }
                },
                enabled = !guestLocked,
                modifier = Modifier.size(40.dp),
            ) {
                Icon(
                    if (state.playing) Icons.Default.Pause else Icons.Default.PlayArrow,
                    contentDescription = if (state.playing) "暂停" else "播放",
                    tint = Color.White,
                    modifier = Modifier.size(26.dp),
                )
            }

            if (nextEpisode != null) {
                IconButton(
                    onClick = {
                        onUserInteraction()
                        onNextEpisode()
                    },
                    enabled = !guestLocked,
                    modifier = Modifier.size(40.dp),
                ) {
                    Icon(Icons.Default.SkipNext, "下一集", tint = Color.White, modifier = Modifier.size(24.dp))
                }
            }

            Spacer(Modifier.width(4.dp))

            BoxWithConstraints(modifier = Modifier.weight(1f)) {
                Row(
                    modifier = Modifier
                        .horizontalScroll(rememberScrollState())
                        .widthIn(min = maxWidth),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        // 弹幕一键开关
                        ModernGlassChip(
                            label = if (danmakuEnabled) "弹幕开" else "弹幕关",
                            icon = if (danmakuEnabled) Icons.Default.ClosedCaption else Icons.Default.ClosedCaptionDisabled,
                            active = danmakuEnabled,
                            compact = true,
                            onClick = {
                                onUserInteraction()
                                onToggleDanmaku()
                            },
                        )

                        ModernGlassChip(
                            label = "弹幕设置",
                            compact = true,
                            onClick = {
                                onUserInteraction()
                                onOpenSheet(SheetPanel.DANMAKU)
                            },
                        )

                        // 发送弹幕（弹弹play，与 web 端对齐）
                        ModernGlassChip(
                            label = "发弹幕",
                            icon = Icons.AutoMirrored.Filled.Send,
                            compact = true,
                            onClick = {
                                onUserInteraction()
                                onOpenSheet(SheetPanel.DANMU_SEND)
                            },
                        )
                    }

                    Spacer(Modifier.width(8.dp))

                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        val speedLabel = if (state.playbackRate == 1.0f) "倍速" else "${state.playbackRate}x"
                        ModernGlassChip(
                            label = speedLabel,
                            active = state.playbackRate != 1.0f,
                            compact = true,
                            onClick = {
                                onUserInteraction()
                                onOpenSheet(SheetPanel.SPEED)
                            },
                        )
                        ModernGlassChip(
                            label = qualityLabel,
                            compact = true,
                            onClick = {
                                onUserInteraction()
                                onOpenSheet(SheetPanel.QUALITY)
                            },
                        )
                        ModernGlassChip(
                            label = "选集",
                            compact = true,
                            onClick = {
                                onUserInteraction()
                                onOpenSheet(SheetPanel.EPISODES)
                            },
                        )
                        ModernGlassChip(
                            label = aspectMode.label,
                            icon = Icons.Default.AspectRatio,
                            active = aspectMode != VideoAspectMode.FIT,
                            compact = true,
                            onClick = {
                                onUserInteraction()
                                onCycleAspectMode()
                            },
                        )
                    }
                }
            }

            if (!app.aniplayer.ui.theme.LocalAdaptiveLayout.current.isTv) {
                Spacer(Modifier.width(6.dp))
                ModernGlassIconButton(
                    icon = Icons.Default.FullscreenExit,
                    contentDescription = "退出全屏",
                    buttonSize = 38.dp,
                    iconSize = 20.dp,
                    onClick = onToggleOrientation,
                )
            }
        }
        if (app.aniplayer.ui.theme.LocalAdaptiveLayout.current.isTv) {
            Text(
                "遥控器：确认 暂停/继续 · 左右 快退/快进 10s · 下键 选集 · 菜单 设置 · D 弹幕 · N 下一集",
                color = Color.White.copy(alpha = 0.68f),
                style = MaterialTheme.typography.labelSmall,
                modifier = Modifier.padding(top = 6.dp, start = 4.dp),
            )
        }
    }
}

@Composable
private fun PortraitBottomControls(
    state: PlaybackViewState.Ready,
    client: AniPlayerClient,
    guestLocked: Boolean,
    nextEpisode: EpisodeMedia?,
    qualityLabel: String,
    danmakuEnabled: Boolean,
    onToggleDanmaku: () -> Unit,
    onToggleOrientation: () -> Unit,
    onOpenSheet: (SheetPanel) -> Unit,
    onNextEpisode: () -> Unit,
    onUserInteraction: () -> Unit,
    onScrubbingChanged: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    val snapshot by rememberPlaybackTimeline(client.playbackStore.state)
    Column(modifier) {
        // 竖屏：细进度条紧贴控件上方
        PlayerTimelineControls(
            playbackState = client.playbackStore.state,
            compact = true,
            enabled = !guestLocked,
            showTimeRow = false,
            onSeek = { target ->
                if (client.watchRoomStore.state.value.role != "guest") client.playbackStore.seek(target)
            },
            onUserInteraction = onUserInteraction,
            onScrubbingChanged = onScrubbingChanged,
            modifier = Modifier.fillMaxWidth(),
        )

        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(
                onClick = {
                    onUserInteraction()
                    if (!guestLocked) {
                        if (state.playing) client.playbackStore.pause() else client.playbackStore.play()
                    }
                },
                enabled = !guestLocked,
                modifier = Modifier.size(34.dp),
            ) {
                Icon(
                    if (state.playing) Icons.Default.Pause else Icons.Default.PlayArrow,
                    contentDescription = if (state.playing) "暂停" else "播放",
                    tint = Color.White,
                    modifier = Modifier.size(22.dp),
                )
            }

            if (nextEpisode != null) {
                IconButton(
                    onClick = {
                        onUserInteraction()
                        onNextEpisode()
                    },
                    enabled = !guestLocked,
                    modifier = Modifier.size(32.dp),
                ) {
                    Icon(Icons.Default.SkipNext, "下一集", tint = Color.White, modifier = Modifier.size(20.dp))
                }
            }

            Box(
                modifier = Modifier
                    .weight(1f)
                    .padding(horizontal = 4.dp),
                contentAlignment = Alignment.CenterStart,
            ) {
                snapshot?.let { timeline ->
                    Text(
                        "${formatTime(timeline.positionSeconds)} / ${formatTime(timeline.durationSeconds)}",
                        color = Color.White.copy(alpha = 0.88f),
                        style = MaterialTheme.typography.labelSmall,
                        maxLines = 1,
                        softWrap = false,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }

            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                IconButton(
                    onClick = {
                        onUserInteraction()
                        onToggleDanmaku()
                    },
                    modifier = Modifier.size(32.dp),
                ) {
                    Icon(
                        if (danmakuEnabled) Icons.Default.ClosedCaption else Icons.Default.ClosedCaptionDisabled,
                        contentDescription = if (danmakuEnabled) "关闭弹幕" else "开启弹幕",
                        tint = if (danmakuEnabled) LightBlue else Color.White.copy(alpha = 0.7f),
                        modifier = Modifier.size(19.dp),
                    )
                }

                // 发送弹幕（弹弹play，与 web 端对齐）
                IconButton(
                    onClick = {
                        onUserInteraction()
                        onOpenSheet(SheetPanel.DANMU_SEND)
                    },
                    modifier = Modifier.size(32.dp),
                ) {
                    Icon(
                        Icons.AutoMirrored.Filled.Send,
                        contentDescription = "发送弹幕",
                        tint = Color.White.copy(alpha = 0.85f),
                        modifier = Modifier.size(17.dp),
                    )
                }

                Text(
                    qualityLabel,
                    color = Color.White.copy(alpha = 0.9f),
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    softWrap = false,
                    modifier = Modifier
                        .clip(RoundedCornerShape(8.dp))
                        .clickable {
                            onUserInteraction()
                            onOpenSheet(SheetPanel.QUALITY)
                        }
                        .padding(horizontal = 5.dp, vertical = 4.dp),
                )

                ModernGlassIconButton(
                    icon = Icons.Default.Fullscreen,
                    contentDescription = "全屏播放",
                    buttonSize = 32.dp,
                    iconSize = 18.dp,
                    onClick = onToggleOrientation,
                )
            }
        }
    }
}

/** 控制层隐藏时底边 1.5dp 极细进度指示线（Bilibili 风格）。 */
@Composable
internal fun CollapsedBottomProgressBar(
    playbackState: StateFlow<PlaybackViewState>,
    modifier: Modifier = Modifier,
) {
    val snapshot by rememberPlaybackTimeline(playbackState)
    val timeline = snapshot ?: return
    val max = timeline.durationSeconds.coerceAtLeast(1.0)
    val fraction = (timeline.positionSeconds / max).toFloat().coerceIn(0f, 1f)

    Box(
        modifier
            .fillMaxWidth()
            .height(2.dp)
            .background(Color.White.copy(alpha = 0.14f)),
    ) {
        Box(
            Modifier
                .fillMaxWidth(fraction)
                .fillMaxHeight()
                .background(LightBlue.copy(alpha = 0.78f)),
        )
    }
}

@Composable
internal fun PlayerTimelineControls(
    playbackState: StateFlow<PlaybackViewState>,
    compact: Boolean,
    enabled: Boolean,
    onSeek: (Double) -> Unit,
    onUserInteraction: () -> Unit,
    onScrubbingChanged: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
    inlineTimeRow: Boolean = false,
    showTimeRow: Boolean = true,
) {
    val snapshot by rememberPlaybackTimeline(playbackState)
    val timeline = snapshot ?: return
    var dragging by remember { mutableStateOf(false) }
    var scrubPosition by remember { mutableFloatStateOf(0f) }
    val cancelScrub = {
        dragging = false
        onScrubbingChanged(false)
    }
    val latestCancelScrub by rememberUpdatedState(cancelScrub)
    DisposableEffect(enabled, timeline.durationSeconds, timeline.session) {
        onDispose { latestCancelScrub() }
    }
    val position = if (dragging) scrubPosition.toDouble() else timeline.positionSeconds

    if (inlineTimeRow) {
        Row(
            modifier = modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                formatTime(position),
                color = Color.White,
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.Medium,
            )
            PlayerSeekBar(
                position = position,
                duration = timeline.durationSeconds,
                buffered = timeline.bufferedSeconds,
                enabled = enabled,
                gestureKey = timeline.session,
                onScrub = {
                    if (!dragging) {
                        dragging = true
                        onScrubbingChanged(true)
                    }
                    scrubPosition = it
                },
                onScrubEnd = {
                    dragging = false
                    onScrubbingChanged(false)
                    onUserInteraction()
                    if (enabled) onSeek(scrubPosition.toDouble())
                },
                onScrubCancel = cancelScrub,
                modifier = Modifier.weight(1f),
            )
            Text(
                formatTime(timeline.durationSeconds),
                color = Color.White.copy(alpha = 0.68f),
                style = MaterialTheme.typography.labelMedium,
            )
        }
    } else {
        Column(modifier.fillMaxWidth()) {
            if (showTimeRow) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text(
                        formatTime(position),
                        color = Color.White,
                        style = if (compact) MaterialTheme.typography.labelSmall else MaterialTheme.typography.labelMedium,
                        fontWeight = FontWeight.Medium,
                    )
                    Text(
                        formatTime(timeline.durationSeconds),
                        color = Color.White.copy(alpha = 0.65f),
                        style = if (compact) MaterialTheme.typography.labelSmall else MaterialTheme.typography.labelMedium,
                    )
                }
            }
            PlayerSeekBar(
                position = position,
                duration = timeline.durationSeconds,
                buffered = timeline.bufferedSeconds,
                enabled = enabled,
                gestureKey = timeline.session,
                onScrub = {
                    if (!dragging) {
                        dragging = true
                        onScrubbingChanged(true)
                    }
                    scrubPosition = it
                },
                onScrubEnd = {
                    dragging = false
                    onScrubbingChanged(false)
                    onUserInteraction()
                    if (enabled) onSeek(scrubPosition.toDouble())
                },
                onScrubCancel = cancelScrub,
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}

@Composable
private fun PlayerSeekBar(
    position: Double,
    duration: Double,
    buffered: Double,
    enabled: Boolean,
    gestureKey: Any,
    onScrub: (Float) -> Unit,
    onScrubEnd: () -> Unit,
    onScrubCancel: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val max = duration.toFloat().coerceAtLeast(1f)
    val playedFraction = (position.toFloat() / max).coerceIn(0f, 1f)
    val bufferedFraction = (buffered.toFloat() / max).coerceIn(playedFraction, 1f)
    var widthPx by remember { mutableIntStateOf(0) }
    var interacting by remember { mutableStateOf(false) }

    Box(
        modifier
            .height(22.dp)
            .onSizeChanged { widthPx = it.width }
            .pointerInput(enabled, max, gestureKey) {
                if (!enabled) return@pointerInput
                detectTapGestures { offset ->
                    if (widthPx > 0) {
                        onScrub((offset.x / widthPx).coerceIn(0f, 1f) * max)
                        onScrubEnd()
                    }
                }
            }
            .pointerInput(enabled, max, gestureKey) {
                if (!enabled) return@pointerInput
                try {
                    detectHorizontalDragGestures(
                        onDragStart = { offset ->
                            interacting = true
                            if (widthPx > 0) onScrub((offset.x / widthPx).coerceIn(0f, 1f) * max)
                        },
                        onHorizontalDrag = { change, _ ->
                            change.consume()
                            if (widthPx > 0) onScrub((change.position.x / widthPx).coerceIn(0f, 1f) * max)
                        },
                        onDragEnd = {
                            interacting = false
                            onScrubEnd()
                        },
                        onDragCancel = {
                            interacting = false
                            onScrubCancel()
                        },
                    )
                } finally {
                    if (interacting) {
                        interacting = false
                        onScrubCancel()
                    }
                }
            },
        contentAlignment = Alignment.CenterStart,
    ) {
        val trackHeight = if (interacting) 4.5.dp else 3.5.dp
        Box(
            Modifier
                .fillMaxWidth()
                .height(trackHeight)
                .clip(RoundedCornerShape(2.dp))
                .background(Color.White.copy(alpha = 0.22f)),
        )
        if (bufferedFraction > playedFraction) {
            Box(
                Modifier
                    .fillMaxWidth(bufferedFraction)
                    .height(trackHeight)
                    .clip(RoundedCornerShape(2.dp))
                    .background(Color.White.copy(alpha = 0.4f)),
            )
        }
        Box(
            Modifier
                .fillMaxWidth(playedFraction)
                .height(trackHeight)
                .clip(RoundedCornerShape(2.dp))
                .background(LightBlue),
        )
        val thumbSize = if (interacting) 16.dp else 13.dp
        Box(
            Modifier
                .align(Alignment.CenterStart)
                .offset { IntOffset((widthPx * playedFraction - thumbSize.toPx() / 2).roundToInt(), 0) }
                .size(thumbSize)
                .clip(CircleShape),
        ) {
            Image(
                painter = painterResource(R.drawable.seek_thumb_mascot),
                contentDescription = null,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
            )
        }
    }
}
