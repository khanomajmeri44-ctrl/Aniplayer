package app.aniplayer.subtitle

import android.graphics.Typeface
import android.text.Layout
import androidx.annotation.OptIn
import androidx.media3.common.text.Cue
import androidx.media3.common.util.UnstableApi
import androidx.media3.ui.CaptionStyleCompat
import app.aniplayer.shared.model.SongSubtitleStyleSettings
import app.aniplayer.shared.model.SubtitleStyleSettings
import kotlin.math.roundToInt

private const val COLOR_TRANSPARENT = 0

internal fun argbInt(alpha: Int, red: Int, green: Int, blue: Int): Int =
    ((alpha and 0xFF) shl 24) or ((red and 0xFF) shl 16) or ((green and 0xFF) shl 8) or (blue and 0xFF)

private val RE_HEX_6 = Regex("^#?[0-9a-fA-F]{6}$")

/** 解析 `#RRGGBB` 为 0x00RRGGBB 整数; 非法时退回 [fallbackRgb]。 */
fun parseHexRgb(hex: String?, fallbackRgb: Int = 0xFFFFFF): Int {
    val clean = hex?.trim().orEmpty()
    if (!RE_HEX_6.matches(clean)) return fallbackRgb and 0xFFFFFF
    val raw = clean.removePrefix("#")
    return raw.toIntOrNull(16)?.and(0xFFFFFF) ?: (fallbackRgb and 0xFFFFFF)
}

fun normalizeHexColor(hex: String?, fallback: String): String {
    val clean = hex?.trim().orEmpty()
    if (!RE_HEX_6.matches(clean)) return fallback
    return "#${clean.removePrefix("#").uppercase()}"
}

fun argbFromHex(hex: String?, opacity: Float, fallbackRgb: Int = 0xFFFFFF): Int {
    val alpha = (opacity.coerceIn(0f, 1f) * 255f).roundToInt().coerceIn(0, 255)
    if (alpha <= 0) return COLOR_TRANSPARENT
    val rgb = parseHexRgb(hex, fallbackRgb)
    return (alpha shl 24) or rgb
}

/** 描边/边缘效果（直接映射 Media3 CaptionStyleCompat 的 5 种原生边缘模式）。 */
enum class SubtitleEdgeStyle(val key: String, val label: String) {
    OUTLINE("outline", "立体描边"),
    SHADOW("shadow", "柔和投影"),
    RAISED("raised", "浮雕凸起"),
    DEPRESSED("depressed", "内嵌凹陷"),
    NONE("none", "无描边");

    @OptIn(UnstableApi::class)
    fun toMedia3EdgeType(): Int = when (this) {
        OUTLINE -> CaptionStyleCompat.EDGE_TYPE_OUTLINE
        SHADOW -> CaptionStyleCompat.EDGE_TYPE_DROP_SHADOW
        RAISED -> CaptionStyleCompat.EDGE_TYPE_RAISED
        DEPRESSED -> CaptionStyleCompat.EDGE_TYPE_DEPRESSED
        NONE -> CaptionStyleCompat.EDGE_TYPE_NONE
    }

    companion object {
        fun fromKey(key: String?): SubtitleEdgeStyle =
            entries.firstOrNull { it.key == key } ?: OUTLINE
    }
}

enum class SubtitleFontWeight(val key: String, val label: String) {
    NORMAL("normal", "常规"),
    MEDIUM("medium", "中等"),
    BOLD("bold", "加粗");

    companion object {
        fun fromKey(key: String?): SubtitleFontWeight =
            entries.firstOrNull { it.key == key } ?: MEDIUM
    }
}

/**
 * 字幕显示预设风格：针对动漫亮暗场景优化的可读性配置；单项微调时自动进入 [CUSTOM]。
 */
enum class SubtitleStylePreset(val key: String, val label: String) {
    CLASSIC("classic", "经典黑边"),
    SHADOW("shadow", "柔和投影"),
    LIGHT_BLUE("light_blue", "晴空蓝边"),
    WARM_GOLD("warm_gold", "暖黄电影"),
    PLUM("plum", "暮紫雅致"),
    BOX("box", "半透底框");

