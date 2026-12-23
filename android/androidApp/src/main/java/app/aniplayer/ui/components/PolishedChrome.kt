package app.aniplayer.ui.components

import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import app.aniplayer.ui.theme.GlassMaterial
import app.aniplayer.ui.theme.ThemeState
import app.aniplayer.ui.theme.liquidGlass
import app.aniplayer.ui.theme.liquidGlassSpecularOverlay

/**
 * 柔和的顶部氛围光晕：随当前主题色与明暗模式自适应，让页面拥有通透的淡蓝液态呼吸感，
 * 同时不降低正文与卡片的对比度。
 */
@Composable
fun Modifier.pageAtmosphericBackdrop(): Modifier {
    val scheme = MaterialTheme.colorScheme
    val palette = ThemeState.palette
    val dark = scheme.background.luminance() < 0.3f
    val glowBase = palette.bgGradient ?: scheme.primary
    val topAlpha = palette.glowStrength?.coerceIn(0f, 1f)?.let { it * 0.32f } ?: if (dark) 0.13f else 0.14f
    val sideAlpha = palette.glowStrength?.coerceIn(0f, 1f)?.let { it * 0.15f } ?: 0.06f
    val topGlow = glowBase.copy(alpha = topAlpha)
    val sideGlow = (palette.bgGradient ?: scheme.secondary).copy(alpha = sideAlpha)
    val bg = scheme.background
    return drawBehind {
        drawRect(bg)
        if (topAlpha > 0.001f) {
            val radius = size.width * 0.95f
            drawRect(
                brush = Brush.radialGradient(
                    colors = listOf(topGlow, Color.Transparent),
                    center = Offset(size.width * 0.85f, size.height * 0.02f),
                    radius = radius.coerceAtLeast(1f),
                ),
            )
        }
        if (sideAlpha > 0.001f) {
            drawRect(
                brush = Brush.radialGradient(
                    colors = listOf(sideGlow, Color.Transparent),
                    center = Offset(size.width * 0.12f, size.height * 0.12f),
                    radius = (size.width * 0.75f).coerceAtLeast(1f),
                ),
            )
        }
    }
}

/** 卡片细腻描边：亮/暗色均保持克制清晰的轮廓层次，支持自定义主题描边宽度与颜色。 */
@Composable
fun cardHairlineBorder(alpha: Float = 0.65f): BorderStroke {
    val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
    val palette = ThemeState.palette
    val borderColor = palette.border ?: MaterialTheme.colorScheme.outlineVariant
    return BorderStroke(
        width = ThemeState.borderWidth(0.75f),
        color = borderColor.copy(alpha = if (palette.border != null) 0.85f else if (dark) alpha * 0.75f else alpha),
    )
}

/** 柔和圆角图标徽章：用于设置项、账户绑定、任务卡片、AI 建议卡等统一视觉锚点。 */
@Composable
fun SoftIconBadge(
    icon: ImageVector,
    modifier: Modifier = Modifier,
    tint: Color = MaterialTheme.colorScheme.secondary,
    containerColor: Color = MaterialTheme.colorScheme.primary.copy(alpha = 0.13f),
    size: Dp = 40.dp,
    iconSize: Dp = 20.dp,
    cornerRadius: Dp = 12.dp,
    contentDescription: String? = null,
) {
    Box(
        modifier = modifier
            .size(size)
            .clip(RoundedCornerShape(cornerRadius))
            .background(containerColor),
        contentAlignment = Alignment.Center,
    ) {
        Icon(icon, contentDescription = contentDescription, tint = tint, modifier = Modifier.size(iconSize))
    }
}

/** 顶栏圆形质感操作按钮：保留 48dp 触控区，视觉为 40dp 柔光圆钮。 */
@Composable
fun HeaderCircleButton(
    icon: ImageVector,
    contentDescription: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    tint: Color = MaterialTheme.colorScheme.onSurface,
) {
    val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
    val glass = ThemeState.liquidGlass
    Box(
        modifier = modifier.size(48.dp),
        contentAlignment = Alignment.Center,
    ) {
        Surface(
            onClick = onClick,
            enabled = enabled,
            shape = CircleShape,
            color = if (glass) Color.Transparent else MaterialTheme.colorScheme.surface,
            border = if (glass) null else cardHairlineBorder(0.75f),
            shadowElevation = if (dark || glass) 0.dp else 1.5.dp,
            modifier = Modifier
                .size(40.dp)
                .then(
                    if (glass) {
                        Modifier
                            .shadow(
                                elevation = if (dark) 6.dp else 8.dp,
                                shape = CircleShape,
                                ambientColor = Color.Black.copy(alpha = if (dark) 0.45f else 0.16f),
                                spotColor = Color.Black.copy(alpha = if (dark) 0.55f else 0.18f),
                                clip = false,
                            )
                            .liquidGlass(20.dp, shapeOverride = CircleShape, material = GlassMaterial.Clear)
                    } else Modifier,
                ),
        ) {
            Box(contentAlignment = Alignment.Center) {
                Icon(
                    imageVector = icon,
                    contentDescription = contentDescription,
                    tint = if (enabled) tint else tint.copy(alpha = 0.38f),
                    modifier = Modifier.size(20.dp),
                )
            }
        }
    }
}

