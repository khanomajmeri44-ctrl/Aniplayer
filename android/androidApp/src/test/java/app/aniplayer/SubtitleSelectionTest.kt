package app.aniplayer

import app.aniplayer.shared.model.SubtitleItem
import app.aniplayer.shared.playback.defaultSoftSubtitle
import app.aniplayer.shared.playback.isVttConvertibleSubtitle
import app.aniplayer.shared.playback.matchSubtitleByKey
import app.aniplayer.shared.playback.preferredSubtitle
import app.aniplayer.shared.playback.subtitleLanguageKey
import app.aniplayer.shared.playback.subtitlePrefValue
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** 默认字幕链：简中 → 泛中文 → 繁中 → 其他语言 → 不显示；偏好按语言键恢复。 */
class SubtitleSelectionTest {

    private fun item(
        id: String,
        language: String? = null,
        languageCode: String? = null,
        name: String? = null,
        usable: Boolean = true,
        renderMode: String? = "track",
        format: String? = null,
    ) = SubtitleItem(id = id, language = language, languageCode = languageCode, name = name, usable = usable, renderMode = renderMode, format = format)

    /** 内嵌 ASS（render_mode=burn）可经服务端转 VTT：默认链不再放弃只有内封字幕的文件（Re:Zero S04 场景）。 */
    @Test
    fun defaultSoftSubtitlePicksEmbeddedSimplifiedAss() {
        val items = listOf(
            SubtitleItem(id = "tc", name = "内封字幕 · 繁體中文", language = "中文 - 繁体", renderMode = "burn", format = "ass"),
            SubtitleItem(id = "sc", name = "内封字幕 · 简体中文", language = "中文 - 简体", renderMode = "burn", format = "ass"),
        )
        assertEquals("sc", defaultSoftSubtitle(items, null)?.id)
        assertEquals("sc", defaultSoftSubtitle(items, "zh-0")?.id)
        assertNull(defaultSoftSubtitle(items, "off"))
    }

    /** 图像字幕（PGS 位图）无法转 VTT：默认链排除，保留给手动烧录。 */
    @Test
    fun defaultSoftSubtitleExcludesImageTracks() {
        val items = listOf(
            SubtitleItem(id = "pgs", name = "内封字幕 · 简体中文", language = "简体中文", renderMode = "burn", format = "hdmv_pgs_subtitle"),
        )
        assertNull(defaultSoftSubtitle(items, null))
        assertEquals(false, isVttConvertibleSubtitle(items.first()))
    }

    /** 外挂 srt（render_mode=track）与内嵌 ass 同为可转 VTT 的文本轨。 */
    @Test
    fun vttConvertibilityCoversTextFormats() {
        assertEquals(true, isVttConvertibleSubtitle(item("a", renderMode = "track", format = "srt")))
        assertEquals(true, isVttConvertibleSubtitle(item("b", renderMode = "burn", format = "ass")))
        assertEquals(true, isVttConvertibleSubtitle(item("c", renderMode = "burn", format = "ssa")))
        assertEquals(false, isVttConvertibleSubtitle(item("d", renderMode = "burn", format = "vobsub")))
    }

    @Test
    fun prefersSimplifiedChineseOverOthers() {
        val picked = preferredSubtitle(
            listOf(
                item("jpn", language = "日本語", languageCode = "jpn"),
                item("tw", language = "繁体中文", languageCode = "zh-TW"),
                item("cn", language = "简体中文", languageCode = "zh-CN"),
            ),
        )
        assertEquals("cn", picked?.id)
    }

    @Test
    fun fallsBackToOtherLanguageWhenNoChinese() {
        val picked = preferredSubtitle(
            listOf(
                item("eng", language = "English", languageCode = "eng"),
                item("jpn", language = "日本語", languageCode = "jpn"),
            ),
        )
        assertEquals("eng", picked?.id)
    }

    @Test
    fun detectsSimplifiedFromNameWhenMetaMissing() {
        val picked = preferredSubtitle(
            listOf(
                item("a", name = "【简日双语】第1集.ass"),
                item("b", language = "Japanese"),
            ),
        )
        assertEquals("a", picked?.id)
    }

    @Test
    fun noUsableSubtitleMeansNone() {
        assertNull(preferredSubtitle(listOf(item("x", language = "简体中文", usable = false))))
        assertNull(preferredSubtitle(emptyList()))
    }

    @Test
    fun skipsUnusableEvenWhenRankedFirst() {
        val picked = preferredSubtitle(
            listOf(
                item("bad-cn", language = "简体中文", usable = false),
                item("tw", language = "繁体中文"),
            ),
        )
        assertEquals("tw", picked?.id)
    }

    @Test
    fun languageKeyGroupsChineseVariantsButKeepsOthers() {
        assertEquals("zh-0", subtitleLanguageKey(item("a", languageCode = "chs")))
        assertEquals("zh-0", subtitleLanguageKey(item("b", languageCode = "zh-CN")))
        assertEquals("zh-2", subtitleLanguageKey(item("c", languageCode = "zh-TW")))
        assertEquals("jpn", subtitleLanguageKey(item("d", languageCode = "jpn")))
    }

    @Test
    fun restoresManualLanguageAcrossEpisodes() {
        val nextEpisode = listOf(
            item("jpn-2", language = "日本語", languageCode = "jpn"),
            item("chs-2", language = "简体中文", languageCode = "zh-CN"),
        )
        val pref = subtitlePrefValue(item("chs-1", language = "简体中文", languageCode = "zh-CN"))
        assertEquals("zh-0", pref)
        assertEquals("chs-2", matchSubtitleByKey(nextEpisode, pref)?.id)
    }

    @Test
    fun fallsBackToDefaultChainWhenPreferredLanguageMissing() {
        val candidates = listOf(item("eng-2", language = "English", languageCode = "eng"))
        assertNull(matchSubtitleByKey(candidates, "jpn"))
        assertEquals("eng-2", preferredSubtitle(candidates)?.id)
    }

    @Test
    fun manualOffIsPersistable() {
        assertEquals("off", subtitlePrefValue(null))
    }
}