    fun applyTo(base: SubtitleStyleSettings): SubtitleStyleSettings = when (this) {
        CLASSIC -> base.copy(
            preset = key,
            fontWeight = "medium",
            textColor = "#FFFFFF",
            textOpacity = 1.0,
            edgeStyle = "outline",
            edgeColor = "#0A0C10",
            edgeOpacity = 0.92,
            edgeWidth = 2.0,
            bgColor = "#0E1218",
            bgOpacity = 0.0,
        )
        SHADOW -> base.copy(
            preset = key,
            fontWeight = "medium",
            textColor = "#FFFFFF",
            textOpacity = 0.98,
            edgeStyle = "shadow",
            edgeColor = "#000000",
            edgeOpacity = 0.85,
            edgeWidth = 2.4,
            bgColor = "#0E1218",
            bgOpacity = 0.0,
        )
        LIGHT_BLUE -> base.copy(
            preset = key,
            fontWeight = "medium",
            textColor = "#F8FCFF",
            textOpacity = 1.0,
            edgeStyle = "outline",
            edgeColor = "#1876B2",
            edgeOpacity = 0.96,
            edgeWidth = 2.2,
            bgColor = "#0E1218",
            bgOpacity = 0.0,
        )
        WARM_GOLD -> base.copy(
            preset = key,
            fontWeight = "medium",
            textColor = "#FFE89E",
            textOpacity = 1.0,
            edgeStyle = "outline",
            edgeColor = "#23190E",
            edgeOpacity = 0.94,
            edgeWidth = 2.0,
            bgColor = "#1A140D",
            bgOpacity = 0.0,
        )
        PLUM -> base.copy(
            preset = key,
            fontWeight = "medium",
            textColor = "#FFF4F8",
            textOpacity = 1.0,
            edgeStyle = "outline",
            edgeColor = "#6B3658",
            edgeOpacity = 0.94,
            edgeWidth = 2.1,
            bgColor = "#221426",
            bgOpacity = 0.0,
        )
        BOX -> base.copy(
            preset = key,
            fontWeight = "normal",
            textColor = "#FFFFFF",
            textOpacity = 1.0,
            edgeStyle = "none",
            edgeColor = "#0A0C10",
            edgeOpacity = 0.0,
            edgeWidth = 1.5,
            bgColor = "#0E1218",
            bgOpacity = 0.62,
        )
    }

    companion object {
        fun fromKey(key: String?): SubtitleStylePreset =
            entries.firstOrNull { it.key == key } ?: CLASSIC
    }
}

fun defaultOpStyle(): SongSubtitleStyleSettings = SongSubtitleStyleSettings(
    position = "top",
    textColor = "#FFF6EB",
    edgeColor = "#1E528A",
    edgeWidth = 2.6,
    sizeScale = 1.0,
    italic = true,
    fade = true,
    bgColor = "#141D2E",
    bgOpacity = 0.0,
)

fun defaultEdStyle(): SongSubtitleStyleSettings = SongSubtitleStyleSettings(
    position = "top",
    textColor = "#FFF4F8",
    edgeColor = "#6B3658",
    edgeWidth = 2.5,
    sizeScale = 1.0,
    italic = true,
    fade = true,
    bgColor = "#221426",
    bgOpacity = 0.0,
)

fun defaultLyricStyle(): SongSubtitleStyleSettings = SongSubtitleStyleSettings(
    position = "top",
    textColor = "#F5FFF9",
    edgeColor = "#286B5C",
    edgeWidth = 2.5,
    sizeScale = 1.0,
    italic = true,
    fade = true,
    bgColor = "#142620",
    bgOpacity = 0.0,
)

private val VALID_SONG_POSITIONS = setOf(
    "top",
    "top-left",
    "top-right",
    "left-vertical",
    "right",
    "right-vertical",
    "bottom",
)

