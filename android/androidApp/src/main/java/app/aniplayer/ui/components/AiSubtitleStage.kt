package app.aniplayer.ui.components

import android.graphics.Typeface
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shadow
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextGeometricTransform
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import app.aniplayer.shared.model.SongSubtitleStyleSettings
import app.aniplayer.shared.model.SubtitleStyleSettings
import app.aniplayer.subtitle.AiSubtitleCue
import app.aniplayer.subtitle.AiSubtitleSpeakerVariant
import app.aniplayer.subtitle.AiSubtitleTrackRole
import app.aniplayer.subtitle.SubtitleEdgeStyle
import app.aniplayer.subtitle.SubtitleFontWeight
import app.aniplayer.subtitle.defaultEdStyle
import app.aniplayer.subtitle.defaultLyricStyle
import app.aniplayer.subtitle.defaultOpStyle
import app.aniplayer.subtitle.normalizeHexColor
import app.aniplayer.subtitle.normalizeSongStyleSettings
import app.aniplayer.subtitle.normalizeSubtitleStyleSettings
import kotlin.math.roundToInt

/**
 * Single-source-of-truth 1:1 proportional AI subtitle stage shared by BOTH
 * Android video playback (`PlayerPage`) and Personalization preview (`SubtitleStyleCustomizer`).
 *
 * All dimensions (font size, stroke width, padding, radius, position) scale strictly
 * against the rendered video frame height (1080p reference) using physical dp->sp
 * conversion independent of Android system fontScale.
 */
