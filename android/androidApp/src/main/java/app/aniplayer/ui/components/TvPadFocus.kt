package app.aniplayer.ui.components

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.foundation.border
import androidx.compose.foundation.focusable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.unit.dp
import androidx.compose.ui.zIndex
import app.aniplayer.ui.theme.LocalAdaptiveLayout
import app.aniplayer.ui.theme.ThemeState

/**
 * TV 遥控器 / 平板外接键盘焦点高亮修饰符：
 * - 非焦点态零视觉开销，不改变手机端既有外观
 * - 获得方向键/Tab 焦点时平滑放大（默认 TV 1.04x / Pad 1.02x）并绘制高对比发光焦点框，支持自定义主题精细覆盖
 */
fun Modifier.tvFocusHighlight(
    shape: Shape = RoundedCornerShape(16.dp),
    interactionSource: MutableInteractionSource? = null,
    enabled: Boolean = true,
    tvScale: Float = 1.04f,
    padScale: Float = 1.02f,
): Modifier = composed {
    if (!enabled) return@composed this
    val adaptive = LocalAdaptiveLayout.current
    val palette = ThemeState.palette
    val source = interactionSource ?: remember { MutableInteractionSource() }
    val focused by source.collectIsFocusedAsState()
    val resolvedTvScale = palette.tvFocusScale?.coerceIn(1.01f, 1.08f) ?: tvScale
    val targetScale = when {
        !focused -> 1f
        adaptive.isTv -> resolvedTvScale
        adaptive.isPad -> padScale
        else -> 1.015f
    }
    val scale by animateFloatAsState(
        targetValue = targetScale,
        animationSpec = spring(dampingRatio = 0.78f, stiffness = 480f),
        label = "tvFocusScale",
    )
    val ringColor = palette.tvFocusColor ?: MaterialTheme.colorScheme.primary
    val outerGlow = palette.tvFocusGlow ?: MaterialTheme.colorScheme.secondary
    val ringWidth = palette.tvFocusWidthDp?.coerceIn(2f, 5f)?.dp ?: if (adaptive.isTv) 3.dp else 2.dp

    this
        .zIndex(if (focused) 2f else 0f)
        .graphicsLayer {
            scaleX = scale
            scaleY = scale
        }
        .then(
            if (focused) {
                Modifier
                    .shadow(
                        elevation = if (adaptive.isTv) 14.dp else 8.dp,
                        shape = shape,
                        ambientColor = outerGlow,
                        spotColor = outerGlow,
                    )
                    .border(ringWidth, ringColor, shape)
            } else {
                Modifier
            },
        )
}

/**
 * 为原本仅支持 clickable 或容器类元素快速补齐焦点感知（供按钮、筛选胶囊、列表行复用）。
 */
@Composable
fun rememberFocusInteractionSource(): MutableInteractionSource = remember { MutableInteractionSource() }

/** 仅用于不需要 clickable 但希望可接收方向键焦点的占位容器。 */
fun Modifier.tvFocusableTarget(
    interactionSource: MutableInteractionSource,
    enabled: Boolean = true,
): Modifier = this.focusable(enabled = enabled, interactionSource = interactionSource)