fun normalizeSongStyleSettings(
    raw: SongSubtitleStyleSettings?,
    fallback: SongSubtitleStyleSettings,
): SongSubtitleStyleSettings {
    val src = raw ?: fallback
    val normalizedPosition = if (src.position in VALID_SONG_POSITIONS) src.position else fallback.position
    return SongSubtitleStyleSettings(
        position = normalizedPosition,
        offsetX = src.offsetX.coerceIn(-40.0, 40.0),
        lineSpacing = src.lineSpacing.coerceIn(0.9, 2.2),
        textColor = normalizeHexColor(src.textColor, fallback.textColor),
        edgeColor = normalizeHexColor(src.edgeColor, fallback.edgeColor),
        edgeWidth = src.edgeWidth.coerceIn(0.5, 4.0),
        sizeScale = src.sizeScale.coerceIn(0.6, 1.5),
        italic = src.italic,
        italicTranslation = src.italicTranslation,
        fade = src.fade,
        bgColor = normalizeHexColor(src.bgColor, fallback.bgColor),
        bgOpacity = src.bgOpacity.coerceIn(0.0, 0.85),
    )
}

fun normalizeSubtitleStyleSettings(raw: SubtitleStyleSettings): SubtitleStyleSettings {
    val validPreset = if (raw.preset == "custom") "custom" else SubtitleStylePreset.fromKey(raw.preset).key
    return raw.copy(
        preset = validPreset,
        fontPreset = raw.fontPreset.takeIf { it in setOf("default", "sans", "rounded", "serif", "mono") } ?: "default",
        sizePercent = raw.sizePercent.coerceIn(55.0, 200.0),
        linePercent = raw.linePercent.coerceIn(10.0, 95.0),
        offsetX = raw.offsetX.coerceIn(-40.0, 40.0),
        fontWeight = SubtitleFontWeight.fromKey(raw.fontWeight).key,
        italic = raw.italic,
        textColor = normalizeHexColor(raw.textColor, "#FFFFFF"),
        textOpacity = raw.textOpacity.coerceIn(0.35, 1.0),
        edgeStyle = SubtitleEdgeStyle.fromKey(raw.edgeStyle).key,
        edgeColor = normalizeHexColor(raw.edgeColor, "#0A0C10"),
        edgeOpacity = raw.edgeOpacity.coerceIn(0.0, 1.0),
        edgeWidth = raw.edgeWidth.coerceIn(0.5, 4.0),
        bgColor = normalizeHexColor(raw.bgColor, "#0E1218"),
        bgOpacity = raw.bgOpacity.coerceIn(0.0, 0.9),
        letterSpacing = raw.letterSpacing.coerceIn(-0.05, 0.25),
        lineHeight = raw.lineHeight.coerceIn(1.1, 1.8),
        opStyle = normalizeSongStyleSettings(raw.opStyle, defaultOpStyle()),
        edStyle = normalizeSongStyleSettings(raw.edStyle, defaultEdStyle()),
        lyricStyle = normalizeSongStyleSettings(raw.lyricStyle, defaultLyricStyle()),
    )
}

/**
 * 完整字幕样式配置：支持自定义字体、自由调色、透明度、字重、5 种边缘效果、底框与排版参数。
 * 未显式传入单项字段时自动按 [preset] 推导默认值，保持既有构造调用 100% 兼容。
 */
