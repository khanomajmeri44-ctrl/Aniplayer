package app.aniplayer.subtitle

import androidx.media3.common.text.Cue
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 软字幕多行防重叠堆叠（服务端 VTT 端点把同时刻所有 cue 压到同一 line 值，
 * 双排双语字幕全部叠在同一高度）。锁定：同位聚簇自下而上重排、
 * 双列并排不误合并、单 cue 不动、视图未布局跳过。
 */
class SubtitleRestackTest {

    private fun cue(text: String, line: Float = 0.9f, position: Float = 0.5f): Cue =
        Cue.Builder()
            .setText(text)
            .setLine(line, Cue.LINE_TYPE_FRACTION)
            .setLineAnchor(Cue.ANCHOR_TYPE_START)
            .setPosition(position)
            .setPositionAnchor(Cue.ANCHOR_TYPE_MIDDLE)
            .build()

    // 16:9 视图 + 默认字号（fontFraction≈0.0533）≈ 每行可容纳 ~33 个全角字符。
    private val width = 1920
    private val height = 1080
    private val font = 0.0533f

    @Test
    fun `dual-row bilingual cues are stacked vertically without overlap`() {
        // 服务端压平后 JP/CN 同 line=0.9、同 position=0.5 → 必然重叠。
        val jp = cue("今日もいい天気ですね")
        val cn = cue("今天天气真不错呢")
        val restacked = restackOverlappingCues(listOf(jp, cn), width, height, font)

        assertEquals(2, restacked.size)
        // 文档序首条（原文行）钉在基线 0.9，其后行依次向上让位。
        assertEquals(0.9f, restacked[0].line, 0.001f)
        val h1 = estimateCueHeightFraction(restacked[0].text.toString(), (width.toFloat() / height) / font, font)
        val expectedSecond = 0.9f - (h1 + font * 0.15f)
        assertEquals(expectedSecond, restacked[1].line, 0.001f)
        // 第二行的整个文本区间落在第一行顶边之上 → 不再重叠
        assertTrue(restacked[1].line < 0.9f)
        assertTrue(restacked[1].line + h1 <= 0.9f + 0.001f)
    }

    @Test
    fun `side-by-side columns keep independent rows`() {
        // 说话人分排（columns）：左右两列各自 JP/CN 成对，互不应跨列合并。
        val leftJp = cue("短文A", position = 0.25f)
        val leftCn = cue("译文甲", position = 0.25f)
        val rightJp = cue("短文B", position = 0.75f)
        val rightCn = cue("译文乙", position = 0.75f)
        val restacked = restackOverlappingCues(listOf(leftJp, leftCn, rightJp, rightCn), width, height, font)

        assertEquals(4, restacked.size)
        // 左列内部堆叠（基线 0.9，第二行上移）
        assertEquals(0.9f, restacked[0].line, 0.001f)
        assertTrue(restacked[1].line < 0.9f)
        // 右列同构：右列 JP 仍钉在基线、CN 上移同量
        assertEquals(0.9f, restacked[2].line, 0.001f)
        assertEquals(restacked[1].line, restacked[3].line, 0.001f)
        // 列位置保持不变
        assertEquals(0.25f, restacked[0].position, 0.001f)
        assertEquals(0.75f, restacked[2].position, 0.001f)
    }

    @Test
    fun `single cue and non-overlapping cues are untouched`() {
        val single = cue("只有一行")
        assertEquals(listOf(single), restackOverlappingCues(listOf(single), width, height, font))

        // 垂直错开足够远（顶部 ambient 与底部对白）不会聚簇
        val top = cue("背景音乐歌词", line = 0.08f)
        val bottom = cue("正常对白", line = 0.9f)
        val restacked = restackOverlappingCues(listOf(top, bottom), width, height, font)
        assertEquals(0.08f, restacked[0].line, 0.001f)
        assertEquals(0.9f, restacked[1].line, 0.001f)
    }

    @Test
    fun `unlaid-out view skips restacking`() {
        val jp = cue("今日もいい天気ですね")
        val cn = cue("今天天气真不错呢")
        assertEquals(2, restackOverlappingCues(listOf(jp, cn), 0, 0, font).size)
        // 未改变任何 line（对象原样返回）
        val result = restackOverlappingCues(listOf(jp, cn), 0, 0, font)
        assertEquals(0.9f, result[0].line, 0.001f)
        assertEquals(0.9f, result[1].line, 0.001f)
    }

    @Test
    fun `height estimation counts wrapping and explicit newlines`() {
        val charsPerLine = (16f / 9f) / font
        // 单行短文本 → 1 行
        assertEquals(1f * font * 1.3f, estimateCueHeightFraction("你好", charsPerLine, font), 0.0001f)
        // 超长文本按字符容量折行
        val long = "字".repeat(charsPerLine.toInt() * 2 - 1)
        assertEquals(2f * font * 1.3f, estimateCueHeightFraction(long, charsPerLine, font), 0.0001f)
        // 显式换行各自计行
        assertEquals(2f * font * 1.3f, estimateCueHeightFraction("第一行\n第二行", charsPerLine, font), 0.0001f)
        // ASCII 按半宽折算（单位容量按 0.55 系数放大）
        val ascii = "a".repeat((charsPerLine / 0.55f).toInt() * 2 - 1)
        assertEquals(2f * font * 1.3f, estimateCueHeightFraction(ascii, charsPerLine, font), 0.0001f)
    }
}
