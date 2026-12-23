package app.aniplayer.ui.screens.player

import android.app.Activity
import android.content.Context
import android.media.AudioManager
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.VolumeOff
import androidx.compose.material.icons.automirrored.filled.VolumeUp
import androidx.compose.material.icons.filled.BrightnessLow
import androidx.compose.material.icons.filled.FastForward
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.playback.PLAYER_HOLD_RATE
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.shared.playback.PlayerHoldFastForwardController
import app.aniplayer.ui.components.formatTime
import app.aniplayer.ui.theme.LightBlue
import kotlinx.coroutines.delay
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.math.abs
import kotlin.math.roundToInt

/**
 * 视频区手势交互层：单击显隐控件、双击播放/暂停、长按倍速/跳秒快进、
 * 左侧上下滑调节亮度、右侧上下滑调节音量、横向滑动预览进度。
 * 所有检测器必须挂在同一个节点上，避免兄弟节点吞事件。
 */
@Composable
internal fun PlayerGestureLayer(
    client: AniPlayerClient,
    activity: Activity?,
    isScreenLocked: Boolean,
    roomRole: String?,
    brightness: Float,
    onBrightnessChange: (Float) -> Unit,
    holdRateActive: Boolean,
    onHoldRateActiveChange: (Boolean) -> Unit,
    holdFastForward: PlayerHoldFastForwardController,
    horizontalSeekPreview: MutableState<HorizontalSeekPreview?>,
    gestureHud: MutableState<GestureHudData?>,
    doubleTapFeedback: MutableState<DoubleTapFeedback?>,
    onToggleControls: () -> Unit,
    onToast: (String) -> Unit,
) {
    val context = LocalContext.current
    var dragSide by remember { mutableIntStateOf(0) }
    // pointerInput 键不随 brightness/holdRateActive 变化, 块内捕获的组合期参数
    // 是进屏时的旧值——亮度拖动曾因此无法累积（每次都从初值计算）。经
    // rememberUpdatedState 读取最新值。
    val currentBrightness by rememberUpdatedState(brightness)
    val currentHoldRateActive by rememberUpdatedState(holdRateActive)

    Box(
        Modifier
            .fillMaxSize()
            .pointerInput(isScreenLocked) {
                detectVerticalDragGestures(
                    onDragStart = { offset ->
                        val edgePx = 48.dp.toPx()
                        if (offset.x < edgePx || offset.x > size.width - edgePx) {
                            dragSide = -1
                        } else {
                            dragSide = if (offset.x < size.width / 2f) 1 else 2
                            val initial = if (dragSide == 1) {
                                currentBrightness
                            } else {
                                val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
                                val max = audioManager?.getStreamMaxVolume(AudioManager.STREAM_MUSIC) ?: 1
                                val current = audioManager?.getStreamVolume(AudioManager.STREAM_MUSIC) ?: 0
                                current.toFloat() / max.coerceAtLeast(1)
                            }
                            gestureHud.value = GestureHudData(
                                icon = if (dragSide == 1) Icons.Default.BrightnessLow else Icons.AutoMirrored.Filled.VolumeUp,
                                title = if (dragSide == 1) "屏幕亮度" else "媒体音量",
                                progress = initial,
                            )
                        }
                    },
                    onVerticalDrag = { _, dragAmount ->
                        when (dragSide) {
                            1 -> {
                                val nextBrightness = (currentBrightness - dragAmount / 900f).coerceIn(0.01f, 1f)
                                onBrightnessChange(nextBrightness)
                                activity?.window?.let { window ->
                                    val attrs = window.attributes
                                    attrs.screenBrightness = nextBrightness
                                    window.attributes = attrs
                                }
                                gestureHud.value = gestureHud.value?.copy(progress = nextBrightness)
                            }
                            2 -> {
                                val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
                                    ?: return@detectVerticalDragGestures
                                val max = audioManager.getStreamMaxVolume(AudioManager.STREAM_MUSIC).coerceAtLeast(1)
                                val current = audioManager.getStreamVolume(AudioManager.STREAM_MUSIC)
                                val next = (current + (-dragAmount / 900f * max).roundToInt()).coerceIn(0, max)
                                if (next != current) {
                                    audioManager.setStreamVolume(AudioManager.STREAM_MUSIC, next, 0)
                                }
                                gestureHud.value = gestureHud.value?.copy(
                                    icon = if (next == 0) Icons.AutoMirrored.Filled.VolumeOff else Icons.AutoMirrored.Filled.VolumeUp,
                                    progress = next.toFloat() / max,
                                )
                            }
                        }
                    },
                    onDragEnd = { dragSide = 0 },
                    onDragCancel = { dragSide = 0 },
                )
            }
            .pointerInput(isScreenLocked, roomRole) {
                detectHorizontalDragGestures(
                    onDragStart = { offset ->
                        val edgePx = 48.dp.toPx()
                        val current = client.playbackStore.state.value as? PlaybackViewState.Ready
                        if (client.watchRoomStore.state.value.role != "guest" && current != null && !current.buffering &&
                            offset.x > edgePx && offset.x < size.width - edgePx
                        ) {
                            val base = current.positionSeconds.toFloat()
                            val total = current.durationSeconds.toFloat().coerceAtLeast(1f)
                            horizontalSeekPreview.value = HorizontalSeekPreview(base, base, total)
                        }
                    },
                    onHorizontalDrag = { change, dragAmount ->
                        change.consume()
                        val preview = horizontalSeekPreview.value ?: return@detectHorizontalDragGestures
                        val current = client.playbackStore.state.value as? PlaybackViewState.Ready ?: return@detectHorizontalDragGestures
                        val total = current.durationSeconds.toFloat().coerceAtLeast(0f)
                        val target = (preview.targetSeconds + dragAmount / (size.width * 0.9f) * 90f)
                            .coerceIn(0f, total)
                        horizontalSeekPreview.value = preview.copy(targetSeconds = target, durationSeconds = total.coerceAtLeast(1f))
                    },
                    onDragEnd = {
                        val preview = horizontalSeekPreview.value ?: return@detectHorizontalDragGestures
                        horizontalSeekPreview.value = null
                        val target = preview.targetSeconds.toDouble()
                        val current = client.playbackStore.state.value as? PlaybackViewState.Ready ?: return@detectHorizontalDragGestures
                        if (client.watchRoomStore.state.value.role != "guest" && abs(target - current.positionSeconds) >= 1.0) {
                            client.playbackStore.seek(target)
                        }
                    },
                    onDragCancel = { horizontalSeekPreview.value = null },
                )
            }
            .pointerInput(isScreenLocked, roomRole) {
                detectTapGestures(
                    onTap = { onToggleControls() },
                    onDoubleTap = {
                        val current = client.playbackStore.state.value as? PlaybackViewState.Ready
                        if (isScreenLocked) return@detectTapGestures
                        if (roomRole == "guest") {
                            onToast("一起看中由房主控制播放")
                        } else if (current?.playing == true) {
                            client.playbackStore.pause()
                            doubleTapFeedback.value = DoubleTapFeedback(playing = false, tick = (doubleTapFeedback.value?.tick ?: 0) + 1)
                        } else {
                            client.playbackStore.play()
                            doubleTapFeedback.value = DoubleTapFeedback(playing = true, tick = (doubleTapFeedback.value?.tick ?: 0) + 1)
                        }
                    },
                )
            }
            // 长按快进检测器放在链尾（Main pass 最先收到事件）：静止长按到时即触发，
            // 无需再移动手指（旧 detectDragGesturesAfterLongPress 静止长按毫无反应）；
            // 按住期间消费全部事件，避免兄弟检测器把长按中的移动/抬起误判为拖动或点按。
            // 超时前不消费任何事件：快速横滑/竖滑仍由兄弟检测器正常接管。
            .pointerInput(isScreenLocked) {
                awaitEachGesture {
                    val down = awaitFirstDown(requireUnconsumed = false)
                    val downPosition = down.position
                    val cancelled = withTimeoutOrNull(viewConfiguration.longPressTimeoutMillis) {
                        var cancel = false
                        while (!cancel) {
                            val event = awaitPointerEvent()
                            val change = event.changes.firstOrNull { it.id == down.id }
                            cancel = change == null || !change.pressed || change.isConsumed ||
                                (change.position - downPosition).getDistance() > viewConfiguration.touchSlop
                        }
                        cancel
                    }
                    // withTimeoutOrNull 超时返回 null = 静止长按成立；提前返回 true = 让位拖动/点按
                    if (cancelled == null) {
                        val current = client.playbackStore.state.value as? PlaybackViewState.Ready
                        val started = client.watchRoomStore.state.value.role != "guest" &&
                            current != null && !current.buffering && !currentHoldRateActive
                        if (started && current != null) {
                            onHoldRateActiveChange(true)
                            holdFastForward.start(current)
                        }
                        try {
                            while (true) {
                                val event = awaitPointerEvent()
                                event.changes.forEach { it.consume() }
                                if (event.changes.none { it.pressed }) break
                            }
                        } finally {
                            if (started) {
                                onHoldRateActiveChange(false)
                                holdFastForward.stop()
                            }
                        }
                    }
                }
            },
    )
}

