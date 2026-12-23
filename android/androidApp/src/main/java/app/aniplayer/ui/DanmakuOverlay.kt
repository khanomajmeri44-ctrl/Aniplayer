package app.aniplayer.ui

import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.offset
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.structuralEqualityPolicy
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.aniplayer.shared.model.DanmakuComment
import app.aniplayer.shared.model.DanmakuSettings
import app.aniplayer.ui.playback.frameDeltaSeconds
import kotlinx.coroutines.isActive
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.roundToInt

/** Frame-loop clock drift shared by the two main-thread coroutines; never read in composition. */
private class DanmakuDrift { var seconds: Float = 0f }

private const val FIXED_VISIBLE_SECONDS = 4.0
private const val TRAVEL_SECONDS = 10.0
private const val SECONDS_PER_LANE_SP = 24

/**
 * 弹幕渲染层（流畅度深度优化版）。
 *
 * 时间轴 = 协调器回报的绝对进度 + 播放中由帧时钟推进的本地增量；seek 超 1.5s 时整轴对齐。
 * 每帧工作只发生在 placement/绘制相位：
 * - 可见弹幕集合按时间窗二分定位（sorted 升序，O(log n)+窗口长度，不再每帧全量过滤）；
 * - 连续位移在 `Modifier.offset { }` 内读取帧时间轴状态，不触发重组。
 */
@Composable
fun DanmakuOverlay(
    comments: List<DanmakuComment>,
    positionSeconds: Double,
    playing: Boolean,
    playbackRate: Float,
    enabled: Boolean,
    settings: DanmakuSettings,
    modifier: Modifier = Modifier,
    fontFamily: FontFamily? = null,
    whiteStroke: Boolean = false,
    /** Called after actual text drawing, distinct from dataset/engine readiness. */
    onCommentDrawn: (() -> Unit)? = null,
) {
    if (!enabled || comments.isEmpty()) return

    val timeline = remember { mutableFloatStateOf(0f) }
    // 漂移量只在帧循环内部读写、组合期从不读取：不能用 State（否则每帧一次
    // 快照写入/失效，60Hz 空转）。两个协程都在主线程，普通可变持有器即可。
    val drift = remember { DanmakuDrift() }
    val lastReported = remember { mutableFloatStateOf(positionSeconds.toFloat()) }

    // 帧循环只在播放中运行：暂停时持续请求帧只会空转耗电。
    // 进入循环首帧只建立基线（lastFrameNanos=0 哨兵），避免暂停期间累积的
    // 时钟差在恢复播放瞬间把时间轴推飞。
    LaunchedEffect(playing, playbackRate) {
        if (!playing) return@LaunchedEffect
        var lastFrameNanos = 0L
        while (isActive) {
            withFrameNanos { now ->
                drift.seconds += frameDeltaSeconds(lastFrameNanos, now, playbackRate)
                lastFrameNanos = now
                timeline.floatValue = lastReported.floatValue + drift.seconds
            }
        }
    }
    LaunchedEffect(positionSeconds) {
        lastReported.floatValue = positionSeconds.toFloat()
        drift.seconds = 0f
        // 暂停中帧循环已停：seek 后立即对齐时间轴，弹幕位置不滞后
        timeline.floatValue = lastReported.floatValue
    }

    val density = androidx.compose.ui.platform.LocalDensity.current
    val laneHeightDp = (SECONDS_PER_LANE_SP * settings.fontScale).dp
    val maxLanes = max(2, (settings.displayArea * 100 / SECONDS_PER_LANE_SP / 3.0).toInt().coerceIn(2, 10))
    val fontSize = (17 * settings.fontScale).sp
    val travelSeconds = TRAVEL_SECONDS / max(0.5, settings.speed)
    val alpha = settings.opacity.coerceIn(0.2, 1.0).toFloat()
    val densityFactor = when (settings.density) {
        "sparse" -> 1.8
        "more" -> 0.7
        "dense" -> 0.45
        else -> 1.0
    }
    val laneModulus = max(1, (maxLanes * densityFactor).toInt().coerceIn(1, 14))

    val sorted = remember(comments) { comments.sortedBy { it.time } }
    val colors = remember(comments) {
        HashMap<String, Color>(sorted.size * 2).also { map ->
            sorted.forEach { map[it.color] = parseDanmakuColor(it.color) }
        }
    }

    // 可见集：derivedStateOf 按 timeline 状态重算——必须用 by 委托在组合期读取，
    // 否则 remember 只缓存创建瞬间的列表快照，时间轴推进后永不更新，弹幕整体
    // 冻结并随年龄增长堆在左上角（0.7.x 概率卡住的真正根因）。
    // 窗口定位用二分：sorted 升序，可见窗口 = [now-maxWindow, now] 的连续区间，
    // 每帧成本 O(log n) + 窗口内条目，而非对整条弹幕轴做全量过滤。
    val visible by remember(sorted, settings.showFixed, settings.showScrolling, travelSeconds, alpha) {
        derivedStateOf(structuralEqualityPolicy()) {
            val now = timeline.floatValue
            val maxWindow = max(travelSeconds, FIXED_VISIBLE_SECONDS)
            val from = now - maxWindow
            var lo = 0
            var hi = sorted.size
            while (lo < hi) {
                val mid = (lo + hi) ushr 1
                if (sorted[mid].time < from) lo = mid + 1 else hi = mid
            }
            val result = ArrayList<DanmakuComment>(32)
            var index = lo
            while (index < sorted.size && sorted[index].time <= now) {
                val comment = sorted[index]
                val age = now - comment.time
                val include = when (comment.mode) {
                    "top", "bottom" -> settings.showFixed && age <= FIXED_VISIBLE_SECONDS
                    else -> settings.showScrolling && age <= travelSeconds
                }
                if (include) result.add(comment)
                index++
            }
            result
        }
    }

    BoxWithConstraints(
        modifier.fillMaxSize().drawWithContent {
            drawContent()
            // One callback per frame instead of one per visible comment.
            if (visible.isNotEmpty()) onCommentDrawn?.invoke()
        },
    ) {
        val widthDp = maxWidth
        // 稳定车道：按 cid 哈希分配而非可见列表下标——下标随弹幕进出窗口整体
        // 漂移，会让所有弹幕跳车道互相叠压（左上角堆砌的根因）。
        val laneOf = remember(sorted, laneModulus) {
            HashMap<Long, Int>(sorted.size * 2).also { map ->
                sorted.forEach { map[it.cid] = abs(it.cid.hashCode()) % laneModulus }
            }
        }
        // 基础样式按可见集重组周期构建一次，逐条只 copy 颜色
        val baseStyle = TextStyle(
            fontSize = fontSize,
            fontWeight = FontWeight.Bold,
            fontFamily = fontFamily,
        )
        // 必须按 cid 分组 key：可见集每进出窗口几条弹幕时，无 key 会让每个
        // DanmakuText 的槽位整体错位、全部文本重新排版（密集弹幕期掉帧主因）。
        visible.forEach { comment ->
            key(comment.cid) {
                val fixed = comment.mode == "top" || comment.mode == "bottom"
                val lane = laneOf[comment.cid] ?: 0
                val style = baseStyle.copy(color = (colors[comment.color] ?: Color.White).copy(alpha = alpha))
                if (fixed) {
                    DanmakuText(
                        comment.text,
                        style = style,
                        whiteStroke = whiteStroke,
                        modifier = Modifier
                            .align(if (comment.mode == "top") Alignment.TopCenter else Alignment.BottomCenter)
                            .offset(y = (laneHeightDp * lane)),
                    )
                } else {
                    // 文本宽度按字数近似；位移在 placement 相位读取帧时间轴状态，不触发重组。
                    val textWidthDp = (comment.text.length * settings.fontScale * 11).dp
                    DanmakuText(
                        comment.text,
                        style = style,
                        whiteStroke = whiteStroke,
                        modifier = Modifier
                            .align(Alignment.TopStart)
                            .offset {
                                val agePx = (timeline.floatValue - comment.time).toFloat() / travelSeconds.toFloat()
                                val x = widthDp.toPx() - agePx.coerceIn(0f, 1f) * (widthDp.toPx() + textWidthDp.toPx())
                                IntOffset(x.roundToInt(), (laneHeightDp * lane).toPx().roundToInt())
                            },
                    )
                }
            }
        }
    }
}

