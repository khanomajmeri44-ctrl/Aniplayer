package app.aniplayer.ui.screens.player

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import app.aniplayer.R
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.ui.components.RowSkeleton
import app.aniplayer.ui.components.ShimmerBox
import app.aniplayer.ui.components.tvFocusHighlight
import app.aniplayer.ui.screens.ActiveServerBase
import app.aniplayer.ui.screens.resolveCoverUrl
import app.aniplayer.ui.theme.GlassMaterial
import app.aniplayer.ui.theme.LightBlue
import app.aniplayer.ui.theme.LightBlueStrong
import app.aniplayer.ui.theme.ThemeState
import app.aniplayer.ui.theme.liquidGlass
import kotlin.math.roundToInt

/**
 * 竖屏播放页状态栏区域改为纯黑色填充（见 PlayerPage 竖屏分支的
 * background(Color.Black).statusBarsPadding()），不再悬浮于视频之上；
 * 横屏全屏状态栏本身隐藏。此处保留空位避免测试/引用残留。
 */

@Composable
internal fun ModernGlassIconButton(
    icon: ImageVector,
    contentDescription: String?,
    tint: Color = Color.White,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    iconSize: Dp = 20.dp,
    buttonSize: Dp = 44.dp,
) {
    val interaction = remember { androidx.compose.foundation.interaction.MutableInteractionSource() }
    Surface(
        onClick = onClick,
        interactionSource = interaction,
        shape = CircleShape,
        color = if (ThemeState.liquidGlass) Color.Transparent else OverlayControlBg,
        modifier = modifier
            .size(buttonSize)
            .tvFocusHighlight(CircleShape, interactionSource = interaction, tvScale = 1.08f, padScale = 1.04f)
            .liquidGlass(buttonSize / 2, material = GlassMaterial.Clear, darkOverride = true),
    ) {
        Box(contentAlignment = Alignment.Center) {
            Icon(
                imageVector = icon,
                contentDescription = contentDescription,
                tint = tint,
                modifier = Modifier.size(iconSize),
            )
        }
    }
}

@Composable
internal fun ModernGlassChip(
    label: String,
    icon: ImageVector? = null,
    active: Boolean = false,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    compact: Boolean = false,
) {
    val interaction = remember { androidx.compose.foundation.interaction.MutableInteractionSource() }
    val chipShape = RoundedCornerShape(20.dp)
    Surface(
        onClick = onClick,
        interactionSource = interaction,
        shape = chipShape,
        color = if (active) ChipActiveBg else if (ThemeState.liquidGlass) Color.Transparent else OverlayControlBg,
        border = BorderStroke(
            0.8.dp,
            if (active) LightBlue.copy(alpha = 0.7f) else Color.White.copy(alpha = 0.18f),
        ),
        modifier = modifier
            .heightIn(min = if (compact) 34.dp else 44.dp)
            .tvFocusHighlight(chipShape, interactionSource = interaction, tvScale = 1.06f, padScale = 1.03f)
            .liquidGlass(20.dp, material = GlassMaterial.Clear, darkOverride = true),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = if (compact) 10.dp else 12.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            if (icon != null) {
                Icon(
                    icon,
                    null,
                    tint = if (active) LightBlue else Color.White,
                    modifier = Modifier.size(15.dp),
                )
            }
            Text(
                label,
                color = if (active) LightBlue else Color.White,
                style = MaterialTheme.typography.labelMedium,
                fontWeight = if (active) FontWeight.Bold else FontWeight.Medium,
                maxLines = 1,
            )
        }
    }
}

@Composable
internal fun ModernSelectionRow(
    title: String,
    subtitle: String? = null,
    selected: Boolean,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(12.dp),
        color = if (selected) Color(0xFF23303F) else Color(0xFF1F242C),
        border = BorderStroke(
            1.dp,
            if (selected) LightBlue.copy(alpha = 0.8f) else Color.White.copy(alpha = 0.06f),
        ),
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 4.dp),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(Modifier.weight(1f)) {
                Text(
                    title,
                    color = if (selected) LightBlue else Color.White,
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal,
                )
                if (!subtitle.isNullOrBlank()) {
                    Text(
                        subtitle,
                        color = Color.White.copy(alpha = 0.5f),
                        style = MaterialTheme.typography.labelSmall,
                        modifier = Modifier.padding(top = 2.dp),
                    )
                }
            }
            if (selected) {
                Icon(Icons.Default.Check, null, tint = LightBlue, modifier = Modifier.size(18.dp))
            }
        }
    }
}

@Composable
internal fun ModernToggleChip(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(10.dp),
        color = if (selected) LightBlue else Color(0xFF222831),
        border = BorderStroke(
            1.dp,
            if (selected) LightBlueStrong else Color.White.copy(alpha = 0.08f),
        ),
    ) {
        Text(
            label,
            color = if (selected) MaterialTheme.colorScheme.onPrimary else Color.White,
            style = MaterialTheme.typography.labelMedium,
            fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal,
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
        )
    }
}

