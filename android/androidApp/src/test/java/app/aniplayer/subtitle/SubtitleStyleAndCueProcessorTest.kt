package app.aniplayer.subtitle

import android.text.Layout
import androidx.media3.common.text.Cue
import androidx.media3.ui.CaptionStyleCompat
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class SubtitleStyleAndCueProcessorTest {
    @Test
    fun `preset fromKey resolves known presets and falls back to classic`() {
        assertEquals(SubtitleStylePreset.CLASSIC, SubtitleStylePreset.fromKey("classic"))
        assertEquals(SubtitleStylePreset.SHADOW, SubtitleStylePreset.fromKey("shadow"))
        assertEquals(SubtitleStylePreset.LIGHT_BLUE, SubtitleStylePreset.fromKey("light_blue"))
        assertEquals(SubtitleStylePreset.BOX, SubtitleStylePreset.fromKey("box"))
        assertEquals(SubtitleStylePreset.CLASSIC, SubtitleStylePreset.fromKey(null))
        assertEquals(SubtitleStylePreset.CLASSIC, SubtitleStylePreset.fromKey("unknown"))
    }

    @Test
    fun `toCaptionStyle maps edge types per preset`() {
        assertEquals(
            CaptionStyleCompat.EDGE_TYPE_OUTLINE,
            SubtitleStyleConfig(preset = SubtitleStylePreset.CLASSIC).toCaptionStyle().edgeType,
        )
        assertEquals(
            CaptionStyleCompat.EDGE_TYPE_DROP_SHADOW,
            SubtitleStyleConfig(preset = SubtitleStylePreset.SHADOW).toCaptionStyle().edgeType,
        )
        assertEquals(
            CaptionStyleCompat.EDGE_TYPE_OUTLINE,
            SubtitleStyleConfig(preset = SubtitleStylePreset.LIGHT_BLUE).toCaptionStyle().edgeType,
        )
        assertEquals(
            CaptionStyleCompat.EDGE_TYPE_NONE,
            SubtitleStyleConfig(preset = SubtitleStylePreset.BOX).toCaptionStyle().edgeType,
        )
        assertEquals(
            CaptionStyleCompat.EDGE_TYPE_OUTLINE,
            SubtitleStyleConfig(preset = SubtitleStylePreset.WARM_GOLD).toCaptionStyle().edgeType,
        )
        assertEquals(
            CaptionStyleCompat.EDGE_TYPE_OUTLINE,
            SubtitleStyleConfig(preset = SubtitleStylePreset.PLUM).toCaptionStyle().edgeType,
        )
    }

    @Test
    fun `fromSettings applies custom colors, opacities, all edge styles and clamping`() {
        val raw = app.aniplayer.shared.model.SubtitleStyleSettings(
            preset = "custom",
            sizePercent = 999.0,
            linePercent = 3.0,
            fontWeight = "bold",
            textColor = "ffe89e",
            textOpacity = 0.85,
            edgeStyle = "raised",
            edgeColor = "#1876b2",
            edgeOpacity = 0.9,
            bgColor = "#0E1E36",
            bgOpacity = 0.5,
        )
        val normalized = normalizeSubtitleStyleSettings(raw)
        assertEquals(200.0, normalized.sizePercent, 0.001)
        assertEquals(10.0, normalized.linePercent, 0.001)
        assertEquals("#FFE89E", normalized.textColor)
        assertEquals("#1876B2", normalized.edgeColor)

        val style = SubtitleStyleConfig.fromSettings(normalized).toCaptionStyle()
        assertEquals(CaptionStyleCompat.EDGE_TYPE_RAISED, style.edgeType)
        assertEquals(argbFromHex("#FFE89E", 0.85f), style.foregroundColor)
        assertEquals(argbFromHex("#1876B2", 0.9f), style.edgeColor)
        assertEquals(argbFromHex("#0E1E36", 0.5f), style.backgroundColor)

        val depressed = SubtitleStyleConfig.fromSettings(normalized.copy(edgeStyle = "depressed")).toCaptionStyle()
        assertEquals(CaptionStyleCompat.EDGE_TYPE_DEPRESSED, depressed.edgeType)

        // OP/ED/插入曲独立配置归一化与越界钳制
        val withSongs = normalizeSubtitleStyleSettings(
            raw.copy(
                opStyle = app.aniplayer.shared.model.SongSubtitleStyleSettings(
                    position = "bottom",
                    textColor = "ffe89e",
                    edgeColor = "#8a4a16",
                    edgeWidth = 9.0,
                    sizeScale = 3.0,
                    italic = false,
                    fade = false,
                    bgOpacity = 1.0,
                ),
            ),
        )
        assertEquals("bottom", withSongs.opStyle?.position)
        assertEquals("#FFE89E", withSongs.opStyle?.textColor)
        assertEquals("#8A4A16", withSongs.opStyle?.edgeColor)
        assertEquals(4.0, withSongs.opStyle?.edgeWidth ?: 0.0, 0.001)
        assertEquals(1.5, withSongs.opStyle?.sizeScale ?: 0.0, 0.001)
        assertEquals(0.85, withSongs.opStyle?.bgOpacity ?: 0.0, 0.001)
        assertEquals(false, withSongs.opStyle?.italic)
        assertEquals("#6B3658", withSongs.edStyle?.edgeColor)
        assertEquals("#286B5C", withSongs.lyricStyle?.edgeColor)

        // 主对白斜体与左右水平偏移越界钳制
        val shifted = normalizeSubtitleStyleSettings(
            raw.copy(
                italic = true,
                offsetX = 88.0,
                lyricStyle = app.aniplayer.shared.model.SongSubtitleStyleSettings(offsetX = -99.0),
            ),
        )
        assertEquals(true, shifted.italic)
        assertEquals(40.0, shifted.offsetX, 0.001)
        assertEquals(-40.0, shifted.lyricStyle?.offsetX ?: 0.0, 0.001)
        val shiftedConfig = SubtitleStyleConfig.fromSettings(shifted)
        assertEquals(true, shiftedConfig.italic)
        assertEquals(40f, shiftedConfig.offsetX, 0.001f)
    }

    @Test
    fun `sanitizeAssCueText no longer rejects drawing commands at function level`() {
        // \p1 判定移到 sanitizeAndEnhanceCues 的 cue 层（位图 cue 的文本段
        // 也需走本函数清标签, 不能在函数级一刀切——审计 P3-5b）。
        val drawing = sanitizeAssCueText("""{\p1}m 0 0 l 100 0 100 100 0 100{\p0}""")
        assertEquals("m 0 0 l 100 0 100 100 0 100", drawing?.text)
        val normal = sanitizeAssCueText("正常对白")
        assertNotNull(normal)
        assertEquals("正常对白", normal?.text)
        assertNull(normal?.assAlignment)
    }

    @Test
    fun `sanitizeAssCueText maps an8 alignment and strips ASS tags and line breaks`() {
        val result = sanitizeAssCueText("""{\an8\fad(100,100)}第一行\N第二行\h词组""")
        assertNotNull(result)
        assertEquals("第一行\n第二行\u00A0词组", result?.text)
        assertEquals(8, result?.assAlignment)

        val spec = assAlignmentSpecFor(8)
        assertEquals(0.06f, spec.line, 0.001f)
        assertEquals(Cue.ANCHOR_TYPE_START, spec.lineAnchor)
        assertEquals(0.50f, spec.position, 0.001f)
        assertEquals(Cue.ANCHOR_TYPE_MIDDLE, spec.positionAnchor)
        assertEquals(Layout.Alignment.ALIGN_CENTER, spec.textAlignment)
    }

    @Test
    fun `assAlignmentSpecFor maps an3 bottom right alignment`() {
        val result = sanitizeAssCueText("""{\an3}注释文本""")
        assertNotNull(result)
        assertEquals("注释文本", result?.text)
        assertEquals(3, result?.assAlignment)

        val spec = assAlignmentSpecFor(3)
        assertEquals(0.92f, spec.line, 0.001f)
        assertEquals(Cue.ANCHOR_TYPE_END, spec.lineAnchor)
        assertEquals(0.94f, spec.position, 0.001f)
        assertEquals(Cue.ANCHOR_TYPE_END, spec.positionAnchor)
        assertEquals(Layout.Alignment.ALIGN_OPPOSITE, spec.textAlignment)
    }

    @Test
    fun `sanitizeAssCueText drops empty cues after tag stripping`() {
        assertNull(sanitizeAssCueText("""{\pos(100,200)\fad(100,100)}   """))
    }

    @Test
    fun `sanitizeAssCueText strips unclosed tag block from truncated cues`() {
        // 截断 cue 的未闭合 `{` 曾以字面量渲染给用户（审计 P3-5a）。
        val result = sanitizeAssCueText("""{\an8}正常对白{\fs30""")
        assertNotNull(result)
        assertEquals("正常对白", result?.text)
        assertEquals(8, result?.assAlignment)
        // 整条只有未闭合标签 -> 清理后为空 -> 丢弃
        assertNull(sanitizeAssCueText("""{\pos(100,200)\fad(100"""))
    }

    @Test
    fun `sanitizeAssCueText with drawing text still yields cleaned payload for bitmap path`() {
        // 位图 cue 的文本段含 \p1 时, cue 层只清文本段保留位图; 此处锁定
        // 文本段清洗结果为位图路径可用（bitmap cue 构造需主线程 Looper,
        // 组装级验证留给仪器化测试）。
        val cleaned = sanitizeAssCueText("""{\p1}m 0 0 l 100 0{\p0}""")
        assertEquals("m 0 0 l 100 0", cleaned?.text)
        // 未闭合标签剥离与 \p1 共存
        val mixed = sanitizeAssCueText("""{\p1}m 0 0{\fs30""")
        assertEquals("m 0 0", mixed?.text)
    }

    @Test
    fun `normalizeSongStyleSettings supports all 7 positions, line spacing, and translation italic`() {
        val positions = listOf("top", "top-left", "top-right", "left-vertical", "right", "right-vertical", "bottom")
        for (pos in positions) {
            val normalized = normalizeSongStyleSettings(
                app.aniplayer.shared.model.SongSubtitleStyleSettings(
                    position = pos,
                    lineSpacing = 1.75,
                    italic = false,
                    italicTranslation = true,
                ),
                defaultOpStyle(),
            )
            assertEquals(pos, normalized.position)
            assertEquals(1.75, normalized.lineSpacing, 0.001)
            assertEquals(false, normalized.italic)
            assertEquals(true, normalized.italicTranslation)
        }
        val clamped = normalizeSongStyleSettings(
            app.aniplayer.shared.model.SongSubtitleStyleSettings(
                position = "invalid-pos",
                lineSpacing = 5.0,
            ),
            defaultOpStyle(),
        )
        assertEquals("top", clamped.position)
        assertEquals(2.2, clamped.lineSpacing, 0.001)
    }
}
