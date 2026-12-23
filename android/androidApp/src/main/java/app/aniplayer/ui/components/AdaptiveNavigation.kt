package app.aniplayer.ui.components

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.R
import app.aniplayer.ui.theme.AdaptiveLayoutSpec
import app.aniplayer.ui.theme.GlassMaterial
import app.aniplayer.ui.theme.GlassSurface
import app.aniplayer.ui.theme.topContentInsets
import app.aniplayer.ui.theme.liquidGlassSpecularOverlay

/** 侧边导航栏单条目描述（Pad 导航轨与 TV 展开侧栏共用）。 */
data class AdaptiveNavItem(
    val ordinal: Int,
    val label: String,
    val icon: ImageVector,
    val selectedIcon: ImageVector,
    val attentionCount: Int = 0,
)

/**
 * Pad 竖向导航轨（84dp）与 Android TV / 大屏展开侧边栏（196-212dp）：
 * - Pad：图标 + 紧凑标签，触控与键盘聚焦兼顾
 * - TV：顶部品牌标识 + 大号 52dp 横向焦点胶囊 + 左侧高亮指示条，遥控器上下/右键切换流畅
 */
@Composable
fun AdaptiveSideNavigation(
    spec: AdaptiveLayoutSpec,
    items: List<AdaptiveNavItem>,
    selectedIndex: Int,
    onSelect: (Int) -> Unit,
    modifier: Modifier = Modifier,
) {
    val scheme = MaterialTheme.colorScheme
    val palette = app.aniplayer.ui.theme.ThemeState.palette
    val dark = scheme.surface.luminance() < 0.3f
    val glass = app.aniplayer.ui.theme.ThemeState.liquidGlass
    val expanded = spec.expandedSidebar
    val railCorner = if (glass) app.aniplayer.ui.theme.ThemeState.cardRadius(28f) else 0.dp
    val railShape = RoundedCornerShape(railCorner)
    val sidebarBg = palette.tvSidebarBg ?: palette.navBg ?: if (dark) scheme.surfaceContainerLow else scheme.surface

    Box(
        modifier = modifier
            .width(spec.navigationRailWidth)
            .fillMaxHeight()
            .then(if (glass) Modifier.padding(start = 10.dp, top = 10.dp, bottom = 10.dp, end = 4.dp) else Modifier),
    ) {
    GlassSurface(
        cornerRadius = railCorner,
        material = if (glass) GlassMaterial.Clear else GlassMaterial.Regular,
        shape = railShape,
        fallbackColor = sidebarBg,
        fallbackBorder = null,
        fallbackShadow = 0.dp,
        modifier = Modifier
            .fillMaxWidth()
            .fillMaxHeight()
            .testTag(if (spec.isTv) "tv-nav-sidebar" else "pad-nav-rail"),
    ) {
        Row(Modifier.fillMaxHeight()) {
            Column(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxHeight()
                    .topContentInsets()
                    .padding(
                        horizontal = if (expanded) 14.dp else 10.dp,
                        vertical = if (spec.isTv) 22.dp else 16.dp,
                    ),
                horizontalAlignment = if (expanded) Alignment.Start else Alignment.CenterHorizontally,
            ) {
                // 品牌头（TV 与宽屏 Pad 展开侧栏展示 Logo + 名称，紧凑 Pad 展示圆形图标）
                if (expanded) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 6.dp, vertical = 4.dp),
                    ) {
                        Image(
                            painter = painterResource(R.drawable.ai_mascot),
                            contentDescription = null,
                            contentScale = ContentScale.Crop,
                            modifier = Modifier
                                .size(38.dp)
                                .clip(CircleShape)
                                .border(1.5.dp, scheme.primary.copy(alpha = 0.65f), CircleShape),
                        )
                        Column(Modifier.weight(1f)) {
                            Text(
                                "AniPlayer",
                                style = MaterialTheme.typography.titleMedium,
                                fontWeight = FontWeight.Bold,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                if (spec.isTv) "TV 大屏模式" else "Pad 宽屏模式",
                                style = MaterialTheme.typography.labelSmall,
                                color = scheme.secondary,
                                maxLines = 1,
                            )
                        }
                    }
                    Spacer(Modifier.height(14.dp))
                    HorizontalDivider(color = scheme.outlineVariant.copy(alpha = 0.4f))
                    Spacer(Modifier.height(14.dp))
                } else {
                    Image(
                        painter = painterResource(R.drawable.ai_mascot),
                        contentDescription = "AniPlayer",
                        contentScale = ContentScale.Crop,
                        modifier = Modifier
                            .size(40.dp)
                            .clip(CircleShape)
                            .border(1.5.dp, scheme.primary.copy(alpha = 0.6f), CircleShape),
                    )
                    Spacer(Modifier.height(18.dp))
                }

                Column(
                    verticalArrangement = Arrangement.spacedBy(if (spec.isTv) 10.dp else 8.dp),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    items.forEach { item ->
                        val selected = selectedIndex == item.ordinal
                        val interaction = remember { MutableInteractionSource() }
                        val focused by interaction.collectIsFocusedAsState()
                        val itemShape = RoundedCornerShape(
                            app.aniplayer.ui.theme.ThemeState.buttonRadius(if (expanded) 16f else 18f),
                        )
                        val containerColor = when {
                            focused -> (palette.tvFocusColor ?: scheme.primary).copy(alpha = if (dark) 0.28f else 0.24f)
                            selected && palette.navActive != null -> palette.navActive
                            selected && glass -> if (dark) scheme.primary.copy(alpha = 0.22f) else Color.White.copy(alpha = 0.54f)
                            selected -> scheme.primaryContainer.copy(alpha = if (dark) 0.62f else 0.72f)
                            else -> Color.Transparent
                        }
                        val tint = when {
                            selected && !focused && palette.navActive != null ->
                                app.aniplayer.ui.theme.readableOnColor(palette.navActive, scheme.secondary)
                            focused || selected -> scheme.secondary
                            else -> app.aniplayer.ui.theme.readableOnColor(sidebarBg, scheme.onSurfaceVariant, minContrast = 3.0f)
                        }

                        Surface(
                            color = containerColor,
                            shape = itemShape,
                            modifier = Modifier
                                .fillMaxWidth()
                                .then(
                                    if ((selected || focused) && glass) {
                                        Modifier.liquidGlassSpecularOverlay(itemShape, dark = dark, rimWidth = 1.15.dp)
                                    } else Modifier,
                                )
                                .tvFocusHighlight(shape = itemShape, interactionSource = interaction, tvScale = 1.03f, padScale = 1.015f)
                                .clip(itemShape)
                                .selectable(
                                    selected = selected,
                                    role = Role.Tab,
                                    interactionSource = interaction,
                                    indication = null,
                                    onClick = { onSelect(item.ordinal) },
                                )
                                .testTag("side-nav-${item.ordinal}"),
                        ) {
                            if (expanded) {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .height(if (spec.isTv) 52.dp else 48.dp)
                                        .padding(horizontal = 12.dp),
                                ) {
                                    Box(
                                        Modifier
                                            .width(4.dp)
                                            .height(if (selected || focused) 22.dp else 0.dp)
                                            .clip(CircleShape)
                                            .background(
                                                if (focused) (palette.tvFocusColor ?: scheme.primary)
                                                else (palette.navActive ?: scheme.secondary),
                                            ),
                                    )
                                    Box {
                                        Icon(
                                            if (selected) item.selectedIcon else item.icon,
                                            contentDescription = item.label,
                                            tint = tint,
                                            modifier = Modifier.size(if (spec.isTv) 24.dp else 22.dp),
                                        )
                                        if (item.attentionCount > 0) {
                                            Box(
                                                Modifier
                                                    .align(Alignment.TopEnd)
                                                    .size(9.dp)
                                                    .clip(CircleShape)
                                                    .background(scheme.surface)
                                                    .padding(1.dp)
                                                    .clip(CircleShape)
                                                    .background(scheme.error)
                                                    .testTag("tasks-attention")
                                                    .semantics { contentDescription = "${item.attentionCount} 项任务需要关注" },
                                            )
                                        }
                                    }
                                    Text(
                                        item.label,
                                        style = if (spec.isTv) MaterialTheme.typography.titleSmall else MaterialTheme.typography.labelLarge,
                                        fontWeight = if (selected || focused) FontWeight.Bold else FontWeight.Medium,
                                        color = if (selected || focused) scheme.onSurface else scheme.onSurfaceVariant,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                            } else {
                                Column(
                                    horizontalAlignment = Alignment.CenterHorizontally,
                                    verticalArrangement = Arrangement.Center,
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 10.dp),
                                ) {
                                    Box {
                                        Icon(
                                            if (selected) item.selectedIcon else item.icon,
                                            contentDescription = item.label,
                                            tint = tint,
                                            modifier = Modifier.size(22.dp),
                                        )
                                        if (item.attentionCount > 0) {
                                            Box(
                                                Modifier
                                                    .align(Alignment.TopEnd)
                                                    .size(8.dp)
                                                    .clip(CircleShape)
                                                    .background(scheme.surface)
                                                    .padding(1.dp)
                                                    .clip(CircleShape)
                                                    .background(scheme.error)
                                                    .testTag("tasks-attention")
                                                    .semantics { contentDescription = "${item.attentionCount} 项任务需要关注" },
                                            )
                                        }
                                    }
                                    Spacer(Modifier.height(3.dp))
                                    Text(
                                        item.label,
                                        style = MaterialTheme.typography.labelSmall,
                                        fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                                        color = tint,
                                        maxLines = 1,
                                    )
                                }
                            }
                        }
                    }
                }

                if (spec.isTv) {
                    Spacer(Modifier.weight(1f))
                    Text(
                        "遥控器方向键切换\n确认键进入",
                        style = MaterialTheme.typography.labelSmall,
                        color = scheme.onSurfaceVariant.copy(alpha = 0.72f),
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 6.dp),
                    )
                }
            }
            if (!glass) {
                Box(
                    Modifier
                        .width(0.75.dp)
                        .fillMaxHeight()
                        .background(scheme.outlineVariant.copy(alpha = if (dark) 0.45f else 0.65f)),
                )
            }
        }
    }
    }
}

