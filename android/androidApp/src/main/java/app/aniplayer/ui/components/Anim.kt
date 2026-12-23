package app.aniplayer.ui.components

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer

/**
 * 按压弹性缩放点击（Bilibili 卡片手感）：按住缩小、松开回弹。
 * 复用调用方的 interactionSource，卡片自身 clickable 仍由调用方组合。
 */
@Composable
fun Modifier.pressScale(
    interactionSource: MutableInteractionSource,
    pressedScale: Float = 0.96f,
): Modifier {
    val pressed by interactionSource.collectIsPressedAsState()
    val scale = animateFloatAsState(
        targetValue = if (pressed) pressedScale else 1f,
        animationSpec = spring(dampingRatio = 0.55f, stiffness = Spring.StiffnessMediumLow),
        label = "pressScale",
    )
    // 不再用已弃用的 Modifier.composed：状态在调用方组合内创建，缩放在图层相位读取，
    // 回弹动画逐帧只更新 graphicsLayer，不重组列表卡片。
    return graphicsLayer {
        scaleX = scale.value
        scaleY = scale.value
    }
}

/** 追番/收藏心形脉冲：状态翻转时小→大弹性回弹一次。 */
@Composable
fun rememberHeartPulse(trigger: Boolean): Float {
    val scale = remember { Animatable(1f) }
    LaunchedEffect(trigger) {
        scale.snapTo(0.65f)
        scale.animateTo(
            1f,
            spring(dampingRatio = Spring.DampingRatioMediumBouncy, stiffness = Spring.StiffnessMedium),
        )
    }
    return scale.value
}