data class SubtitleStyleConfig(
    val typeface: Typeface? = null,
    val preset: SubtitleStylePreset = SubtitleStylePreset.CLASSIC,
    val sizePercent: Float = 100f,
    val linePercent: Float = 90f,
    val offsetX: Float = 0f,
    val fontWeight: SubtitleFontWeight? = null,
    val italic: Boolean = false,
    val textColorHex: String? = null,
    val textOpacity: Float? = null,
    val edgeStyle: SubtitleEdgeStyle? = null,
    val edgeColorHex: String? = null,
    val edgeOpacity: Float? = null,
    val bgColorHex: String? = null,
    val bgOpacity: Float? = null,
) {
    fun resolvedSettings(): SubtitleStyleSettings {
        val base = preset.applyTo(
            SubtitleStyleSettings(
                sizePercent = sizePercent.toDouble(),
                linePercent = linePercent.toDouble(),
                offsetX = offsetX.toDouble(),
                italic = italic,
            ),
        )
        return normalizeSubtitleStyleSettings(
            base.copy(
                offsetX = offsetX.toDouble(),
                fontWeight = fontWeight?.key ?: base.fontWeight,
                italic = italic,
                textColor = textColorHex ?: base.textColor,
                textOpacity = textOpacity?.toDouble() ?: base.textOpacity,
                edgeStyle = edgeStyle?.key ?: base.edgeStyle,
                edgeColor = edgeColorHex ?: base.edgeColor,
                edgeOpacity = edgeOpacity?.toDouble() ?: base.edgeOpacity,
                bgColor = bgColorHex ?: base.bgColor,
                bgOpacity = bgOpacity?.toDouble() ?: base.bgOpacity,
            ),
        )
    }

    @OptIn(UnstableApi::class)
    fun toCaptionStyle(): CaptionStyleCompat {
        val s = resolvedSettings()
        val isBold = SubtitleFontWeight.fromKey(s.fontWeight) == SubtitleFontWeight.BOLD
        val isItalic = s.italic
        val tfStyle = when {
            isBold && isItalic -> Typeface.BOLD_ITALIC
            isBold -> Typeface.BOLD
            isItalic -> Typeface.ITALIC
            else -> Typeface.NORMAL
        }
        val effectiveTypeface = when {
            tfStyle == Typeface.NORMAL -> typeface
            typeface != null -> runCatching { Typeface.create(typeface, tfStyle) }.getOrDefault(typeface)
            else -> runCatching { Typeface.defaultFromStyle(tfStyle) }.getOrNull()
        }
        val edge = SubtitleEdgeStyle.fromKey(s.edgeStyle)
        val fgColor = argbFromHex(s.textColor, s.textOpacity.toFloat(), 0xFFFFFF)
        val bgColor = if (s.bgOpacity <= 0.005) COLOR_TRANSPARENT else argbFromHex(s.bgColor, s.bgOpacity.toFloat(), 0x0E1218)
        val edgeColor = if (edge == SubtitleEdgeStyle.NONE || s.edgeOpacity <= 0.005) {
            COLOR_TRANSPARENT
        } else {
            argbFromHex(s.edgeColor, s.edgeOpacity.toFloat(), 0x0A0C10)
        }
        return CaptionStyleCompat(
            fgColor,
            bgColor,
            COLOR_TRANSPARENT,
            edge.toMedia3EdgeType(),
            edgeColor,
            effectiveTypeface,
        )
    }

    companion object {
        fun fromSettings(settings: SubtitleStyleSettings, typeface: Typeface? = null): SubtitleStyleConfig {
            val s = normalizeSubtitleStyleSettings(settings)
            return SubtitleStyleConfig(
                typeface = typeface,
                preset = SubtitleStylePreset.fromKey(s.preset),
                sizePercent = s.sizePercent.toFloat(),
                linePercent = s.linePercent.toFloat(),
                offsetX = s.offsetX.toFloat(),
                fontWeight = SubtitleFontWeight.fromKey(s.fontWeight),
                italic = s.italic,
                textColorHex = s.textColor,
                textOpacity = s.textOpacity.toFloat(),
                edgeStyle = SubtitleEdgeStyle.fromKey(s.edgeStyle),
                edgeColorHex = s.edgeColor,
                edgeOpacity = s.edgeOpacity.toFloat(),
                bgColorHex = s.bgColor,
                bgOpacity = s.bgOpacity.toFloat(),
            )
        }
    }
}

