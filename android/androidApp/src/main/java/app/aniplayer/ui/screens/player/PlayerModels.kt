package app.aniplayer.ui.screens.player

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.vector.ImageVector
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.model.WatchRoom
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.ui.theme.LightBlue

private fun PlaybackRequest.metadataTitle(meta: VideoMeta?): String? =
    meta?.takeIf { it.bangumiId == bangumiId && it.episode == episode }?.title?.takeIf(String::isNotBlank)

internal fun PlaybackRequest.seriesTitle(meta: VideoMeta?): String = title.ifBlank { metadataTitle(meta).orEmpty() }

/** Room labels can include an episode or an edition, and can arrive before its metadata.
 * The second overlay line already identifies the current episode. */
internal fun playerHeading(request: PlaybackRequest, room: WatchRoom?, meta: VideoMeta?): String {
    if (room == null || room.mediaKey != request.mediaKey) return request.seriesTitle(meta).ifBlank { "播放中" }
    return request.metadataTitle(meta) ?: room.name.ifBlank { request.title.ifBlank { "播放中" } }
}

internal enum class SheetPanel {
    NONE,
    EPISODES,
    QUICK_SETTINGS,
    DANMAKU,
    DANMU_SEND,
    WATCH_PARTY,
    QUALITY,
    SPEED,
}

internal enum class VideoAspectMode(val label: String) {
    FIT("适应"),
    FILL("铺满"),
    RATIO_16_9("16:9"),
    RATIO_4_3("4:3"),
}

/**
 * 竖屏视频容器宽高比：跟随实际画面/所选比例，不再固定 16:9。
 * 旧固定 16:9 容器会把 4:3 老番左右留黑边、把宽银幕电影上下留黑边，
 * 画面面积被白白浪费；容器贴合画面后详情页上移、有效画面更大。
 * FIT 模式夹在 [1.0, 2.4]：极端竖屏源不至于把详情页挤出屏幕，
 * 超宽源也不至于把视频压成一条缝。元数据缺失回落 16:9。
 */
internal fun portraitContainerAspect(mode: VideoAspectMode, metaWidth: Int?, metaHeight: Int?): Float {
    val fallback = 16f / 9f
    return when (mode) {
        VideoAspectMode.FIT -> {
            val w = metaWidth?.takeIf { it > 0 }
            val h = metaHeight?.takeIf { it > 0 }
            if (w != null && h != null) (w.toFloat() / h.toFloat()).coerceIn(1f, 2.4f) else fallback
        }
        VideoAspectMode.FILL -> fallback
        VideoAspectMode.RATIO_16_9 -> fallback
        VideoAspectMode.RATIO_4_3 -> 4f / 3f
    }
}

internal val SPEEDS = listOf(0.5f, 0.75f, 1.0f, 1.25f, 1.5f, 2.0f, 3.0f)

internal val FrostedGlassBg = Color(0xE614181D)
internal val OverlayControlBg = Color(0x66000000)
internal val AccentGlow: Color get() = LightBlue
internal val ChipActiveBg: Color get() = LightBlue.copy(alpha = 0.22f)

internal data class FrozenPlaybackFrame(
    val ready: PlaybackViewState.Ready,
    val frame: ImageBitmap,
)

/** 横向拖动微调的预览数据: 拖动帧只写这份 State, 由 [HorizontalSeekHud] 独立消费。 */
internal data class HorizontalSeekPreview(
    val baseSeconds: Float,
    val targetSeconds: Float,
    val durationSeconds: Float,
)

/** 音量/亮度拖动的 HUD 数据: 同样由 [GestureHudOverlay] 独立消费, 不订阅整页。 */
internal data class GestureHudData(
    val icon: ImageVector,
    val title: String,
    val progress: Float,
)

/** 双击播放/暂停的居中瞬时反馈图标。 */
internal data class DoubleTapFeedback(
    val playing: Boolean,
    val tick: Int,
)