@Composable
fun AiSubtitleStage(
    cues: List<AiSubtitleCue>,
    settings: SubtitleStyleSettings,
    typeface: Typeface? = null,
    modifier: Modifier = Modifier,
) {
    if (cues.isEmpty()) return
    val normalized = remember(settings) { normalizeSubtitleStyleSettings(settings) }
    val fontFamily = remember(typeface) { typeface?.let { FontFamily(it) } }
    val dialogueCues = remember(cues) {
        cues.filter { it.track == AiSubtitleTrackRole.DIALOGUE || it.track == AiSubtitleTrackRole.AMBIENT }
    }
    val songCues = remember(cues) {
        cues.filter {
            it.track == AiSubtitleTrackRole.OP ||
                it.track == AiSubtitleTrackRole.ED ||
                it.track == AiSubtitleTrackRole.LYRIC
        }
    }

    BoxWithConstraints(modifier = modifier) {
        val stageWidth = maxWidth
        val stageHeight = maxHeight
        val density = LocalDensity.current
        val stageWidthPx = with(density) { stageWidth.toPx() }
        val stageHeightPx = with(density) { stageHeight.toPx() }
        if (stageWidthPx <= 1f || stageHeightPx <= 1f) return@BoxWithConstraints

        val sizeScale = (normalized.sizePercent / 100.0).toFloat().coerceIn(0.55f, 2.0f)
        // 1080p reference: 100% sizePercent = 5.2% of video frame height (~56px at 1080p)
        val dialogueFontDp = (stageHeight * 0.052f * sizeScale).coerceAtLeast(8.dp)
        val scale1080 = (stageHeightPx / 1080f).coerceAtLeast(0.22f)

        // 1) OP / ED / Insert Song cues
        for (cue in songCues) {
            val songStyle = remember(normalized, cue.track) {
                when (cue.track) {
                    AiSubtitleTrackRole.OP -> normalizeSongStyleSettings(normalized.opStyle, defaultOpStyle())
                    AiSubtitleTrackRole.ED -> normalizeSongStyleSettings(normalized.edStyle, defaultEdStyle())
                    else -> normalizeSongStyleSettings(normalized.lyricStyle, defaultLyricStyle())
                }
            }
            val songFontDp = (stageHeight * 0.044f * sizeScale * songStyle.sizeScale.toFloat()).coerceAtLeast(7.5.dp)
            AiSongCueOverlay(
                cue = cue,
                songStyle = songStyle,
                fontSizeDp = songFontDp,
                scale1080 = scale1080,
                stageWidth = stageWidth,
                stageHeight = stageHeight,
                fontFamily = fontFamily,
            )
        }

        // 2) Main Dialogue & Multi-speaker cues
        if (dialogueCues.isNotEmpty()) {
            val lineFraction = (normalized.linePercent / 100.0).toFloat().coerceIn(0.08f, 0.96f)
            val offsetXPx = (stageWidthPx * (normalized.offsetX.toFloat().coerceIn(-40f, 40f) / 100f)).roundToInt()
            // Anchor bottom of dialogue block at `linePercent` of stage height
            val bottomPaddingDp = (stageHeight * (1f - lineFraction)).coerceIn(0.dp, stageHeight * 0.92f)
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(bottom = bottomPaddingDp),
                contentAlignment = Alignment.BottomCenter,
            ) {
                if (dialogueCues.size > 1) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth(0.92f)
                            .offset { IntOffset(offsetXPx, 0) },
                        horizontalArrangement = Arrangement.spacedBy(dialogueFontDp * 0.8f, Alignment.CenterHorizontally),
                        verticalAlignment = Alignment.Bottom,
                    ) {
                        for (cue in dialogueCues) {
                            Box(Modifier.weight(1f, fill = false), contentAlignment = Alignment.BottomCenter) {
                                AiDialogueCueBlock(
                                    cue = cue,
                                    settings = normalized,
                                    fontSizeDp = dialogueFontDp,
                                    scale1080 = scale1080,
                                    fontFamily = fontFamily,
                                )
                            }
                        }
                    }
                } else {
                    Box(
                        modifier = Modifier
                            .widthIn(max = stageWidth * 0.92f)
                            .offset { IntOffset(offsetXPx, 0) },
                        contentAlignment = Alignment.BottomCenter,
                    ) {
                        AiDialogueCueBlock(
                            cue = dialogueCues[0],
                            settings = normalized,
                            fontSizeDp = dialogueFontDp,
                            scale1080 = scale1080,
                            fontFamily = fontFamily,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun AiDialogueCueBlock(
    cue: AiSubtitleCue,
    settings: SubtitleStyleSettings,
    fontSizeDp: Dp,
    scale1080: Float,
    fontFamily: FontFamily?,
) {
    val cueScale = if (cue.track == AiSubtitleTrackRole.AMBIENT) 0.88f else 1f
    val effectiveFontDp = fontSizeDp * cueScale
    val textColor = when (cue.speaker) {
        AiSubtitleSpeakerVariant.ALT -> Color(0xFFD8F3FF)
        AiSubtitleSpeakerVariant.ALT2 -> Color(0xFFFFE9C7)
        else -> parseStageHexColor(settings.textColor, Color.White)
    }.copy(alpha = settings.textOpacity.toFloat().coerceIn(0.25f, 1f))
    val edgeColor = parseStageHexColor(settings.edgeColor, Color.Black)
        .copy(alpha = settings.edgeOpacity.toFloat().coerceIn(0f, 1f))
    val bgColor = parseStageHexColor(settings.bgColor, Color.Black)
    val bgAlpha = settings.bgOpacity.toFloat().coerceIn(0f, 1f)
    val edgeStyle = SubtitleEdgeStyle.fromKey(settings.edgeStyle)
    val weight = when (SubtitleFontWeight.fromKey(settings.fontWeight)) {
        SubtitleFontWeight.NORMAL -> FontWeight.Normal
        SubtitleFontWeight.MEDIUM -> FontWeight.Medium
        SubtitleFontWeight.BOLD -> FontWeight.Bold
    }
    val boxMod = if (bgAlpha > 0.005f) {
        Modifier
            .background(bgColor.copy(alpha = bgAlpha), RoundedCornerShape(effectiveFontDp * 0.32f))
            .padding(horizontal = effectiveFontDp * 0.48f, vertical = effectiveFontDp * 0.16f)
    } else {
        Modifier.padding(horizontal = effectiveFontDp * 0.2f)
    }

    Column(
        modifier = boxMod,
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(effectiveFontDp * 0.12f),
    ) {
        AiStyledTextLine(
            text = cue.zh,
            fontSizeDp = effectiveFontDp,
            textColor = textColor,
            edgeStyle = edgeStyle,
            edgeColor = edgeColor,
            edgeWidthPx = (settings.edgeWidth.toFloat() * scale1080 * 2f).coerceAtLeast(1f),
            scale1080 = scale1080,
            fontWeight = weight,
            italic = settings.italic,
            letterSpacingEm = settings.letterSpacing.toFloat(),
            lineHeightMultiplier = settings.lineHeight.toFloat(),
            fontFamily = fontFamily,
        )
        if (!cue.src.isNullOrBlank()) {
            AiStyledTextLine(
                text = cue.src,
                fontSizeDp = effectiveFontDp * 0.76f,
                textColor = textColor.copy(alpha = (textColor.alpha * 0.92f).coerceIn(0.2f, 1f)),
                edgeStyle = edgeStyle,
                edgeColor = edgeColor,
                edgeWidthPx = (settings.edgeWidth.toFloat() * scale1080 * 1.6f).coerceAtLeast(0.8f),
                scale1080 = scale1080,
                fontWeight = weight,
                italic = settings.italic,
                letterSpacingEm = settings.letterSpacing.toFloat(),
                lineHeightMultiplier = settings.lineHeight.toFloat(),
                fontFamily = fontFamily,
            )
        }
    }
}

@Composable
private fun AiSongCueOverlay(
    cue: AiSubtitleCue,
    songStyle: SongSubtitleStyleSettings,
    fontSizeDp: Dp,
    scale1080: Float,
    stageWidth: Dp,
    stageHeight: Dp,
    fontFamily: FontFamily?,
) {
    val pos = songStyle.position
    val isVertical = pos == "left-vertical" || pos == "right-vertical"
    val offsetXDp = stageWidth * (songStyle.offsetX.toFloat().coerceIn(-30f, 30f) / 100f)
    val textColor = parseStageHexColor(songStyle.textColor, Color.White)
    val edgeColor = parseStageHexColor(songStyle.edgeColor, Color.Black).copy(alpha = 0.96f)
    val bgColor = parseStageHexColor(songStyle.bgColor, Color.Black)
    val bgAlpha = songStyle.bgOpacity.toFloat().coerceIn(0f, 1f)
    val strokePx = (songStyle.edgeWidth.toFloat() * scale1080 * 2f).coerceAtLeast(1f)

    val alignment = when (pos) {
        "bottom" -> Alignment.BottomCenter
        "top-left" -> Alignment.TopStart
        "top-right" -> Alignment.TopEnd
        "left-vertical" -> Alignment.CenterStart
        "right-vertical" -> Alignment.CenterEnd
        else -> Alignment.TopCenter
    }
    val padMod = when (pos) {
        "bottom" -> Modifier.padding(bottom = stageHeight * 0.06f)
        "top-left" -> Modifier.padding(top = stageHeight * 0.06f, start = stageWidth * 0.04f)
        "top-right" -> Modifier.padding(top = stageHeight * 0.06f, end = stageWidth * 0.04f)
        "left-vertical" -> Modifier.padding(start = stageWidth * 0.032f)
        "right-vertical" -> Modifier.padding(end = stageWidth * 0.032f)
        else -> Modifier.padding(top = stageHeight * 0.06f)
    }
    val bgMod = if (bgAlpha > 0.005f) {
        Modifier
            .background(bgColor.copy(alpha = bgAlpha), RoundedCornerShape(fontSizeDp * 0.3f))
            .padding(horizontal = fontSizeDp * 0.44f, vertical = fontSizeDp * 0.14f)
    } else {
        Modifier
    }

    Box(modifier = Modifier.fillMaxSize().then(padMod), contentAlignment = alignment) {
        if (isVertical) {
            Row(
                modifier = Modifier.offset(x = offsetXDp).then(bgMod),
                horizontalArrangement = Arrangement.spacedBy(fontSizeDp * 0.35f),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                val srcCol: @Composable () -> Unit = {
                    if (!cue.src.isNullOrBlank()) {
                        AiVerticalTextColumn(
                            text = cue.src,
                            fontSizeDp = fontSizeDp * 0.84f,
                            textColor = textColor.copy(alpha = 0.9f),
                            edgeColor = edgeColor,
                            edgeWidthPx = strokePx * 0.85f,
                            scale1080 = scale1080,
                            italic = songStyle.italic,
                            fontFamily = fontFamily,
                        )
                    }
                }
                val zhCol: @Composable () -> Unit = {
                    AiVerticalTextColumn(
                        text = cue.zh,
                        fontSizeDp = fontSizeDp,
                        textColor = textColor,
                        edgeColor = edgeColor,
                        edgeWidthPx = strokePx,
                        scale1080 = scale1080,
                        italic = songStyle.italicTranslation,
                        fontFamily = fontFamily,
                    )
                }
                if (pos == "right-vertical") {
                    zhCol(); srcCol()
                } else {
                    srcCol(); zhCol()
                }
            }
        } else {
            Column(
                modifier = Modifier.widthIn(max = stageWidth * 0.88f).offset(x = offsetXDp).then(bgMod),
                horizontalAlignment = when (pos) {
                    "top-left" -> Alignment.Start
                    "top-right" -> Alignment.End
                    else -> Alignment.CenterHorizontally
                },
                verticalArrangement = Arrangement.spacedBy(fontSizeDp * 0.14f),
            ) {
                if (!cue.src.isNullOrBlank()) {
                    AiStyledTextLine(
                        text = cue.src,
                        fontSizeDp = fontSizeDp * 0.84f,
                        textColor = textColor.copy(alpha = 0.9f),
                        edgeStyle = SubtitleEdgeStyle.OUTLINE,
                        edgeColor = edgeColor,
                        edgeWidthPx = strokePx * 0.85f,
                        scale1080 = scale1080,
                        fontWeight = FontWeight.SemiBold,
                        italic = songStyle.italic,
                        letterSpacingEm = 0.06f,
                        lineHeightMultiplier = songStyle.lineSpacing.toFloat(),
                        fontFamily = fontFamily,
                    )
                }
                AiStyledTextLine(
                    text = cue.zh,
                    fontSizeDp = fontSizeDp,
                    textColor = textColor,
                    edgeStyle = SubtitleEdgeStyle.OUTLINE,
                    edgeColor = edgeColor,
                    edgeWidthPx = strokePx,
                    scale1080 = scale1080,
                    fontWeight = FontWeight.SemiBold,
                    italic = songStyle.italicTranslation,
                    letterSpacingEm = 0.06f,
                    lineHeightMultiplier = songStyle.lineSpacing.toFloat(),
                    fontFamily = fontFamily,
                )
            }
        }
    }
}

@Composable
private fun AiVerticalTextColumn(
    text: String,
    fontSizeDp: Dp,
    textColor: Color,
    edgeColor: Color,
    edgeWidthPx: Float,
    scale1080: Float,
    italic: Boolean,
    fontFamily: FontFamily?,
) {
    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(fontSizeDp * 0.05f),
    ) {
        text.replace("\n", "").take(18).forEach { ch ->
            AiStyledTextLine(
                text = ch.toString(),
                fontSizeDp = fontSizeDp,
                textColor = textColor,
                edgeStyle = SubtitleEdgeStyle.OUTLINE,
                edgeColor = edgeColor,
                edgeWidthPx = edgeWidthPx,
                scale1080 = scale1080,
                fontWeight = FontWeight.SemiBold,
                italic = italic,
                letterSpacingEm = 0f,
                lineHeightMultiplier = 1.05f,
                fontFamily = fontFamily,
            )
        }
    }
}

@Composable
private fun AiStyledTextLine(
    text: String,
    fontSizeDp: Dp,
    textColor: Color,
    edgeStyle: SubtitleEdgeStyle,
    edgeColor: Color,
    edgeWidthPx: Float,
    scale1080: Float,
    fontWeight: FontWeight,
    italic: Boolean,
    letterSpacingEm: Float,
    lineHeightMultiplier: Float,
    fontFamily: FontFamily?,
) {
    val density = LocalDensity.current
    // Physical dp -> sp conversion cancels Android system fontScale so 1:1 matches video frame height
    val fontSizeSp = with(density) { fontSizeDp.toSp() }
    val lineHeightSp = with(density) { (fontSizeDp * lineHeightMultiplier.coerceIn(1.0f, 2.0f)).toSp() }
    val baseStyle = TextStyle(
        fontSize = fontSizeSp,
        lineHeight = lineHeightSp,
        fontWeight = fontWeight,
        fontFamily = fontFamily,
        fontStyle = if (italic) FontStyle.Italic else FontStyle.Normal,
        textGeometricTransform = if (italic) TextGeometricTransform(skewX = -0.2f) else null,
        letterSpacing = letterSpacingEm.em,
        textAlign = TextAlign.Center,
    )

    Box(contentAlignment = Alignment.Center) {
        when (edgeStyle) {
            SubtitleEdgeStyle.OUTLINE -> {
                Text(
                    text = text,
                    color = edgeColor,
                    style = baseStyle.copy(
                        drawStyle = Stroke(width = edgeWidthPx, join = StrokeJoin.Round),
                        shadow = Shadow(
                            color = edgeColor.copy(alpha = (edgeColor.alpha * 0.7f).coerceIn(0f, 1f)),
                            offset = Offset(0f, (edgeWidthPx * 0.45f).coerceAtLeast(0.8f)),
                            blurRadius = (edgeWidthPx * 1.1f).coerceAtLeast(1.5f),
                        ),
                    ),
                )
                Text(text = text, color = textColor, style = baseStyle)
            }
            SubtitleEdgeStyle.SHADOW -> {
                Text(
                    text = text,
                    color = textColor,
                    style = baseStyle.copy(
                        shadow = Shadow(
                            color = edgeColor,
                            offset = Offset(0f, (edgeWidthPx * 0.6f).coerceAtLeast(1f)),
                            blurRadius = (edgeWidthPx * 1.6f).coerceAtLeast(2f),
                        ),
                    ),
                )
            }
            SubtitleEdgeStyle.RAISED -> {
                val bevel = (1.5f * scale1080).coerceAtLeast(0.8f)
                Text(
                    text = text,
                    color = Color.White.copy(alpha = 0.45f),
                    style = baseStyle,
                    modifier = Modifier.offset { IntOffset(-bevel.roundToInt(), -bevel.roundToInt()) },
                )
                Text(
                    text = text,
                    color = textColor,
                    style = baseStyle.copy(
                        shadow = Shadow(
                            color = edgeColor,
                            offset = Offset(edgeWidthPx * 0.6f, edgeWidthPx * 0.6f),
                            blurRadius = edgeWidthPx,
                        ),
                    ),
                )
            }
            SubtitleEdgeStyle.DEPRESSED -> {
                val bevel = (1.5f * scale1080).coerceAtLeast(0.8f)
                Text(
                    text = text,
                    color = Color.White.copy(alpha = 0.4f),
                    style = baseStyle,
                    modifier = Modifier.offset { IntOffset(bevel.roundToInt(), bevel.roundToInt()) },
                )
                Text(
                    text = text,
                    color = textColor,
                    style = baseStyle.copy(
                        shadow = Shadow(
                            color = edgeColor,
                            offset = Offset(-edgeWidthPx * 0.6f, -edgeWidthPx * 0.6f),
                            blurRadius = edgeWidthPx,
                        ),
                    ),
                )
            }
            SubtitleEdgeStyle.NONE -> {
                Text(text = text, color = textColor, style = baseStyle)
            }
        }
    }
}

private fun parseStageHexColor(hex: String, fallback: Color): Color {
    val clean = normalizeHexColor(hex, "#FFFFFF").removePrefix("#")
    val rgb = clean.toLongOrNull(16) ?: return fallback
    return Color(0xFF000000L or rgb)
}