private val RE_ASS_AN = Regex("""\{[^}]*\\an([1-9])(?![0-9])[^}]*\}""")
private val RE_ASS_DRAWING = Regex("""\{[^}]*\\p[1-9]\d*[^}]*\}""")
private val RE_ASS_TAG_BLOCK = Regex("""\{[^}]*\}""")
private val RE_ASS_NEWLINE = Regex("""\\[Nn]""")
private val RE_ASS_HARD_SPACE = Regex("""\\h""")
private val RE_ASS_UNCLOSED_BLOCK = Regex("""\{[^}]*$""")

internal data class SanitizedAssCueText(
    val text: String,
    val assAlignment: Int?,
)

internal data class AssAlignmentSpec(
    val line: Float,
    val lineAnchor: Int,
    val position: Float,
    val positionAnchor: Int,
    val textAlignment: Layout.Alignment,
)

internal fun sanitizeAssCueText(raw: String): SanitizedAssCueText? {
    val an = RE_ASS_AN.find(raw)?.groupValues?.getOrNull(1)?.toIntOrNull()
    // 截断 cue 可能带未闭合的 `{`: 全部标签正则都要求配对, 未闭合块会以
    // 字面量渲染给用户。先剥掉未闭合尾部再走正常清理。
    val closed = raw.replace(RE_ASS_UNCLOSED_BLOCK, "")
    val cleaned = closed
        .replace(RE_ASS_TAG_BLOCK, "")
        .replace(RE_ASS_NEWLINE, "\n")
        .replace(RE_ASS_HARD_SPACE, "\u00A0")
        .trim()
    if (cleaned.isEmpty()) {
        return null
    }
    return SanitizedAssCueText(text = cleaned, assAlignment = an)
}

@OptIn(UnstableApi::class)
internal fun assAlignmentSpecFor(an: Int): AssAlignmentSpec {
    val line: Float
    val lineAnchor: Int
    when (an) {
        7, 8, 9 -> {
            line = 0.06f
            lineAnchor = Cue.ANCHOR_TYPE_START
        }
        4, 5, 6 -> {
            line = 0.50f
            lineAnchor = Cue.ANCHOR_TYPE_MIDDLE
        }
        else -> {
            line = 0.92f
            lineAnchor = Cue.ANCHOR_TYPE_END
        }
    }
    val position: Float
    val positionAnchor: Int
    val textAlignment: Layout.Alignment
    when (an) {
        1, 4, 7 -> {
            position = 0.06f
            positionAnchor = Cue.ANCHOR_TYPE_START
            textAlignment = Layout.Alignment.ALIGN_NORMAL
        }
        3, 6, 9 -> {
            position = 0.94f
            positionAnchor = Cue.ANCHOR_TYPE_END
            textAlignment = Layout.Alignment.ALIGN_OPPOSITE
        }
        else -> {
            position = 0.50f
            positionAnchor = Cue.ANCHOR_TYPE_MIDDLE
            textAlignment = Layout.Alignment.ALIGN_CENTER
        }
    }
    return AssAlignmentSpec(
        line = line,
        lineAnchor = lineAnchor,
        position = position,
        positionAnchor = positionAnchor,
        textAlignment = textAlignment,
    )
}

/**
 * 特殊字幕 Cue 增强与兜底清理：
 * 1. 过滤 ASS 矢量绘图指令（`\p1`...），避免裸坐标串直接渲染成乱码；
 * 2. 提取残留的 `{\an1}`..`{\an9}` 对齐指令，映射为 Media3 Cue 的顶部/中段/左右定位；
 * 3. 清理残留 `{...}` 特效块并把 `\N`/`\n`/`\h` 转为标准换行/空格。
 */
