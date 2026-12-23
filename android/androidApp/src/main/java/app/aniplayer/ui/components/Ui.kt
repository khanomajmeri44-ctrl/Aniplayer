package app.aniplayer.ui.components

import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.runtime.Composable
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.progressBarRangeInfo
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import app.aniplayer.ui.theme.LightBlue
import coil3.request.crossfade
import app.aniplayer.ui.theme.ScoreOrange
import app.aniplayer.ui.theme.StatusDownloading
import app.aniplayer.ui.theme.StatusLanded
import app.aniplayer.ui.theme.StatusMissing
import app.aniplayer.ui.theme.StatusUpcoming
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ErrorOutline
import androidx.compose.material3.Icon
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource

/** 状态胶囊：已落盘/下载中/缺失/未播（带语义圆点与细腻描边）。 */
@Composable
fun StatusChip(status: String, modifier: Modifier = Modifier) {
    val (label, color) = when (status) {
        "complete", "ok" -> "已落盘" to StatusLanded
        "downloading" -> "下载中" to StatusDownloading
        "missing" -> "缺失" to StatusMissing
        "partial" -> "部分就绪" to StatusLanded
        "upcoming", "not_aired" -> "未播出" to StatusUpcoming
        else -> "状态未知" to StatusUpcoming
    }
    val upcoming = color == StatusUpcoming
    val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
    val foreground = when {
        upcoming -> MaterialTheme.colorScheme.onSurfaceVariant
        color == StatusDownloading -> if (dark) Color(0xFF8BDFB7) else Color(0xFF1E7E5F)
        color == StatusMissing -> if (dark) Color(0xFFF2A5BB) else Color(0xFFAE4262)
        else -> if (dark) Color(0xFF8ACDF3) else Color(0xFF087DAF)
    }
    Row(
        modifier = modifier
            .clip(RoundedCornerShape(50))
            .background(if (upcoming) Color.Transparent else color.copy(alpha = if (dark) 0.16f else 0.12f))
            .border(
                width = 0.5.dp,
                color = if (upcoming) MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.7f) else color.copy(alpha = 0.28f),
                shape = RoundedCornerShape(50),
            )
            .padding(horizontal = 8.dp, vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        if (!upcoming) {
            Box(Modifier.size(5.dp).clip(CircleShape).background(foreground))
        }
        Text(label, color = foreground, style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.SemiBold)
    }
}

/** 细进度条：淡蓝填充，用于观看/下载进度。 */
@Composable
fun ThinProgress(ratio: Double, modifier: Modifier = Modifier, color: Color = LightBlue) {
    val progress = if (ratio.isFinite()) ratio.coerceIn(0.0, 1.0).toFloat() else 0f
    val animated by androidx.compose.animation.core.animateFloatAsState(
        targetValue = progress,
        animationSpec = androidx.compose.animation.core.tween(200, easing = androidx.compose.animation.core.FastOutSlowInEasing),
        label = "thinProgress",
    )
    Box(
        modifier
            .fillMaxWidth()
            .height(5.dp)
            .semantics { progressBarRangeInfo = ProgressBarRangeInfo(progress, 0f..1f) }
            .clip(RoundedCornerShape(50))
            .background(MaterialTheme.colorScheme.surfaceContainerHighest.copy(alpha = 0.78f)),
    ) {
        Box(
            Modifier
                .fillMaxWidth(animated)
                .height(5.dp)
                .clip(RoundedCornerShape(50))
                .background(color),
        )
    }
}

@Composable
fun RatingText(score: Double?, total: Int?, modifier: Modifier = Modifier) {
    if (score == null) return
    Text(
        text = buildString {
            append("★ ")
            append(if (score % 1.0 == 0.0) score.toInt() else score)
            total?.let { append(" · ").append(it).append(" 人") }
        },
        color = ScoreOrange,
        style = MaterialTheme.typography.labelMedium,
        fontWeight = FontWeight.Bold,
        modifier = modifier,
    )
}

@Composable
fun CenteredProgress(text: String, modifier: Modifier = Modifier) = Box(modifier, contentAlignment = Alignment.Center) {
    Column(horizontalAlignment = Alignment.CenterHorizontally) {
        CircularProgressIndicator()
        Text(text, modifier = Modifier.padding(top = 12.dp))
    }
}