/** 分段胶囊页签（用于「我的：账户 / 设置」等顶部分段切换），带弹簧滑块动效。 */
@Composable
fun SegmentedTabBar(
    labels: List<String>,
    selectedIndex: Int,
    onSelect: (Int) -> Unit,
    modifier: Modifier = Modifier,
) {
    val scheme = MaterialTheme.colorScheme
    val dark = scheme.surface.luminance() < 0.3f
    val glass = ThemeState.liquidGlass
    val trackShape = RoundedCornerShape(if (glass) 22.dp else 16.dp)
    val thumbShape = RoundedCornerShape(if (glass) 18.dp else 12.dp)
    BoxWithConstraints(
        modifier = modifier
            .fillMaxWidth()
            .height(48.dp)
            .then(
                if (glass) {
                    Modifier.liquidGlass(22.dp, shapeOverride = trackShape, material = GlassMaterial.Regular)
                } else {
                    Modifier
                        .clip(trackShape)
                        .background(scheme.surfaceContainerHigh.copy(alpha = if (dark) 0.78f else 0.85f))
                        .border(0.75.dp, scheme.outlineVariant.copy(alpha = 0.55f), trackShape)
                },
            )
            .padding(4.dp),
    ) {
        val count = labels.size.coerceAtLeast(1)
        val itemWidth = maxWidth / count
        val offsetX by animateDpAsState(
            targetValue = itemWidth * selectedIndex.coerceIn(0, count - 1),
            animationSpec = spring(dampingRatio = if (glass) 0.72f else 0.82f, stiffness = Spring.StiffnessMedium),
            label = "segmentedOffset",
        )
        val density = LocalDensity.current
        Box(
            Modifier
                .graphicsLayer { translationX = with(density) { offsetX.toPx() } }
                .width(itemWidth)
                .fillMaxHeight()
                .shadow(if (dark || glass) 0.dp else 2.dp, thumbShape, clip = false)
                .clip(thumbShape)
                .background(
                    if (glass) {
                        if (dark) scheme.primary.copy(alpha = 0.28f) else Color.White.copy(alpha = 0.78f)
                    } else {
                        scheme.surfaceBright
                    },
                )
                .then(
                    if (glass) {
                        Modifier.liquidGlassSpecularOverlay(thumbShape, dark = dark, rimWidth = 1.2.dp)
                    } else {
                        Modifier.border(0.5.dp, scheme.outlineVariant.copy(alpha = if (dark) 0.5f else 0.35f), thumbShape)
                    },
                ),
        )
        Row(Modifier.fillMaxSize(), verticalAlignment = Alignment.CenterVertically) {
            labels.forEachIndexed { index, label ->
                val selected = index == selectedIndex
                val textColor by animateColorAsState(
                    targetValue = if (selected) scheme.onSurface else scheme.onSurfaceVariant,
                    animationSpec = tween(160),
                    label = "segmentedColor",
                )
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxHeight()
                        .clip(thumbShape)
                        .selectable(
                            selected = selected,
                            role = Role.Tab,
                            interactionSource = remember { MutableInteractionSource() },
                            indication = null,
                        ) { onSelect(index) },
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        text = label,
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                        color = textColor,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }
    }
}

/** 精致圆角搜索栏：柔光底面 + 细描边 + 一键清空，兼容液态玻璃与默认主题。 */
@Composable
fun PolishedSearchField(
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String,
    modifier: Modifier = Modifier,
    trailingAction: (@Composable () -> Unit)? = null,
) {
    val scheme = MaterialTheme.colorScheme
    val dark = scheme.surface.luminance() < 0.3f
    val shape = RoundedCornerShape(20.dp)
    val glass = ThemeState.liquidGlass
    OutlinedTextField(
        value = value,
        onValueChange = onValueChange,
        placeholder = {
            Text(
                placeholder,
                style = MaterialTheme.typography.bodyMedium,
                color = scheme.onSurfaceVariant.copy(alpha = 0.78f),
            )
        },
        leadingIcon = {
            Icon(
                Icons.Default.Search,
                contentDescription = null,
                tint = scheme.secondary.copy(alpha = 0.85f),
                modifier = Modifier.size(20.dp),
            )
        },
        trailingIcon = if (value.isNotEmpty() || trailingAction != null) {
            {
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(end = 4.dp)) {
                    if (value.isNotEmpty()) {
                        IconButton(
                            onClick = { onValueChange("") },
                            modifier = Modifier.size(36.dp),
                        ) {
                            Icon(
                                Icons.Default.Close,
                                contentDescription = "清空搜索",
                                tint = scheme.onSurfaceVariant,
                                modifier = Modifier.size(16.dp),
                            )
                        }
                    }
                    trailingAction?.invoke()
                }
            }
        } else {
            null
        },
        singleLine = true,
        shape = shape,
        colors = OutlinedTextFieldDefaults.colors(
            focusedBorderColor = scheme.secondary.copy(alpha = 0.72f),
            unfocusedBorderColor = if (glass) Color.Transparent else scheme.outlineVariant.copy(alpha = if (dark) 0.55f else 0.75f),
            focusedContainerColor = if (glass) Color.Transparent else scheme.surface,
            unfocusedContainerColor = if (glass) Color.Transparent else scheme.surface,
            cursorColor = scheme.secondary,
        ),
        modifier = modifier
            .fillMaxWidth()
            .heightIn(min = 52.dp)
            .then(
                if (glass) {
                    Modifier.liquidGlass(20.dp, material = GlassMaterial.Clear)
                } else {
                    Modifier.shadow(if (dark) 0.dp else 1.5.dp, shape, clip = false)
                },
            ),
    )
}

