package app.aniplayer.ui.playback

import app.aniplayer.shared.model.DanmakuFontEntry
import app.aniplayer.shared.model.UiFontEntry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PlayerSubtitleFontsTest {
    @Test
    fun `mergeSubtitleFontOptions includes builtins, server fonts, and ui fonts with deduplication`() {
        val serverFonts = listOf(
            DanmakuFontEntry(
                id = "sub-1",
                name = "FZLanTingHei.ttf",
                family = "方正兰亭黑",
                url = "/api/v1/danmaku/fonts/sub-1",
                source = "uploaded",
            ),
            DanmakuFontEntry(
                id = "sub-1",
                name = "Duplicate.ttf",
                family = "重复条目",
                url = "/api/v1/danmaku/fonts/sub-1",
                source = "uploaded",
            ),
            DanmakuFontEntry(
                id = "blank-url",
                name = "NoUrl.ttf",
                family = "无链接",
                url = "",
                source = "system",
            ),
        )
        val uiFonts = listOf(
            UiFontEntry(
                id = "ui-1",
                name = "LXGWWenKai.ttf",
                url = "/api/v1/ui/fonts/ui-1",
            ),
        )

        val merged = mergeSubtitleFontOptions(serverFonts, uiFonts)
        assertEquals(BUILTIN_SUBTITLE_FONTS.size + 2, merged.size)
        assertEquals(BUILTIN_SUBTITLE_FONTS.map { it.id }, merged.take(BUILTIN_SUBTITLE_FONTS.size).map { it.id })

        val serverEntry = merged.first { it.id == "sub-1" }
        assertEquals("方正兰亭黑", serverEntry.label)
        assertEquals("uploaded", serverEntry.source)

        val uiEntry = merged.first { it.id == "ui:ui-1" }
        assertEquals("LXGWWenKai.ttf", uiEntry.label)
        assertEquals("ui", uiEntry.source)
        assertTrue(merged.none { it.id == "blank-url" })
    }

    @Test
    fun `builtinTypefaceForId returns null for default or unknown ids`() {
        assertNull(builtinTypefaceForId(""))
        assertNull(builtinTypefaceForId("uploaded-font-id"))
    }
}