private fun parseDanmakuColor(value: String): Color = runCatching {
    val rgb = value.removePrefix("#").toLong(16)
    Color((rgb shr 16 and 0xFF).toInt(), (rgb shr 8 and 0xFF).toInt(), (rgb and 0xFF).toInt())
}.getOrDefault(Color.White)

/**
 * 弹幕文本：白色描边开启时用「描边层 + 填充层」叠加绘制——Compose 的
 * drawStyle=Stroke 只画空心轮廓，单独使用会让弹幕变成空心字；两层叠加
 * 才是常见的描边效果（白色轮廓垫底，原色填充盖在上层）。
 */
@Composable
private fun DanmakuText(
    text: String,
    style: TextStyle,
    whiteStroke: Boolean,
    modifier: Modifier = Modifier,
) {
    if (!whiteStroke) {
        Text(text, style = style, maxLines = 1, modifier = modifier)
        return
    }
    val strokeWidth = with(androidx.compose.ui.platform.LocalDensity.current) { 2.5.dp.toPx() }
    androidx.compose.foundation.layout.Box(modifier) {
        Text(
            text,
            style = style.copy(
                drawStyle = androidx.compose.ui.graphics.drawscope.Stroke(
                    width = strokeWidth,
                    join = androidx.compose.ui.graphics.StrokeJoin.Round,
                ),
            ),
            color = Color.White,
            maxLines = 1,
            modifier = Modifier.matchParentSize(),
        )
        Text(text, style = style, maxLines = 1)
    }
}