/**
 * 布局模式选择器（供设置页「主题外观」内嵌，支持按屏幕分辨率自动切换或手动切换手机/Pad/TV 布局）。
 */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
fun LayoutModeSelectorSection(context: android.content.Context) {
    val adaptive = app.aniplayer.ui.theme.LocalAdaptiveLayout.current
    val currentPref = app.aniplayer.ui.theme.AdaptiveLayoutPrefs.overrideMode
    val scheme = MaterialTheme.colorScheme
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text("大屏与设备布局", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            StatusPillBadge(
                label = "${adaptive.formFactor.label} · ${adaptive.widthDp}×${adaptive.heightDp}dp",
                accentColor = scheme.secondary,
            )
        }
        Text(
            "默认根据屏幕分辨率自动切换手机 / 平板 Pad / 电视 TV 界面与焦点操控；也可手动锁定布局。",
            style = MaterialTheme.typography.labelSmall,
            color = scheme.onSurfaceVariant,
        )
        androidx.compose.foundation.layout.FlowRow(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            app.aniplayer.ui.theme.LayoutModePreference.entries.forEach { mode ->
                val selected = currentPref == mode
                val interaction = remember { MutableInteractionSource() }
                val shape = RoundedCornerShape(14.dp)
                Surface(
                    onClick = { app.aniplayer.ui.theme.AdaptiveLayoutPrefs.setMode(context, mode) },
                    interactionSource = interaction,
                    shape = shape,
                    color = if (selected) scheme.primaryContainer else scheme.surfaceContainerHigh,
                    modifier = Modifier
                        .tvFocusHighlight(shape, interactionSource = interaction, tvScale = 1.03f)
                        .testTag("layout-mode-${mode.key}"),
                ) {
                    Text(
                        mode.label,
                        style = MaterialTheme.typography.labelMedium,
                        fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                        color = if (selected) scheme.onPrimaryContainer else scheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                    )
                }
            }
        }
    }
}