@OptIn(UnstableApi::class)
internal fun sanitizeAndEnhanceCues(cues: List<Cue>): List<Cue> {
    if (cues.isEmpty()) return cues
    val result = ArrayList<Cue>(cues.size)
    for (cue in cues) {
        val rawCharSeq = cue.text
        val raw = rawCharSeq?.toString()
        if (raw == null) {
            // 保留纯位图 Cue（如服务端或轨道自带 Bitmap Cue）
            if (cue.bitmap != null) result.add(cue)
            continue
        }
        // 位图 cue 的文本段含 \p1 绘图指令时不按文本矢量图丢弃——位图本身
        // 就是图形内容, 只清文本段(审计 P3-5b: 整条丢弃曾白白丢位图字幕)。
        // 纯文本 cue 仍过滤 \p1(裸坐标会渲染成乱码)。
        val textOnly = cue.bitmap == null
        if (textOnly && RE_ASS_DRAWING.containsMatchIn(raw)) {
            continue
        }
        val sanitized = sanitizeAssCueText(raw)
        if (sanitized == null) {
            if (cue.bitmap != null) {
                result.add(cue.buildUpon().setText("").build())
            }
            continue
        }

        val textChanged = sanitized.text != raw
        val needsRebuild = textChanged || sanitized.assAlignment != null
        if (!needsRebuild) {
            result.add(cue)
            continue
        }

        val builder = cue.buildUpon()
        // 仅当文本确实包含待清理的 ASS 标记时才替换文本，避免覆盖原始 Spanned（斜体/粗体/颜色等富文本样式）。
        if (textChanged) {
            builder.setText(sanitized.text)
        } else {
            builder.setText(rawCharSeq)
        }
        if (sanitized.assAlignment != null && cue.line == Cue.DIMEN_UNSET) {
            applyAssAlignment(builder, sanitized.assAlignment)
        }
        result.add(builder.build())
    }
    return result
}

@OptIn(UnstableApi::class)
private fun applyAssAlignment(builder: Cue.Builder, an: Int) {
    val spec = assAlignmentSpecFor(an)
    builder.setLine(spec.line, Cue.LINE_TYPE_FRACTION)
    builder.setLineAnchor(spec.lineAnchor)
    builder.setPosition(spec.position)
    builder.setPositionAnchor(spec.positionAnchor)
    builder.setTextAlignment(spec.textAlignment)
}

// ---------------------------------------------------------------------------
// 同时显示多行的防重叠堆叠（软字幕路径兜底）。
//
// 背景：服务端 ASS→VTT 端点(adjust_vtt_for_player)会把同一时刻所有 cue 的
// 垂直位置统一压成一个 line 值（用户位置参数），双排双语字幕（JP 行+CN 行、
// 说话人分排、画面翻译浮层）因此全部叠在同一高度互相覆盖；media3 SubtitleView
// 逐 cue 绝对绘制、无碰撞处理。高保真烧录(libass)不受影响；本函数在软字幕
// 路径上按「垂直区间重叠 + 水平跨度重叠」聚簇，簇内自下而上重排：
// AI 字幕生成器每个时间段的 Dialogue 顺序为原文(JP)在前=渲染在下方、译文(CN)
// 在后=上方（aisubs/subtitle_output.py），cue 文档序即自下而上序。
// ---------------------------------------------------------------------------

/** 估算 cue 文本高度（占视图高度的比例）：行数 × 行高系数。 */
internal fun estimateCueHeightFraction(text: String, charsPerLine: Float, fontFraction: Float): Float {
    if (text.isEmpty() || charsPerLine <= 0f || fontFraction <= 0f) return fontFraction * 1.3f
    val wrappedLines = text.split('\n').sumOf { part ->
        val units = part.sumOf { ch -> if (ch.code >= 0x2E80) 1.0 else 0.55 }
        // 无换行符时按每行可容纳的字符数折行；空行(连续 \n)计 1 行。
        maxOf(1, kotlin.math.ceil(units / charsPerLine).toInt())
    }
    return wrappedLines * fontFraction * 1.3f
}

/** 估算 cue 文本宽度（占视图宽度的比例），供水平重叠判定。 */
internal fun estimateCueWidthFraction(text: String, charsPerLine: Float): Float {
    if (text.isEmpty() || charsPerLine <= 0f) return 0.94f
    val longest = text.split('\n').maxOf { part ->
        part.sumOf { ch -> if (ch.code >= 0x2E80) 1.0 else 0.55 }
    }
    return (longest / charsPerLine).toFloat().coerceIn(0.06f, 0.94f)
}

