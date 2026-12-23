package app.aniplayer.ui.components

import android.graphics.Typeface
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shadow
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextGeometricTransform
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.TextUnitType
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.model.SongSubtitleStyleSettings
import app.aniplayer.shared.model.SubtitleStyleSettings
import app.aniplayer.subtitle.AiSubtitleCue
import app.aniplayer.subtitle.AiSubtitleSpeakerVariant
import app.aniplayer.subtitle.AiSubtitleTrackRole
import app.aniplayer.subtitle.SubtitleEdgeStyle
import app.aniplayer.subtitle.SubtitleFontWeight
import app.aniplayer.ui.playback.SubtitleFontOption
import app.aniplayer.subtitle.SubtitleStylePreset
import app.aniplayer.subtitle.defaultEdStyle
import app.aniplayer.subtitle.defaultLyricStyle
import app.aniplayer.subtitle.defaultOpStyle
import app.aniplayer.subtitle.normalizeHexColor
import app.aniplayer.subtitle.normalizeSongStyleSettings
import app.aniplayer.subtitle.normalizeSubtitleStyleSettings
import app.aniplayer.subtitle.parseHexRgb
import app.aniplayer.ui.theme.LightBlue
import kotlin.math.roundToInt

private val TEXT_SWATCHES = listOf(
    "#FFFFFF" to "纯白",
    "#FFF7E6" to "暖米白",
    "#FFE89E" to "暖鹅黄",
    "#D8F3FF" to "晴空青",
    "#FFD8E8" to "樱花粉",
    "#D6FFE8" to "薄荷绿",
    "#E9D8FF" to "柔薰紫",
    "#E2E8F0" to "淡银灰",
)

private val EDGE_SWATCHES = listOf(
    "#0A0C10" to "深炭黑",
    "#1876B2" to "晴空蓝",
    "#6B3658" to "暮紫梅",
    "#1E5B4C" to "深墨绿",
    "#4A2E1B" to "暖深棕",
    "#6B1D2F" to "暗酒红",
)

private val BG_SWATCHES = listOf(
    "#0E1218" to "炭黑",
    "#0E1E36" to "深海蓝",
    "#1F1812" to "暖棕黑",
    "#221426" to "暮紫暗",
)

private data class SongPalettePreset(
    val id: String,
    val label: String,
    val textColor: String,
    val edgeColor: String,
    val bgColor: String,
    val bgOpacity: Double,
)

private val SONG_POSITIONS = listOf(
    "top" to "靠上",
    "top-left" to "靠左上",
    "top-right" to "靠右上",
    "left-vertical" to "靠左（竖着）",
    "right" to "靠右",
    "right-vertical" to "靠右（竖着）",
    "bottom" to "底部",
)

private val SONG_PRESETS = listOf(
    SongPalettePreset("sky", "晴空宝蓝", "#FFF6EB", "#1E528A", "#141D2E", 0.0),
    SongPalettePreset("plum", "暮色紫梅", "#FFF4F8", "#6B3658", "#221426", 0.0),
    SongPalettePreset("emerald", "碧青星光", "#F5FFF9", "#286B5C", "#142620", 0.0),
    SongPalettePreset("amber", "琥珀落日", "#FFF3D6", "#8A4A16", "#24170C", 0.0),
    SongPalettePreset("sakura", "樱粉物语", "#FFF5F9", "#A83B6C", "#291420", 0.0),
    SongPalettePreset("minimal", "半透霜白", "#FFFFFF", "#0A0C10", "#0E1218", 0.45),
)

private enum class CustomizerTrack(val label: String, val previewMode: PreviewSceneMode) {
    DIALOGUE("主对白", PreviewSceneMode.DIALOGUE),
    OP("OP", PreviewSceneMode.OP),
    ED("ED", PreviewSceneMode.ED),
    LYRIC("插入曲", PreviewSceneMode.LYRIC),
}

private enum class PreviewSceneMode(val label: String) {
    DIALOGUE("对白"),
    MULTI("多人"),
    OP("OP"),
    ED("ED"),
    LYRIC("插入曲"),
}

private enum class PreviewBackdrop(val label: String) {
    NIGHT("星夜"),
    DAY("晴空"),
    NEON("霓虹"),
}

internal fun composeColorFromHex(hex: String, alpha: Float = 1f, fallbackRgb: Int = 0xFFFFFF): Color {
    val rgb = parseHexRgb(hex, fallbackRgb)
    val r = (rgb shr 16) and 0xFF
    val g = (rgb shr 8) and 0xFF
    val b = rgb and 0xFF
    return Color(r / 255f, g / 255f, b / 255f, alpha.coerceIn(0f, 1f))
}

