package app.aniplayer.ui.components

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.unit.dp

/** 加载中的微光扫过效果（亮/暗主题自适应，柔和不刺眼）。 */
private fun Modifier.shimmerMask(): Modifier = composed {
    val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
    val highlight = if (dark) {
        MaterialTheme.colorScheme.onSurface.copy(alpha = 0.09f)
    } else {
        Color.White.copy(alpha = 0.58f)
    }
    val transition = rememberInfiniteTransition(label = "shimmer")
    val shift by transition.animateFloat(
        initialValue = -1f,
        targetValue = 2f,
        animationSpec = infiniteRepeatable(tween(1200, easing = LinearEasing), RepeatMode.Restart),
        label = "shimmerShift",
    )
    background(
        Brush.linearGradient(
            0f to Color.Transparent,
            0.5f to highlight,
            1f to Color.Transparent,
            start = Offset(shift * 600f - 300f, 0f),
            end = Offset(shift * 600f, 200f),
        ),
    )
}

/** 骨架占位块：微光扫过的圆角矩形。 */
@Composable
fun ShimmerBox(modifier: Modifier, shape: Shape = RoundedCornerShape(10.dp)) {
    androidx.compose.material3.Surface(
        color = MaterialTheme.colorScheme.surfaceVariant,
        shape = shape,
        modifier = modifier.shimmerMask(),
    ) {}
}

/** 番剧卡骨架（片库/发现页加载占位，支持竖版海报与横版封面比例）。 */
@Composable
fun PosterCardSkeleton(aspectRatio: Float = 16 / 10f) {
    Column {
        ShimmerBox(Modifier.fillMaxWidth().aspectRatio(aspectRatio), RoundedCornerShape(16.dp))
        Spacer(Modifier.height(10.dp))
        ShimmerBox(Modifier.fillMaxWidth(0.88f).height(14.dp), RoundedCornerShape(7.dp))
        Spacer(Modifier.height(6.dp))
        ShimmerBox(Modifier.fillMaxWidth(0.52f).height(11.dp), RoundedCornerShape(6.dp))
    }
}

/** 横版行骨架。 */
@Composable
fun RowSkeleton() {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        ShimmerBox(Modifier.size(width = 96.dp, height = 60.dp), RoundedCornerShape(12.dp))
        Column(Modifier.padding(start = 12.dp).weight(1f)) {
            ShimmerBox(Modifier.fillMaxWidth(0.8f).height(14.dp), RoundedCornerShape(7.dp))
            Spacer(Modifier.height(6.dp))
            ShimmerBox(Modifier.fillMaxWidth(0.5f).height(11.dp), RoundedCornerShape(6.dp))
        }
    }
}

/** 封面底部渐变压暗（保证角标/文字在任意亮色封面上清晰可读）。 */
fun Modifier.coverScrim(): Modifier = background(
    Brush.verticalGradient(
        0f to Color.Transparent,
        0.55f to Color.Transparent,
        1f to Color.Black.copy(alpha = 0.42f),
    ),
)