@OptIn(UnstableApi::class)
internal fun restackOverlappingCues(
    cues: List<Cue>,
    viewWidthPx: Int,
    viewHeightPx: Int,
    fontFraction: Float,
): List<Cue> {
    if (viewWidthPx <= 0 || viewHeightPx <= 0 || fontFraction <= 0f || cues.size < 2) return cues
    val aspect = viewWidthPx.toFloat() / viewHeightPx.toFloat()
    val charsPerLine = aspect / fontFraction

    data class Entry(val index: Int, val cue: Cue) {
        val text: String = cue.text?.toString().orEmpty()
        val height: Float = estimateCueHeightFraction(text, charsPerLine, fontFraction)
        val width: Float = estimateCueWidthFraction(text, charsPerLine)
        val center: Float = when {
            cue.position == Cue.DIMEN_UNSET -> 0.5f
            cue.positionAnchor == Cue.ANCHOR_TYPE_END -> (cue.position - width / 2f).coerceIn(0f, 1f)
            cue.positionAnchor == Cue.ANCHOR_TYPE_START -> (cue.position + width / 2f).coerceIn(0f, 1f)
            else -> cue.position.coerceIn(0f, 1f)
        }
        val xSpan: ClosedFloatingPointRange<Float> = (center - width / 2f)..(center + width / 2f)
        /** 按锚点语义换算出的文本顶边位置。 */
        val topEdge: Float = when (cue.lineAnchor) {
            Cue.ANCHOR_TYPE_END -> cue.line - height
            Cue.ANCHOR_TYPE_MIDDLE -> cue.line - height / 2f
            else -> cue.line
        }
    }

    val entries = cues.mapIndexedNotNull { index, cue ->
        val text = cue.text?.toString()
        when {
            text == null -> null // 位图 cue 不参与
            cue.line == Cue.DIMEN_UNSET || cue.lineType != Cue.LINE_TYPE_FRACTION -> null
            else -> Entry(index, cue)
        }
    }
    if (entries.size < 2) return cues

    // 连通分量聚簇：垂直与水平都重叠的 cue 归为一簇。
    val clusters = mutableListOf<MutableList<Entry>>()
    for (entry in entries) {
        val merged = clusters.filter { cluster ->
            cluster.any { other ->
                val vOverlap = other.topEdge < entry.topEdge + entry.height &&
                    entry.topEdge < other.topEdge + other.height
                val xOverlap = maxOf(other.xSpan.start, entry.xSpan.start) <
                    minOf(other.xSpan.endInclusive, entry.xSpan.endInclusive)
                vOverlap && xOverlap
            }
        }
        if (merged.isEmpty()) {
            clusters.add(mutableListOf(entry))
        } else {
            merged.first().add(entry)
            for (i in 1 until merged.size) {
                merged.first().addAll(merged[i])
                clusters.remove(merged[i])
            }
        }
    }

    val restacked = HashMap<Int, Cue>()
    for (cluster in clusters) {
        if (cluster.size < 2) continue
        val ordered = cluster.sortedBy { it.index }
        // 基线=簇内最低 cue 的顶边；首个 cue(文档序最前=最下)顶边钉在基线，
        // 其余依次向上让出 上一行高+行距。
        var cursor = ordered.maxOf { it.topEdge }
        val gap = fontFraction * 0.15f
        for (entry in ordered) {
            val newLine = when (entry.cue.lineAnchor) {
                Cue.ANCHOR_TYPE_END -> cursor + entry.height
                Cue.ANCHOR_TYPE_MIDDLE -> cursor + entry.height / 2f
                else -> cursor
            }.coerceIn(0.04f, 0.97f)
            restacked[entry.index] = entry.cue.buildUpon()
                .setLine(newLine, Cue.LINE_TYPE_FRACTION)
                .setLineAnchor(entry.cue.lineAnchor)
                .build()
            cursor -= entry.height + gap
        }
    }
    if (restacked.isEmpty()) return cues
    return cues.mapIndexed { index, cue -> restacked[index] ?: cue }
}