/**
 * 字幕个性化自由定制面板（主对白 + OP / ED / 插入曲独立定制 + 16:9 多场景实时预览）：
 * 同时复用于播放器暗色抽屉（darkSurface=true）与个人设置页卡片（darkSurface=false）。
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SubtitleStyleCustomizerContent(
    settings: SubtitleStyleSettings,
    onChange: (SubtitleStyleSettings) -> Unit,
    onReset: () -> Unit,
    darkSurface: Boolean,
    initiallyExpanded: Boolean = !darkSurface,
    showInlinePreview: Boolean = true,
    typeface: Typeface? = null,
    fontOptions: List<SubtitleFontOption> = emptyList(),
    selectedFontId: String = settings.fontId,
    fontLoading: Boolean = false,
    onSelectFont: ((String) -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    val normalized = remember(settings) { normalizeSubtitleStyleSettings(settings) }
    var activeTrack by remember { mutableStateOf(CustomizerTrack.DIALOGUE) }
    var previewMode by remember { mutableStateOf(PreviewSceneMode.DIALOGUE) }
    var backdrop by remember { mutableStateOf(PreviewBackdrop.NIGHT) }
    var expanded by remember { mutableStateOf(initiallyExpanded) }
    val primaryText = if (darkSurface) Color.White else MaterialTheme.colorScheme.onSurface
    val secondaryText = if (darkSurface) Color.White.copy(alpha = 0.68f) else MaterialTheme.colorScheme.onSurfaceVariant

    fun updateCustom(transform: (SubtitleStyleSettings) -> SubtitleStyleSettings) {
        onChange(normalizeSubtitleStyleSettings(transform(normalized).copy(preset = "custom")))
    }

    fun songFor(track: CustomizerTrack): SongSubtitleStyleSettings = when (track) {
        CustomizerTrack.OP -> normalizeSongStyleSettings(normalized.opStyle, defaultOpStyle())
        CustomizerTrack.ED -> normalizeSongStyleSettings(normalized.edStyle, defaultEdStyle())
        else -> normalizeSongStyleSettings(normalized.lyricStyle, defaultLyricStyle())
    }

    fun updateSong(track: CustomizerTrack, transform: (SongSubtitleStyleSettings) -> SongSubtitleStyleSettings) {
        val nextSong = transform(songFor(track))
        val updated = when (track) {
            CustomizerTrack.OP -> normalized.copy(opStyle = normalizeSongStyleSettings(nextSong, defaultOpStyle()))
            CustomizerTrack.ED -> normalized.copy(edStyle = normalizeSongStyleSettings(nextSong, defaultEdStyle()))
            else -> normalized.copy(lyricStyle = normalizeSongStyleSettings(nextSong, defaultLyricStyle()))
        }
        onChange(normalizeSubtitleStyleSettings(updated))
    }

    Column(modifier = modifier.fillMaxWidth()) {
        if (showInlinePreview) {
            InteractiveSubtitlePreviewStage(
                settings = normalized,
                previewMode = previewMode,
                backdrop = backdrop,
                typeface = typeface,
                onSelectMode = { previewMode = it },
                onSelectBackdrop = { backdrop = it },
            )
            Spacer(Modifier.height(10.dp))
        }

        if (fontOptions.isNotEmpty() && onSelectFont != null) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text("AI 字幕字体", color = primaryText, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
                if (fontLoading) {
                    CircularProgressIndicator(
                        color = LightBlue,
                        strokeWidth = 2.dp,
                        modifier = Modifier.size(14.dp),
                    )
                }
            }
            FlowRow(
                modifier = Modifier.fillMaxWidth().padding(top = 6.dp, bottom = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                fontOptions.forEach { font ->
                    StyleChip(
                        label = font.label,
                        selected = selectedFontId == font.id,
                        darkSurface = darkSurface,
                        onClick = { onSelectFont(font.id) },
                    )
                }
            }
        }

        // 轨道切换条：主对白 / OP / ED / 插入曲
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(12.dp))
                .background(if (darkSurface) Color.White.copy(alpha = 0.08f) else MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f))
                .padding(3.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            CustomizerTrack.entries.forEach { track ->
                val selected = activeTrack == track
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .clip(RoundedCornerShape(9.dp))
                        .background(
                            when {
                                selected && darkSurface -> LightBlue.copy(alpha = 0.34f)
                                selected -> MaterialTheme.colorScheme.surface
                                else -> Color.Transparent
                            },
                        )
                        .clickable {
                            activeTrack = track
                            previewMode = track.previewMode
                        }
                        .padding(vertical = 7.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        track.label,
                        color = if (selected) primaryText else secondaryText,
                        style = MaterialTheme.typography.labelMedium,
                        fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                    )
                }
            }
        }

        Spacer(Modifier.height(10.dp))

        if (activeTrack != CustomizerTrack.DIALOGUE) {
            val song = songFor(activeTrack)
            val trackTitle = when (activeTrack) {
                CustomizerTrack.OP -> "OP 片头曲"
                CustomizerTrack.ED -> "ED 片尾曲"
                else -> "插入曲"
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("$trackTitle 快捷配色", color = primaryText, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                TextButton(
                    onClick = {
                        val fallback = when (activeTrack) {
                            CustomizerTrack.OP -> defaultOpStyle()
                            CustomizerTrack.ED -> defaultEdStyle()
                            else -> defaultLyricStyle()
                        }
                        updateSong(activeTrack) { fallback }
                    },
                ) {
                    Text("重置本轨", color = LightBlue, style = MaterialTheme.typography.labelMedium)
                }
            }
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                SONG_PRESETS.forEach { preset ->
                    val selected = song.textColor.equals(preset.textColor, ignoreCase = true) &&
                        song.edgeColor.equals(preset.edgeColor, ignoreCase = true)
                    StyleChip(preset.label, selected, darkSurface) {
                        updateSong(activeTrack) {
                            it.copy(
                                textColor = preset.textColor,
                                edgeColor = preset.edgeColor,
                                bgColor = preset.bgColor,
                                bgOpacity = preset.bgOpacity,
                            )
                        }
                    }
                }
            }

            Spacer(Modifier.height(10.dp))
            Text("显示位置", color = secondaryText, style = MaterialTheme.typography.labelMedium)
            Spacer(Modifier.height(6.dp))
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                SONG_POSITIONS.forEach { (posKey, posLabel) ->
                    StyleChip(posLabel, song.position == posKey, darkSurface) {
                        updateSong(activeTrack) { it.copy(position = posKey) }
                    }
                }
            }

            CompactStyleSlider(
                label = "歌词字号缩放",
                value = song.sizeScale.toFloat(),
                range = 0.6f..1.5f,
                valueText = "${(song.sizeScale * 100).roundToInt()}%",
                darkSurface = darkSurface,
                onValueChange = { v -> updateSong(activeTrack) { it.copy(sizeScale = v.toDouble()) } },
            )
            CompactStyleSlider(
                label = "行间距",
                value = song.lineSpacing.toFloat(),
                range = 0.9f..2.2f,
                valueText = "${"%.2f".format(song.lineSpacing)}",
                darkSurface = darkSurface,
                onValueChange = { v -> updateSong(activeTrack) { it.copy(lineSpacing = ((v * 20f).roundToInt() / 20.0)) } },
            )
            val songOffsetX = song.offsetX.roundToInt()
            CompactStyleSlider(
                label = "水平偏移",
                value = song.offsetX.toFloat(),
                range = -40f..40f,
                valueText = if (songOffsetX == 0) "居中" else "${if (songOffsetX > 0) "+" else ""}$songOffsetX%",
                darkSurface = darkSurface,
                onValueChange = { v -> updateSong(activeTrack) { it.copy(offsetX = v.roundToInt().toDouble()) } },
            )

            Spacer(Modifier.height(6.dp))
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                StyleChip("原文斜体：${if (song.italic) "开" else "关"}", song.italic, darkSurface) {
                    updateSong(activeTrack) { it.copy(italic = !it.italic) }
                }
                StyleChip("翻译斜体：${if (song.italicTranslation) "开" else "关"}", song.italicTranslation, darkSurface) {
                    updateSong(activeTrack) { it.copy(italicTranslation = !it.italicTranslation) }
                }
                StyleChip("柔和淡入淡出：${if (song.fade) "开" else "关"}", song.fade, darkSurface) {
                    updateSong(activeTrack) { it.copy(fade = !it.fade) }
                }
            }

            Spacer(Modifier.height(10.dp))
            ColorSwatchSelector(
                title = "歌词文字色",
                selectedHex = song.textColor,
                swatches = TEXT_SWATCHES,
                darkSurface = darkSurface,
                onPick = { hex -> updateSong(activeTrack) { it.copy(textColor = hex) } },
            )
            Spacer(Modifier.height(8.dp))
            ColorSwatchSelector(
                title = "歌词描边色",
                selectedHex = song.edgeColor,
                swatches = EDGE_SWATCHES,
                darkSurface = darkSurface,
                onPick = { hex -> updateSong(activeTrack) { it.copy(edgeColor = hex) } },
            )
            CompactStyleSlider(
                label = "描边粗细",
                value = song.edgeWidth.toFloat(),
                range = 0.5f..4.0f,
                valueText = "${"%.1f".format(song.edgeWidth)}px",
                darkSurface = darkSurface,
                onValueChange = { v -> updateSong(activeTrack) { it.copy(edgeWidth = v.toDouble()) } },
            )
            Spacer(Modifier.height(8.dp))
            ColorSwatchSelector(
                title = "歌词底框色",
                selectedHex = song.bgColor,
                swatches = BG_SWATCHES,
                darkSurface = darkSurface,
                onPick = { hex ->
                    updateSong(activeTrack) {
                        it.copy(
                            bgColor = hex,
                            bgOpacity = if (it.bgOpacity <= 0.01) 0.45 else it.bgOpacity,
                        )
                    }
                },
            )
            CompactStyleSlider(
                label = "歌词底框透明",
                value = song.bgOpacity.toFloat(),
                range = 0.0f..0.85f,
                valueText = "${(song.bgOpacity * 100).roundToInt()}%",
                darkSurface = darkSurface,
                onValueChange = { v -> updateSong(activeTrack) { it.copy(bgOpacity = v.toDouble()) } },
            )
            Text(
                "OP / ED / 插入曲独立样式自动随当前账号同步；观看后续生成的 AI 字幕时按当前观看账号设置即时渲染，不同账号互不影响。",
                color = secondaryText,
                style = MaterialTheme.typography.labelSmall,
                modifier = Modifier.padding(top = 6.dp),
            )
        } else {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "快捷风格预设",
                    color = primaryText,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                )
                TextButton(onClick = onReset) {
                    Text("恢复默认", color = LightBlue, style = MaterialTheme.typography.labelMedium)
                }
            }

            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                SubtitleStylePreset.entries.forEach { preset ->
                    val selected = normalized.preset == preset.key
                    StyleChip(
                        label = preset.label,
                        selected = selected,
                        darkSurface = darkSurface,
                        onClick = { onChange(preset.applyTo(normalized)) },
                    )
                }
                if (normalized.preset == "custom") {
                    StyleChip(label = "自定义", selected = true, darkSurface = darkSurface, onClick = {})
                }
            }

            Spacer(Modifier.height(10.dp))
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(if (darkSurface) Color.White.copy(alpha = 0.08f) else MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f))
                    .clickable { expanded = !expanded }
                    .padding(horizontal = 12.dp, vertical = 9.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "自由定制（颜色 · 透明 · 字重 · 描边 · 底框）",
                    color = primaryText,
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    if (expanded) "收起" else "展开",
                    color = LightBlue,
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.Bold,
                )
            }

            if (expanded) {
                Spacer(Modifier.height(12.dp))

                ColorSwatchSelector(
                    title = "文字颜色",
                    selectedHex = normalized.textColor,
                    swatches = TEXT_SWATCHES,
                    darkSurface = darkSurface,
                    onPick = { hex -> updateCustom { it.copy(textColor = hex) } },
                )
                CompactStyleSlider(
                    label = "文字不透明度",
                    value = normalized.textOpacity.toFloat(),
                    range = 0.35f..1.0f,
                    valueText = "${(normalized.textOpacity * 100).roundToInt()}%",
                    darkSurface = darkSurface,
                    onValueChange = { v -> updateCustom { it.copy(textOpacity = v.toDouble()) } },
                )

                Spacer(Modifier.height(8.dp))
                Text("字体粗细与字形", color = secondaryText, style = MaterialTheme.typography.labelMedium)
                Spacer(Modifier.height(6.dp))
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    SubtitleFontWeight.entries.forEach { weight ->
                        StyleChip(
                            label = weight.label,
                            selected = normalized.fontWeight == weight.key,
                            darkSurface = darkSurface,
                            onClick = { updateCustom { it.copy(fontWeight = weight.key) } },
                        )
                    }
                    StyleChip(
                        label = "文字斜体：${if (normalized.italic) "开" else "关"}",
                        selected = normalized.italic,
                        darkSurface = darkSurface,
                        onClick = { onChange(normalizeSubtitleStyleSettings(normalized.copy(italic = !normalized.italic))) },
                    )
                }
                val dialogueOffsetX = normalized.offsetX.roundToInt()
                CompactStyleSlider(
                    label = "水平偏移",
                    value = normalized.offsetX.toFloat(),
                    range = -40f..40f,
                    valueText = if (dialogueOffsetX == 0) "居中" else "${if (dialogueOffsetX > 0) "+" else ""}$dialogueOffsetX%",
                    darkSurface = darkSurface,
                    onValueChange = { v -> onChange(normalizeSubtitleStyleSettings(normalized.copy(offsetX = v.roundToInt().toDouble()))) },
                )

                Spacer(Modifier.height(10.dp))
                Text("描边 / 边缘效果", color = secondaryText, style = MaterialTheme.typography.labelMedium)
                Spacer(Modifier.height(6.dp))
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    SubtitleEdgeStyle.entries.forEach { edge ->
                        StyleChip(
                            label = edge.label,
                            selected = normalized.edgeStyle == edge.key,
                            darkSurface = darkSurface,
                            onClick = { updateCustom { it.copy(edgeStyle = edge.key) } },
                        )
                    }
                }
                if (normalized.edgeStyle != SubtitleEdgeStyle.NONE.key) {
                    Spacer(Modifier.height(8.dp))
                    ColorSwatchSelector(
                        title = "描边颜色",
                        selectedHex = normalized.edgeColor,
                        swatches = EDGE_SWATCHES,
                        darkSurface = darkSurface,
                        onPick = { hex -> updateCustom { it.copy(edgeColor = hex) } },
                    )
                    CompactStyleSlider(
                        label = "描边强度",
                        value = normalized.edgeOpacity.toFloat(),
                        range = 0.0f..1.0f,
                        valueText = "${(normalized.edgeOpacity * 100).roundToInt()}%",
                        darkSurface = darkSurface,
                        onValueChange = { v -> updateCustom { it.copy(edgeOpacity = v.toDouble()) } },
                    )
                }

                Spacer(Modifier.height(10.dp))
                ColorSwatchSelector(
                    title = "背景底框颜色",
                    selectedHex = normalized.bgColor,
                    swatches = BG_SWATCHES,
                    darkSurface = darkSurface,
                    onPick = { hex ->
                        updateCustom {
                            it.copy(
                                bgColor = hex,
                                bgOpacity = if (it.bgOpacity <= 0.01) 0.55 else it.bgOpacity,
                            )
                        }
                    },
                )
                CompactStyleSlider(
                    label = "底框不透明度",
                    value = normalized.bgOpacity.toFloat(),
                    range = 0.0f..0.9f,
                    valueText = "${(normalized.bgOpacity * 100).roundToInt()}%",
                    darkSurface = darkSurface,
                    onValueChange = { v -> updateCustom { it.copy(bgOpacity = v.toDouble()) } },
                )
            }
        }
    }
}

/** 16:9 影院级交互式字幕预览舞台：支持星夜/晴空/霓虹三场景底图 + 对白/多人/OP/ED/插入曲五种真实模式。 */
@Composable
private fun InteractiveSubtitlePreviewStage(
    settings: SubtitleStyleSettings,
    previewMode: PreviewSceneMode,
    backdrop: PreviewBackdrop,
    typeface: Typeface? = null,
    onSelectMode: (PreviewSceneMode) -> Unit,
    onSelectBackdrop: (PreviewBackdrop) -> Unit,
) {
    val bgBrush = when (backdrop) {
        PreviewBackdrop.NIGHT -> Brush.verticalGradient(listOf(Color(0xFF14213A), Color(0xFF0A101E), Color(0xFF1C142B)))
        PreviewBackdrop.DAY -> Brush.verticalGradient(listOf(Color(0xFF72C4FF), Color(0xFFC8E9FF), Color(0xFFFFECD9)))
        PreviewBackdrop.NEON -> Brush.verticalGradient(listOf(Color(0xFF3A104E), Color(0xFF1A1E47), Color(0xFF10344A)))
    }
    val song = when (previewMode) {
        PreviewSceneMode.OP -> normalizeSongStyleSettings(settings.opStyle, defaultOpStyle())
        PreviewSceneMode.ED -> normalizeSongStyleSettings(settings.edStyle, defaultEdStyle())
        else -> normalizeSongStyleSettings(settings.lyricStyle, defaultLyricStyle())
    }
    val songSampleCn = when (previewMode) {
        PreviewSceneMode.OP -> "♪ 最初亦是最后的祈愿正划破夜空"
        PreviewSceneMode.ED -> "♪ 即使你的泪水落下也无法阻挡我"
        else -> "♪ 在星辰坠落的瞬间与你再次相逢"
    }
    val songSampleJp = when (previewMode) {
        PreviewSceneMode.OP -> "最初で最後の願いが夜空を駆ける"
        PreviewSceneMode.ED -> "お前の涙も俺を止められない"
        else -> "星の降る瞬間に君とまた出会う"
    }
    val previewCues = remember(previewMode, song.position, songSampleCn, songSampleJp) {
        buildList {
            if (previewMode == PreviewSceneMode.OP || previewMode == PreviewSceneMode.ED || previewMode == PreviewSceneMode.LYRIC) {
                val trackRole = when (previewMode) {
                    PreviewSceneMode.OP -> AiSubtitleTrackRole.OP
                    PreviewSceneMode.ED -> AiSubtitleTrackRole.ED
                    else -> AiSubtitleTrackRole.LYRIC
                }
                add(
                    AiSubtitleCue(
                        id = "preview-song",
                        startSec = 0.0,
                        endSec = 10.0,
                        track = trackRole,
                        speaker = AiSubtitleSpeakerVariant.PRIMARY,
                        zh = songSampleCn,
                        src = songSampleJp,
                    ),
                )
            }
            if (previewMode == PreviewSceneMode.MULTI) {
                add(
                    AiSubtitleCue(
                        id = "preview-multi-1",
                        startSec = 0.0,
                        endSec = 10.0,
                        track = AiSubtitleTrackRole.DIALOGUE,
                        speaker = AiSubtitleSpeakerVariant.PRIMARY,
                        zh = "等一下，听我说完！",
                        src = "待って、話を聞いて！",
                    ),
                )
                add(
                    AiSubtitleCue(
                        id = "preview-multi-2",
                        startSec = 0.0,
                        endSec = 10.0,
                        track = AiSubtitleTrackRole.DIALOGUE,
                        speaker = AiSubtitleSpeakerVariant.ALT,
                        zh = "笨蛋，快看前面！",
                        src = "バカ、前を見て！",
                    ),
                )
            } else if (
                previewMode == PreviewSceneMode.DIALOGUE ||
                ((previewMode == PreviewSceneMode.OP || previewMode == PreviewSceneMode.LYRIC) && song.position != "bottom")
            ) {
                add(
                    AiSubtitleCue(
                        id = "preview-dialogue",
                        startSec = 0.0,
                        endSec = 10.0,
                        track = AiSubtitleTrackRole.DIALOGUE,
                        speaker = AiSubtitleSpeakerVariant.PRIMARY,
                        zh = "这正是我们寻找的星空",
                        src = "これこそ私たちが探していた星空だ",
                    ),
                )
            }
        }
    }

    Box(
        modifier = Modifier
            .fillMaxWidth()
            .aspectRatio(16 / 9f)
            .clip(RoundedCornerShape(14.dp))
            .background(bgBrush)
            .border(1.dp, Color.White.copy(alpha = 0.22f), RoundedCornerShape(14.dp)),
    ) {
        // 1:1 复用播放器真实 AI 字幕渲染层
        AiSubtitleStage(
            cues = previewCues,
            settings = settings,
            typeface = typeface,
            modifier = Modifier.fillMaxSize(),
        )

        // 顶部场景与底图切换栏
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .align(Alignment.TopCenter)
                .padding(horizontal = 6.dp, vertical = 5.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                modifier = Modifier
                    .clip(RoundedCornerShape(99.dp))
                    .background(Color(0x880B101D))
                    .padding(2.dp),
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                PreviewSceneMode.entries.forEach { mode ->
                    val active = previewMode == mode
                    Text(
                        mode.label,
                        color = if (active) Color.White else Color.White.copy(alpha = 0.72f),
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = if (active) FontWeight.Bold else FontWeight.Normal,
                        modifier = Modifier
                            .clip(RoundedCornerShape(99.dp))
                            .background(if (active) Color.White.copy(alpha = 0.24f) else Color.Transparent)
                            .clickable { onSelectMode(mode) }
                            .padding(horizontal = 6.dp, vertical = 2.dp),
                    )
                }
            }
            Row(
                modifier = Modifier
                    .clip(RoundedCornerShape(99.dp))
                    .background(Color(0x880B101D))
                    .padding(2.dp),
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                PreviewBackdrop.entries.forEach { bg ->
                    val active = backdrop == bg
                    Text(
                        bg.label,
                        color = if (active) Color.White else Color.White.copy(alpha = 0.72f),
                        style = MaterialTheme.typography.labelSmall,
                        modifier = Modifier
                            .clip(RoundedCornerShape(99.dp))
                            .background(if (active) Color.White.copy(alpha = 0.24f) else Color.Transparent)
                            .clickable { onSelectBackdrop(bg) }
                            .padding(horizontal = 5.dp, vertical = 2.dp),
                    )
                }
            }
        }

        // 底部微缩播放器进度条与样式摘要
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .align(Alignment.BottomCenter)
                .background(Brush.verticalGradient(listOf(Color.Transparent, Color(0xB8060A12))))
                .padding(horizontal = 8.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text("14:22", color = Color.White.copy(alpha = 0.8f), style = MaterialTheme.typography.labelSmall)
            Box(
                Modifier
                    .weight(1f)
                    .height(2.5.dp)
                    .clip(RoundedCornerShape(99.dp))
                    .background(Color.White.copy(alpha = 0.25f)),
            ) {
                Box(
                    Modifier
                        .fillMaxWidth(0.62f)
                        .height(2.5.dp)
                        .background(LightBlue),
                )
            }
            Text(
                "${settings.sizePercent.roundToInt()}% · ${SubtitleEdgeStyle.fromKey(settings.edgeStyle).label}",
                color = Color.White.copy(alpha = 0.85f),
                style = MaterialTheme.typography.labelSmall,
            )
        }
    }
}