/** 轻量语义状态徽标（带可选小圆点），用于任务状态、播控状态与详情元数据。 */
@Composable
fun StatusPillBadge(
    label: String,
    accentColor: Color,
    modifier: Modifier = Modifier,
    textColor: Color = accentColor,
    showDot: Boolean = true,
    transparentTrack: Boolean = false,
) {
    Row(
        modifier = modifier
            .clip(RoundedCornerShape(50))
            .background(if (transparentTrack) Color.Transparent else accentColor.copy(alpha = 0.13f))
            .border(
                width = 0.5.dp,
                color = if (transparentTrack) accentColor.copy(alpha = 0.30f) else accentColor.copy(alpha = 0.22f),
                shape = RoundedCornerShape(50),
            )
            .padding(horizontal = 8.dp, vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        if (showDot) {
            Box(
                Modifier
                    .size(6.dp)
                    .clip(CircleShape)
                    .background(accentColor),
            )
        }
        Text(
            text = label,
            color = textColor,
            style = MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/** 精致胶囊操作按钮：用于任务/账户/房间等轻量交互，替代生硬默认 AssistChip。 */
@Composable
fun TonalActionPill(
    label: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    emphasized: Boolean = false,
    danger: Boolean = false,
    leadingIcon: ImageVector? = null,
) {
    val scheme = MaterialTheme.colorScheme
    val container = when {
        danger -> scheme.errorContainer.copy(alpha = 0.72f)
        emphasized -> scheme.primaryContainer
        else -> scheme.surfaceContainerHigh.copy(alpha = 0.85f)
    }
    val content = when {
        danger -> scheme.error
        emphasized -> scheme.onPrimaryContainer
        else -> scheme.secondary
    }
    val border = when {
        danger -> scheme.error.copy(alpha = 0.25f)
        emphasized -> scheme.primary.copy(alpha = 0.30f)
        else -> scheme.outlineVariant.copy(alpha = 0.65f)
    }
    val interaction = remember { MutableInteractionSource() }
    Surface(
        onClick = onClick,
        enabled = enabled,
        shape = RoundedCornerShape(14.dp),
        color = if (enabled) container else container.copy(alpha = 0.45f),
        border = BorderStroke(0.75.dp, if (enabled) border else border.copy(alpha = 0.35f)),
        interactionSource = interaction,
        modifier = modifier
            .heightIn(min = 44.dp)
            .pressScale(interaction, pressedScale = 0.96f),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.Center,
        ) {
            if (leadingIcon != null) {
                Icon(
                    leadingIcon,
                    contentDescription = null,
                    tint = if (enabled) content else content.copy(alpha = 0.45f),
                    modifier = Modifier.size(16.dp),
                )
                Spacer(Modifier.width(6.dp))
            }
            Text(
                text = label,
                style = MaterialTheme.typography.labelLarge,
                fontWeight = FontWeight.SemiBold,
                color = if (enabled) content else content.copy(alpha = 0.45f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}