@Composable
internal fun ModernAdjustmentSlider(
    label: String,
    value: Float,
    range: ClosedFloatingPointRange<Float>,
    suffix: String,
    isPercent: Boolean = false,
    onCommit: (Float) -> Unit,
) {
    var draft by remember(value) { mutableFloatStateOf(value) }
    Column(Modifier.padding(top = 10.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(label, color = Color.White.copy(alpha = 0.85f), style = MaterialTheme.typography.labelMedium)
            Text(
                if (isPercent) "${(draft * 100).roundToInt()}$suffix" else "${"%.1f".format(draft)}$suffix",
                color = LightBlue,
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.Bold,
            )
        }
        Slider(
            value = draft,
            onValueChange = { draft = it },
            onValueChangeFinished = { onCommit(draft) },
            valueRange = range,
            colors = SliderDefaults.colors(
                thumbColor = LightBlue,
                activeTrackColor = LightBlue,
                inactiveTrackColor = Color.White.copy(alpha = 0.2f),
            ),
        )
    }
}

@Composable
internal fun PlayerSkeletonLoading(modifier: Modifier = Modifier) {
    Surface(color = MaterialTheme.colorScheme.surface, modifier = modifier) {
        Column(Modifier.fillMaxSize()) {
            Box(
                Modifier
                    .fillMaxWidth()
                    .background(Color.Black)
                    .statusBarsPadding()
                    .aspectRatio(16 / 9f),
            ) {
                ShimmerBox(Modifier.fillMaxSize(), RoundedCornerShape(0.dp))
            }
            Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 14.dp)) {
                ShimmerBox(Modifier.fillMaxWidth(0.86f).height(20.dp), RoundedCornerShape(6.dp))
                Spacer(Modifier.height(8.dp))
                ShimmerBox(Modifier.fillMaxWidth(0.55f).height(14.dp), RoundedCornerShape(6.dp))
                Spacer(Modifier.height(16.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    ShimmerBox(Modifier.size(width = 64.dp, height = 26.dp), RoundedCornerShape(13.dp))
                    ShimmerBox(Modifier.size(width = 64.dp, height = 26.dp), RoundedCornerShape(13.dp))
                    ShimmerBox(Modifier.size(width = 64.dp, height = 26.dp), RoundedCornerShape(13.dp))
                }
                Spacer(Modifier.height(16.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                    ShimmerBox(Modifier.size(width = 44.dp, height = 16.dp), RoundedCornerShape(6.dp))
                    ShimmerBox(Modifier.size(width = 44.dp, height = 16.dp), RoundedCornerShape(6.dp))
                    ShimmerBox(Modifier.size(width = 44.dp, height = 16.dp), RoundedCornerShape(6.dp))
                }
                Spacer(Modifier.height(12.dp))
                RowSkeleton()
                RowSkeleton()
                RowSkeleton()
            }
        }
    }
}

private val NETWORK_ERROR_HINT = Regex(
    "网络|无法连接|连接失败|断开|" +
        "NETWORK|CONNECTION|UNREACHABLE|UNKNOWN_HOST|OFFLINE|INTERNET",
    RegexOption.IGNORE_CASE,
)

@Composable
internal fun ErrorOverlay(
    value: PlaybackViewState.Error,
    onBack: () -> Unit,
    onRetry: () -> Unit,
) {
    val networkLost = NETWORK_ERROR_HINT.containsMatchIn(value.message)
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            modifier = Modifier.padding(32.dp),
        ) {
            if (networkLost) {
                Image(
                    painter = painterResource(R.drawable.network_lost_art),
                    contentDescription = null,
                    contentScale = ContentScale.Fit,
                    modifier = Modifier
                        .padding(bottom = 4.dp)
                        .size(width = 210.dp, height = 230.dp),
                )
            } else {
                Image(
                    painter = painterResource(R.drawable.offline_art),
                    contentDescription = null,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier
                        .padding(bottom = 14.dp)
                        .size(148.dp)
                        .clip(RoundedCornerShape(24.dp)),
                )
            }
            Text(
                if (networkLost) "网络连接丢失" else "播放遇到了一点问题",
                color = Color.White,
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Bold,
            )
            Spacer(Modifier.height(8.dp))
            Text(
                if (networkLost) "请检查你的网络设置，然后重试。" else value.message,
                color = Color.White.copy(alpha = 0.7f),
                style = MaterialTheme.typography.bodySmall,
                textAlign = TextAlign.Center,
            )
            Spacer(Modifier.height(20.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                OutlinedButton(
                    onClick = onBack,
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = Color.White),
                ) {
                    Text("返回选集")
                }
                Button(
                    onClick = onRetry,
                    enabled = value.request != null && value.canRetry,
                    colors = ButtonDefaults.buttonColors(containerColor = LightBlue),
                ) {
                    Text("从当前进度重试")
                }
            }
        }
    }
}

internal fun resolvePosterUrl(): String =
    resolveCoverUrl("/static/player-poster.png") ?: ActiveServerBase.baseUrl

internal fun artUrl(path: String): String =
    resolveCoverUrl(path) ?: ActiveServerBase.baseUrl