@Composable
private fun StyleChip(
    label: String,
    selected: Boolean,
    darkSurface: Boolean,
    onClick: () -> Unit,
) {
    FilterChip(
        selected = selected,
        onClick = onClick,
        label = { Text(label, style = MaterialTheme.typography.labelMedium) },
        colors = if (darkSurface) {
            FilterChipDefaults.filterChipColors(
                containerColor = Color.White.copy(alpha = 0.10f),
                labelColor = Color.White.copy(alpha = 0.85f),
                selectedContainerColor = LightBlue.copy(alpha = 0.28f),
                selectedLabelColor = Color.White,
            )
        } else {
            FilterChipDefaults.filterChipColors()
        },
    )
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ColorSwatchSelector(
    title: String,
    selectedHex: String,
    swatches: List<Pair<String, String>>,
    darkSurface: Boolean,
    onPick: (String) -> Unit,
) {
    val labelColor = if (darkSurface) Color.White.copy(alpha = 0.72f) else MaterialTheme.colorScheme.onSurfaceVariant
    var hexInput by remember(selectedHex) { mutableStateOf(selectedHex) }
    var showCustomHex by remember { mutableStateOf(false) }

    Column(Modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("$title  $selectedHex", color = labelColor, style = MaterialTheme.typography.labelMedium)
            Text(
                if (showCustomHex) "收起色值" else "自定义色值",
                color = LightBlue,
                style = MaterialTheme.typography.labelSmall,
                modifier = Modifier.clickable { showCustomHex = !showCustomHex },
            )
        }
        Spacer(Modifier.height(6.dp))
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            swatches.forEach { (hex, _) ->
                val isSelected = selectedHex.equals(hex, ignoreCase = true)
                Box(
                    Modifier
                        .size(28.dp)
                        .clip(CircleShape)
                        .background(composeColorFromHex(hex))
                        .border(
                            width = if (isSelected) 2.5.dp else 1.dp,
                            color = if (isSelected) LightBlue else Color.White.copy(alpha = 0.45f),
                            shape = CircleShape,
                        )
                        .clickable { onPick(hex) },
                )
            }
        }
        if (showCustomHex) {
            Spacer(Modifier.height(6.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedTextField(
                    value = hexInput,
                    onValueChange = { next ->
                        val trimmed = next.take(7)
                        hexInput = trimmed
                        val normalized = normalizeHexColor(trimmed, "")
                        if (normalized.isNotEmpty() && !normalized.equals(selectedHex, ignoreCase = true)) {
                            onPick(normalized)
                        }
                    },
                    singleLine = true,
                    label = { Text("#RRGGBB") },
                    modifier = Modifier.weight(1f),
                )
                Spacer(Modifier.width(8.dp))
                Box(
                    Modifier
                        .size(30.dp)
                        .clip(CircleShape)
                        .background(composeColorFromHex(selectedHex))
                        .border(1.dp, Color.White.copy(alpha = 0.5f), CircleShape),
                )
            }
        }
    }
}