@Composable
fun EmptyState(
    text: String,
    action: String? = null,
    onClick: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
    illustrationPath: String = "/static/empty-state.png",
    illustrationRes: Int? = null,
) = Box(modifier, contentAlignment = Alignment.Center) {
    Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.padding(24.dp)) {
        // 素材：static/ 下插画（服务器不存在时自动整块隐藏，回退到 ✦）。
        var illustrationReady by remember { mutableStateOf(false) }
        // 插画轻浮动：缓慢上下位移，让空态页面有"呼吸感"。
        val floatOffset = rememberInfiniteTransition(label = "emptyFloat").animateFloat(
            initialValue = -5f,
            targetValue = 5f,
            animationSpec = infiniteRepeatable(tween(2600, easing = FastOutSlowInEasing), RepeatMode.Reverse),
            label = "emptyFloatOffset",
        )
        if (illustrationRes != null) {
            // 内置插画资源：离线可用，不依赖服务器 /static 资产。
            Image(
                painter = painterResource(illustrationRes),
                contentDescription = null,
                contentScale = ContentScale.Crop,
                modifier = Modifier
                    .padding(bottom = 6.dp)
                    .width(240.dp)
                    .height(150.dp)
                    .clip(RoundedCornerShape(20.dp))
                    .graphicsLayer { translationY = floatOffset.value },
            )
        } else coil3.compose.AsyncImage(
            model = coil3.request.ImageRequest.Builder(androidx.compose.ui.platform.LocalContext.current)
                .data(app.aniplayer.ui.screens.ActiveServerBase.baseUrl.let { base ->
                    java.net.URI(base).resolve(illustrationPath).toString()
                })
                .crossfade(true)
                .build(),
            contentDescription = null,
            onSuccess = { illustrationReady = true },
            onError = { illustrationReady = false },
            modifier = Modifier
                .padding(bottom = if (illustrationReady) 6.dp else 0.dp)
                .height(if (illustrationReady) 150.dp else 0.dp)
                .graphicsLayer { translationY = floatOffset.value },
        )
        if (illustrationRes == null && !illustrationReady) {
            Text("✦", color = LightBlue, style = MaterialTheme.typography.headlineMedium)
        }
        Text(
            text,
            textAlign = TextAlign.Center,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(top = 10.dp),
        )
        if (action != null && onClick != null) {
            TonalActionPill(
                label = action,
                onClick = onClick,
                emphasized = true,
                modifier = Modifier.padding(top = 16.dp),
            )
        }
    }
}

@Composable
fun ErrorBanner(message: String, modifier: Modifier = Modifier) {
    if (message.isBlank()) return
    Surface(
        color = MaterialTheme.colorScheme.errorContainer.copy(alpha = 0.72f),
        shape = RoundedCornerShape(14.dp),
        border = BorderStroke(0.75.dp, MaterialTheme.colorScheme.error.copy(alpha = 0.28f)),
        modifier = modifier.fillMaxWidth(),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Icon(
                Icons.Default.ErrorOutline,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.error,
                modifier = Modifier.size(18.dp),
            )
            Text(
                message,
                color = MaterialTheme.colorScheme.onErrorContainer,
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.weight(1f),
            )
        }
    }
}

@Composable
fun LinearProgressLabeled(ratio: Double, label: String? = null, modifier: Modifier = Modifier, color: Color = MaterialTheme.colorScheme.primary) {
    Column(modifier.fillMaxWidth()) {
        LinearProgressIndicator(
            progress = { if (ratio.isFinite()) ratio.coerceIn(0.0, 1.0).toFloat() else 0f },
            color = color,
            trackColor = MaterialTheme.colorScheme.surfaceVariant,
            modifier = Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(50)),
        )
        if (label != null) {
            Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 4.dp))
        }
    }
}

/** 简易尺寸格式化（下载面板）。 */
fun formatBytes(value: Double): String {
    if (!value.isFinite() || value <= 0) return "大小未知"
    val units = listOf("B", "KB", "MB", "GB", "TB")
    var amount = value
    var unit = 0
    while (amount >= 1024 && unit < units.lastIndex) {
        amount /= 1024
        unit += 1
    }
    return if (unit == 0 || amount >= 10) "%.0f %s".format(amount, units[unit]) else "%.1f %s".format(amount, units[unit])
}

fun formatTime(seconds: Double): String {
    val total = seconds.coerceAtLeast(0.0).toInt()
    val hours = total / 3600
    val minutes = (total % 3600) / 60
    val secs = total % 60
    return if (hours > 0) "%d:%02d:%02d".format(hours, minutes, secs) else "%02d:%02d".format(minutes, secs)
}

/** 行内集缩略图: 追加低宽度档参数, 响应体从几十 KB 降到几 KB(服务端 0.6.4 起支持)。 */
internal fun smallThumbnailUrl(value: String?, width: Int = 288): String? {
    if (value.isNullOrBlank()) return null
    return value + (if ('?' in value) "&width=" else "?width=") + width
}