@Composable
internal fun HoldRateCapsule(
    visible: Boolean,
    skipMode: Boolean = false,
    modifier: Modifier = Modifier,
) {
    AnimatedVisibility(
        visible = visible,
        enter = fadeIn(),
        exit = fadeOut(),
        modifier = modifier,
    ) {
        Surface(
            shape = CircleShape,
            color = Color.Black.copy(alpha = 0.62f),
            modifier = Modifier.border(0.8.dp, LightBlue.copy(alpha = 0.45f), CircleShape),
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(5.dp),
            ) {
                Icon(Icons.Default.FastForward, null, tint = LightBlue, modifier = Modifier.size(15.dp))
                Text(
                    if (skipMode) "${PLAYER_HOLD_RATE}x 快进中" else "${PLAYER_HOLD_RATE}x 倍速快进中",
                    color = Color.White,
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }
    }
}

@Composable
internal fun DoubleTapFeedbackHud(
    feedback: MutableState<DoubleTapFeedback?>,
    modifier: Modifier = Modifier,
) {
    val current = feedback.value
    LaunchedEffect(current?.tick) {
        if (current != null) {
            delay(650)
            feedback.value = null
        }
    }
    AnimatedVisibility(
        visible = current != null,
        enter = fadeIn() + scaleIn(initialScale = 0.78f),
        exit = fadeOut() + scaleOut(targetScale = 1.12f),
        modifier = modifier,
    ) {
        current?.let { item ->
            Surface(
                shape = CircleShape,
                color = Color.Black.copy(alpha = 0.55f),
                modifier = Modifier
                    .size(56.dp)
                    .border(1.dp, Color.White.copy(alpha = 0.22f), CircleShape),
            ) {
                Box(contentAlignment = Alignment.Center) {
                    Icon(
                        if (item.playing) Icons.Default.PlayArrow else Icons.Default.Pause,
                        contentDescription = null,
                        tint = Color.White,
                        modifier = Modifier.size(28.dp),
                    )
                }
            }
        }
    }
}

/** Bilibili 风格横向拖动进度预览卡片：显示目标时间 / 总时长、快进/快退秒数和微型进度条。 */
@Composable
internal fun HorizontalSeekHud(
    preview: MutableState<HorizontalSeekPreview?>,
    modifier: Modifier = Modifier,
) {
    val current = preview.value ?: return
    val deltaSec = (current.targetSeconds - current.baseSeconds).roundToInt()
    val signPrefix = if (deltaSec >= 0) "+" else ""
    val ratio = (current.targetSeconds / current.durationSeconds.coerceAtLeast(1f)).coerceIn(0f, 1f)

    Surface(
        shape = RoundedCornerShape(14.dp),
        color = Color.Black.copy(alpha = 0.68f),
        modifier = modifier
            .padding(bottom = 72.dp)
            .width(196.dp)
            .border(0.8.dp, Color.White.copy(alpha = 0.16f), RoundedCornerShape(14.dp)),
    ) {
        Column(
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    formatTime(current.targetSeconds.toDouble()),
                    color = Color.White,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                )
                Text(
                    " / ${formatTime(current.durationSeconds.toDouble())}",
                    color = Color.White.copy(alpha = 0.65f),
                    style = MaterialTheme.typography.labelMedium,
                )
            }
            Spacer(Modifier.height(3.dp))
            Text(
                "$signPrefix${deltaSec}s",
                color = LightBlue,
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.SemiBold,
            )
            Spacer(Modifier.height(7.dp))
            Box(
                Modifier
                    .fillMaxWidth()
                    .height(3.dp)
                    .clip(RoundedCornerShape(2.dp))
                    .background(Color.White.copy(alpha = 0.22f)),
            ) {
                Box(
                    Modifier
                        .fillMaxWidth(ratio)
                        .fillMaxHeight()
                        .clip(RoundedCornerShape(2.dp))
                        .background(LightBlue),
                )
            }
        }
    }
}