@Composable
private fun CompactStyleSlider(
    label: String,
    value: Float,
    range: ClosedFloatingPointRange<Float>,
    valueText: String,
    darkSurface: Boolean,
    onValueChange: (Float) -> Unit,
) {
    val labelColor = if (darkSurface) Color.White.copy(alpha = 0.78f) else MaterialTheme.colorScheme.onSurfaceVariant
    Column(Modifier.padding(top = 6.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(label, color = labelColor, style = MaterialTheme.typography.labelMedium)
            Text(valueText, color = labelColor, style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.Bold)
        }
        Slider(
            value = value.coerceIn(range.start, range.endInclusive),
            onValueChange = onValueChange,
            valueRange = range,
            colors = if (darkSurface) {
                SliderDefaults.colors(thumbColor = LightBlue, activeTrackColor = LightBlue)
            } else {
                SliderDefaults.colors()
            },
        )
    }
}

/** 渲染 OP / ED / 插入曲双语歌词预览（独立配色、描边、斜体原文/译文、行间距、竖排、半透底框）。 */
@Composable
fun RichSongPreviewText(
    cn: String,
    jp: String,
    fontSizeDp: Dp,
    song: SongSubtitleStyleSettings,
    modifier: Modifier = Modifier,
) {
    val density = LocalDensity.current
    val isVertical = song.position == "left-vertical" || song.position == "right-vertical"
    val effDp = if (isVertical) (fontSizeDp.value * 0.72f).coerceAtLeast(8f).dp else fontSizeDp
    val strokePx = with(density) { (effDp.value * (0.12f * song.edgeWidth.toFloat())).dp.toPx() }
    val cnSp = TextUnit(effDp.value, TextUnitType.Sp)
    val jpSp = TextUnit(effDp.value * 0.76f, TextUnitType.Sp)
    val fgColor = composeColorFromHex(song.textColor, 1f, 0xFFF6EB)
    val edgeColor = composeColorFromHex(song.edgeColor, 0.96f, 0x1E528A)
    val bgColor = if (song.bgOpacity <= 0.005) Color.Transparent else composeColorFromHex(song.bgColor, song.bgOpacity.toFloat(), 0x141824)
    val cnSkew = if (song.italicTranslation) TextGeometricTransform(skewX = -0.2f) else null
    val jpSkew = if (song.italic) TextGeometricTransform(skewX = -0.2f) else null
    val gapDp = ((song.lineSpacing.toFloat() - 1.0f).coerceAtLeast(0f) * 10f).dp

    if (isVertical) {
        val cnVert = cn.take(7).toCharArray().joinToString("\n")
        val jpVert = jp.take(8).toCharArray().joinToString("\n")
        val colAlign = if (song.position == "left-vertical") Arrangement.spacedBy(gapDp + 4.dp) else Arrangement.spacedBy(gapDp + 4.dp)
        Row(
            modifier
                .clip(RoundedCornerShape(6.dp))
                .background(bgColor)
                .padding(horizontal = 5.dp, vertical = 4.dp),
            horizontalArrangement = colAlign,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val drawCn: @Composable () -> Unit = {
                Box {
                    Text(
                        cnVert,
                        style = TextStyle(
                            fontSize = cnSp,
                            lineHeight = TextUnit(effDp.value * 1.05f, TextUnitType.Sp),
                            fontWeight = FontWeight.Medium,
                            fontStyle = if (song.italicTranslation) FontStyle.Italic else FontStyle.Normal,
                            textGeometricTransform = cnSkew,
                            textAlign = TextAlign.Center,
                            drawStyle = Stroke(width = strokePx, join = StrokeJoin.Round),
                        ),
                        color = edgeColor,
                    )
                    Text(
                        cnVert,
                        style = TextStyle(
                            fontSize = cnSp,
                            lineHeight = TextUnit(effDp.value * 1.05f, TextUnitType.Sp),
                            fontWeight = FontWeight.Medium,
                            fontStyle = if (song.italicTranslation) FontStyle.Italic else FontStyle.Normal,
                            textGeometricTransform = cnSkew,
                            textAlign = TextAlign.Center,
                        ),
                        color = fgColor,
                    )
                }
            }
            val drawJp: @Composable () -> Unit = {
                Box {
                    Text(
                        jpVert,
                        style = TextStyle(
                            fontSize = jpSp,
                            lineHeight = TextUnit(effDp.value * 0.88f, TextUnitType.Sp),
                            fontStyle = if (song.italic) FontStyle.Italic else FontStyle.Normal,
                            textGeometricTransform = jpSkew,
                            textAlign = TextAlign.Center,
                            drawStyle = Stroke(width = strokePx * 0.85f, join = StrokeJoin.Round),
                        ),
                        color = edgeColor,
                    )
                    Text(
                        jpVert,
                        style = TextStyle(
                            fontSize = jpSp,
                            lineHeight = TextUnit(effDp.value * 0.88f, TextUnitType.Sp),
                            fontStyle = if (song.italic) FontStyle.Italic else FontStyle.Normal,
                            textGeometricTransform = jpSkew,
                            textAlign = TextAlign.Center,
                        ),
                        color = fgColor.copy(alpha = 0.92f),
                    )
                }
            }
            if (song.position == "left-vertical") {
                drawCn()
                drawJp()
            } else {
                drawJp()
                drawCn()
            }
        }
        return
    }

    val horizontalAlignment = when (song.position) {
        "top-left" -> Alignment.Start
        "top-right", "right" -> Alignment.End
        else -> Alignment.CenterHorizontally
    }
    val textAlign = when (song.position) {
        "top-left" -> TextAlign.Start
        "top-right", "right" -> TextAlign.End
        else -> TextAlign.Center
    }

    Column(
        modifier
            .clip(RoundedCornerShape(6.dp))
            .background(bgColor)
            .padding(horizontal = 7.dp, vertical = 2.dp),
        horizontalAlignment = horizontalAlignment,
        verticalArrangement = Arrangement.spacedBy(gapDp),
    ) {
        Box {
            Text(
                cn,
                style = TextStyle(
                    fontSize = cnSp,
                    fontWeight = FontWeight.Medium,
                    fontStyle = if (song.italicTranslation) FontStyle.Italic else FontStyle.Normal,
                    textGeometricTransform = cnSkew,
                    textAlign = textAlign,
                    drawStyle = Stroke(width = strokePx, join = StrokeJoin.Round),
                ),
                color = edgeColor,
                maxLines = 1,
            )
            Text(
                cn,
                style = TextStyle(
                    fontSize = cnSp,
                    fontWeight = FontWeight.Medium,
                    fontStyle = if (song.italicTranslation) FontStyle.Italic else FontStyle.Normal,
                    textGeometricTransform = cnSkew,
                    textAlign = textAlign,
                ),
                color = fgColor,
                maxLines = 1,
            )
        }
        Box {
            Text(
                jp,
                style = TextStyle(
                    fontSize = jpSp,
                    fontStyle = if (song.italic) FontStyle.Italic else FontStyle.Normal,
                    textGeometricTransform = jpSkew,
                    textAlign = textAlign,
                    drawStyle = Stroke(width = strokePx * 0.85f, join = StrokeJoin.Round),
                ),
                color = edgeColor,
                maxLines = 1,
            )
            Text(
                jp,
                style = TextStyle(
                    fontSize = jpSp,
                    fontStyle = if (song.italic) FontStyle.Italic else FontStyle.Normal,
                    textGeometricTransform = jpSkew,
                    textAlign = textAlign,
                ),
                color = fgColor.copy(alpha = 0.92f),
                maxLines = 1,
            )
        }
    }
}