/** 音量/亮度 HUD: State 在本组合内读取; 每次数据变化重置 1.1s 自动隐藏计时。 */
@Composable
internal fun GestureHudOverlay(
    hud: MutableState<GestureHudData?>,
    modifier: Modifier = Modifier,
) {
    val data = hud.value ?: return
    LaunchedEffect(data) {
        delay(1_100)
        hud.value = null
    }
    ModernGestureHud(
        icon = data.icon,
        title = data.title,
        progress = data.progress,
        modifier = modifier.alpha(0.88f),
    )
}

@Composable
private fun ModernGestureHud(
    icon: ImageVector,
    title: String,
    progress: Float,
    modifier: Modifier = Modifier,
) {
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = Color.Black.copy(alpha = 0.62f),
        modifier = modifier
            .width(126.dp)
            .border(0.8.dp, Color.White.copy(alpha = 0.14f), RoundedCornerShape(14.dp)),
    ) {
        Column(
            modifier = Modifier.padding(vertical = 10.dp, horizontal = 12.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Icon(
                icon,
                contentDescription = null,
                tint = LightBlue,
                modifier = Modifier.size(22.dp),
            )
            Spacer(Modifier.height(4.dp))
            Text(
                title,
                color = Color.White.copy(alpha = 0.92f),
                style = MaterialTheme.typography.labelSmall,
            )
            Spacer(Modifier.height(6.dp))
            Box(
                Modifier
                    .fillMaxWidth()
                    .height(4.dp)
                    .clip(RoundedCornerShape(2.dp))
                    .background(Color.White.copy(alpha = 0.2f)),
            ) {
                Box(
                    Modifier
                        .fillMaxWidth(progress.coerceIn(0f, 1f))
                        .fillMaxHeight()
                        .clip(RoundedCornerShape(2.dp))
                        .background(
                            Brush.horizontalGradient(
                                listOf(LightBlue, Color(0xFF8CE0FF)),
                            ),
                        ),
                )
            }
            Spacer(Modifier.height(5.dp))
            Text(
                "${(progress * 100).roundToInt()}%",
                color = Color.White.copy(alpha = 0.85f),
                style = MaterialTheme.typography.labelSmall,
            )
        }
    }
}