/**
 * 实时还原用户全部个性化参数的预览字幕组件（文字颜色/透明度/粗细/描边样式与颜色/半透底框）。
 */
@Composable
fun RichSubtitlePreviewText(
    text: String,
    fontSizeDp: Dp,
    settings: SubtitleStyleSettings,
    modifier: Modifier = Modifier,
) {
    val s = remember(settings) { normalizeSubtitleStyleSettings(settings) }
    val density = LocalDensity.current
    val strokePx = with(density) { (fontSizeDp.value * 0.22f).dp.toPx() }
    val sizeSp = TextUnit(fontSizeDp.value, TextUnitType.Sp)
    val weight = when (SubtitleFontWeight.fromKey(s.fontWeight)) {
        SubtitleFontWeight.NORMAL -> FontWeight.Normal
        SubtitleFontWeight.MEDIUM -> FontWeight.Medium
        SubtitleFontWeight.BOLD -> FontWeight.Bold
    }
    val fgColor = composeColorFromHex(s.textColor, s.textOpacity.toFloat(), 0xFFFFFF)
    val edgeColor = composeColorFromHex(s.edgeColor, s.edgeOpacity.toFloat(), 0x0A0C10)
    val bgColor = if (s.bgOpacity <= 0.005) Color.Transparent else composeColorFromHex(s.bgColor, s.bgOpacity.toFloat(), 0x0E1218)
    val edge = SubtitleEdgeStyle.fromKey(s.edgeStyle)
    val fontStyle = if (s.italic) FontStyle.Italic else FontStyle.Normal
    val skewTransform = if (s.italic) TextGeometricTransform(skewX = -0.2f) else null

    Box(
        modifier
            .clip(RoundedCornerShape(4.dp))
            .background(bgColor)
            .padding(horizontal = if (s.bgOpacity > 0.005) 6.dp else 0.dp, vertical = if (s.bgOpacity > 0.005) 2.dp else 0.dp),
    ) {
        if (edge == SubtitleEdgeStyle.OUTLINE && s.edgeOpacity > 0.01) {
            Text(
                text,
                style = TextStyle(
                    fontSize = sizeSp,
                    fontWeight = weight,
                    fontStyle = fontStyle,
                    textGeometricTransform = skewTransform,
                    textAlign = TextAlign.Center,
                    drawStyle = Stroke(width = strokePx, join = StrokeJoin.Round),
                ),
                color = edgeColor,
                maxLines = 2,
            )
        }
        val shadow = when {
            edge == SubtitleEdgeStyle.SHADOW && s.edgeOpacity > 0.01 ->
                Shadow(color = edgeColor, offset = Offset(0f, 3f), blurRadius = 6f)
            edge == SubtitleEdgeStyle.RAISED && s.edgeOpacity > 0.01 ->
                Shadow(color = edgeColor, offset = Offset(2f, 2f), blurRadius = 2f)
            edge == SubtitleEdgeStyle.DEPRESSED && s.edgeOpacity > 0.01 ->
                Shadow(color = edgeColor, offset = Offset(-2f, -2f), blurRadius = 2f)
            else -> null
        }
        Text(
            text,
            style = TextStyle(
                fontSize = sizeSp,
                fontWeight = weight,
                fontStyle = fontStyle,
                textGeometricTransform = skewTransform,
                textAlign = TextAlign.Center,
                shadow = shadow,
            ),
            color = fgColor,
            maxLines = 2,
        )
    }
}
