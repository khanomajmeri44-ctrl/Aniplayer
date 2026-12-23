package app.aniplayer.ui.theme

import androidx.compose.ui.graphics.toArgb
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 聊天内「一键应用主题」的回复解析测试：JSON / markdown 配色表 / 普通回复。 */
class ThemeChatParseTest {

    @Test
    fun jsonReplyParsesAllRoles() {
        val reply = "好的，这是你要的主题：{\"name\":\"樱粉\",\"primary\":\"#FFB7C5\",\"strong\":\"#FF9BB0\"," +
            "\"text\":\"#5B4B49\",\"deep\":\"#8C4A5E\",\"info\":\"#A8E6CF\"} 请查收。"
        val result = parseThemeFromChat(reply)
        val spec = result?.spec!!
        assertEquals("樱粉", spec.name)
        assertEquals(0xFFFFB7C5.toInt(), spec.primary.toArgb())
        assertEquals(0xFFFF9BB0.toInt(), spec.primaryStrong.toArgb())
        assertEquals(0xFF5B4B49.toInt(), spec.primaryText.toArgb())
        assertEquals(0xFFA8E6CF.toInt(), spec.info.toArgb())
    }

    @Test
    fun jsonReplyWithSplashParsesKey() {
        val reply = "主题好了：{\"name\":\"樱粉\",\"primary\":\"#FFB7C5\",\"splash\":\"pink\"} 另外启动图：pink"
        val result = parseThemeFromChat(reply)
        assertNotNull(result)
        assertEquals("pink", result!!.splashKey)
        assertEquals("樱粉", result.spec.name)
    }

    @Test
    fun markdownPaletteTableMapsRoles() {
        // 用户实际会话中的配色表样式（角色列 + 色值列）。
        val reply = """
            好嘞，给你一套「奶昔马卡龙」主题。整体思路是高明度低饱和。

            | 用途 | 色值 | 说明 |
            | --- | --- | --- |
            | 主色（按钮/进度条） | #FFB7C5 樱花粉 | 界面的主角音 |
            | 主色深阶（悬停/按下） | #FF9BB0 | 比主色深一档 |
            | 辅助色 | #A8E6CF 薄荷奶绿 | 标签、已看完标记 |
            | 高光色 | #FFF3B0 柠檬奶油 | 评分星星、徽章 |
            | 正文文字 | #5B4B49 莓果棕 | 别用纯黑 |
            | 次要文字 | #9A8C98 雾灰紫 | 副标题、集数信息 |

            启动图：violet
        """.trimIndent()
        val result = parseThemeFromChat(reply)
        val spec = result?.spec!!
        // 主色：不含「深」的主色行。
        assertEquals(0xFFFFB7C5.toInt(), spec.primary.toArgb())
        // 深阶行单独映射 strong。
        assertEquals(0xFFFF9BB0.toInt(), spec.primaryStrong.toArgb())
        // 正文文字行映射 primaryText。
        assertEquals(0xFF5B4B49.toInt(), spec.primaryText.toArgb())
        // 辅助色行映射 info。
        assertEquals(0xFFA8E6CF.toInt(), spec.info.toArgb())
        assertEquals("violet", result.splashKey)
    }

    @Test
    fun ordinaryReplyReturnsNull() {
        // 普通找番回复：无 JSON 配色、无「主色」行——不应出现一键应用按钮。
        val reply = "帮你整理出 4 个候选。推荐卡片会标明来源和匹配依据，下载仍等你确认。"
        assertNull(parseThemeFromChat(reply))
    }

    @Test
    fun noColorReplyReturnsNull() {
        assertNull(parseThemeFromChat("今天，想看什么故事？"))
    }

    @Test
    fun darkTableWithAccentLabelMapsRoles() {
        // web 2026-09-29 修复的同源回归：「主强调色」不含「主色」子串、「背景主色」
        // 说明列含「深」——旧整行匹配在安卓上同样概率性失败，现按用途列匹配。
        val reply = """
            | 用途 | 色值 | 说明 |
            |---|---|---|
            | 背景主色 | `#2B2733` | 带紫调的深灰，比纯黑柔和 |
            | 主强调色 | `#F2A9C4` | 柔樱粉，按钮/进度条/选中态 |
            | 副强调色 | `#A8D8D0` | 淡薄荷，链接/标签点缀 |
            | 正文文字 | `#EDE7F2` | 暖白偏紫，长时间看不累 |

            启动图：pink
        """.trimIndent()
        val result = parseThemeFromChat(reply)
        val spec = result?.spec!!
        assertEquals(0xFFF2A9C4.toInt(), spec.primary.toArgb())
        assertEquals(0xFFEDE7F2.toInt(), spec.primaryText.toArgb())
        assertEquals(0xFFA8D8D0.toInt(), spec.info.toArgb())
        assertEquals("pink", result.splashKey)
    }

    @Test
    fun cssVariableReplyMapsRolesNotBackground() {
        // 2026-11-07 用户截图：claude 风格主题请求 → 模型回 ```css 变量清单，
        // 旧解析返回 null 无应用按钮；盲抓首色又会把 --bg 背景色当主题色。
        val reply = """
            为你设计了一套 Claude 风格的暖陶土主题：

            ```css
            :root {
              --bg: #faf9f5;
              --surface: #ffffff;
              --text: #2b2622;
              --accent: #d97757;
              --accent-hover: #c26142;
              --accent-text: #a35537;
              --info: #b45309;
              --border: #e8e2d9;
            }
            ```

            启动图：orange
            字体：rounded
        """.trimIndent()
        val result = parseThemeFromChat(reply)
        val spec = result?.spec!!
        assertEquals(0xFFD97757.toInt(), spec.primary.toArgb())
        assertEquals(0xFFC26142.toInt(), spec.primaryStrong.toArgb())
        assertEquals(0xFFA35537.toInt(), spec.primaryText.toArgb())
        assertEquals(0xFFB45309.toInt(), spec.info.toArgb())
        assertEquals("orange", result.splashKey)
        assertEquals("rounded", result.font)
    }

    @Test
    fun cssPrimaryNamingAndShortHex() {
        val result = parseThemeFromChat("```css\n:root{--primary:#6e7be2;--primary-strong:#5560cf;--link:#808ae8;}\n```")
        val spec = result?.spec!!
        assertEquals(0xFF6E7BE2.toInt(), spec.primary.toArgb())
        assertEquals(0xFF5560CF.toInt(), spec.primaryStrong.toArgb())
        assertEquals(0xFF808AE8.toInt(), spec.info.toArgb())
        val short = parseThemeFromChat("--accent: #d97;")
        assertEquals(0xFFDD9977.toInt(), short?.spec!!.primary.toArgb())
    }

    @Test
    fun cssWithoutAccentReturnsNull() {
        assertNull(parseThemeFromChat(":root { --bg: #faf9f5; --text: #333333; }"))
    }

    @Test
    fun themeReplyPrefersCssRolesOverFirstHex() {
        val reply = ":root { --bg: #faf9f5; --accent: #d97757; }"
        val result = parseThemeReply(reply)
        assertTrue(result is ThemeGenResult.Ready)
        assertEquals(0xFFD97757.toInt(), (result as ThemeGenResult.Ready).spec.primary.toArgb())
    }

    @Test
    fun themeReplyRefusesBackgroundOnlyCss() {
        val result = parseThemeReply(":root { --bg: #faf9f5; --text: #333333; }")
        assertTrue(result is ThemeGenResult.Failed)
    }

    @Test
    fun jsonReplyWithSeparateFontAndProseBgParsesCompletely() {
        val reply = """
            真拿你没办法，Claude 风格给你配好了：
            - **主强调色 `#D97757`**：陶土橙
            - **正文文字 `#29261B`**：暖褐
            - 背景由客户端渲染，Claude 的底色是 `#FAF9F5` 米白

            {"name":"陶泥","primary":"#D97757","strong":"#B85C3E","text":"#29261B","deep":"#8C4530","info":"#6A7BA2"}

            启动图：amber

            字体方面 Claude 搭 **dengxian** 最接近温暖书卷气。
        """.trimIndent()
        val result = parseThemeFromChat(reply)
        assertNotNull(result)
        assertEquals("陶泥", result!!.spec.name)
        assertEquals(0xFFD97757.toInt(), result.spec.primary.toArgb())
        assertEquals(0xFFFAF9F5.toInt(), result.spec.bg?.toArgb())
        assertEquals(0xFF29261B.toInt(), result.spec.ink?.toArgb())
        assertEquals("amber", result.splashKey)
        assertEquals("dengxian", result.font)
    }

    @Test
    fun jsonReplyWithMultipleBracesAndTrailingFontLine() {
        val reply = """
            说明：无需改动 {other: 1}。
            {"name":"暖霜","primary":"#D97757","bg":"#FAF9F5","surface":"#F0EEE6","ink":"#29261B","splash":"amber"}
            附注：{"note":"extra"}
            字体：xiaolai
        """.trimIndent()
        val result = parseThemeFromChat(reply)
        assertNotNull(result)
        assertEquals("暖霜", result!!.spec.name)
        assertEquals(0xFFFAF9F5.toInt(), result.spec.bg?.toArgb())
        assertEquals(0xFFF0EEE6.toInt(), result.spec.surface?.toArgb())
        assertEquals("amber", result.splashKey)
        assertEquals("xiaolai", result.font)
    }

    @Test
    fun bulletListThemeParsesWhenPrimaryLabeled() {
        val reply = """
            - **主强调色 `#D97757`**
            - **按压深阶 `#B85C3E`**
            - **正文文字 `#29261B`**
            - 背景底色 `#FAF9F5`
        """.trimIndent()
        val result = parseThemeFromChat(reply)
        assertNotNull(result)
        assertEquals(0xFFD97757.toInt(), result!!.spec.primary.toArgb())
        assertEquals(0xFFFAF9F5.toInt(), result.spec.bg?.toArgb())
    }

    @Test
    fun fineGrainedV2TokensAndTvOverridesParseWithClamping() {
        val reply = """
            给你配好了暗夜影院主题，手机与 Android TV 均已适配：
            ```json
            {
              "name": "暗夜影院",
              "mode": "dark",
              "primary": "#E5A83C",
              "bg": "#0E1117",
              "bgGradient": "#F59E0B",
              "surface": "#171C26",
              "surfaceAlt": "#202736",
              "ink": "#F3F4F6",
              "muted": "#9CA3AF",
              "border": "#2D3748",
              "navBg": "#111620",
              "navActive": "#3B2F18",
              "buttonBg": "#E5A83C",
              "buttonText": "#14181C",
              "chatUserBg": "#2A2418",
              "chatAssistantBg": "#151A23",
              "cardRadius": 64,
              "buttonRadius": 10,
              "borderWidth": -1,
              "shadowStrength": "strong",
              "glowStrength": 0,
              "glass": false,
              "font": "rounded",
              "fontScale": 1.8,
              "splash": "amber",
              "tv": {
                "focusColor": "#FBBF24",
                "focusGlow": "#F59E0B",
                "focusWidth": 9,
                "focusScale": 1.5,
                "heroScrim": "#090C12",
                "sidebarBg": "#0D1118"
              }
            }
            ```
        """.trimIndent()
        val result = parseThemeFromChat(reply)
        assertNotNull(result)
        val spec = result!!.spec
        assertEquals("dark", spec.mode)
        assertEquals(0xFF0E1117.toInt(), spec.bg?.toArgb())
        assertEquals(0xFFF59E0B.toInt(), spec.bgGradient?.toArgb())
        assertEquals(0xFF171C26.toInt(), spec.surface?.toArgb())
        assertEquals(0xFF202736.toInt(), spec.surfaceAlt?.toArgb())
        assertEquals(0xFF2D3748.toInt(), spec.border?.toArgb())
        assertEquals(0xFF111620.toInt(), spec.navBg?.toArgb())
        assertEquals(0xFF3B2F18.toInt(), spec.navActive?.toArgb())
        assertEquals(0xFF2A2418.toInt(), spec.chatUserBg?.toArgb())
        assertEquals(0xFF151A23.toInt(), spec.chatAssistantBg?.toArgb())
        assertEquals(32f, spec.cardRadiusDp)
        assertEquals(10f, spec.buttonRadiusDp)
        assertEquals(0f, spec.borderWidthDp)
        assertEquals("strong", spec.shadowStrength)
        assertEquals(0f, spec.glowStrength)
        assertEquals(false, spec.glass)
        assertEquals(0xFFFBBF24.toInt(), spec.tvFocusColor?.toArgb())
        assertEquals(0xFFF59E0B.toInt(), spec.tvFocusGlow?.toArgb())
        assertEquals(5f, spec.tvFocusWidthDp)
        assertEquals(1.08f, spec.tvFocusScale)
        assertEquals(0xFF090C12.toInt(), spec.tvHeroScrim?.toArgb())
        assertEquals(0xFF0D1118.toInt(), spec.tvSidebarBg?.toArgb())
        assertEquals("rounded", result.font)
        assertEquals(1.3f, result.fontScale)
        assertEquals("amber", result.splashKey)

        // darkColors respects custom dark bg/surface/border while keeping readable contrast.
        val darkScheme = darkColors(spec)
        assertEquals(0xFF0E1117.toInt(), darkScheme.background.toArgb())
        assertEquals(0xFF171C26.toInt(), darkScheme.surface.toArgb())
        assertEquals(0xFF2D3748.toInt(), darkScheme.outline.toArgb())
    }

    @Test
    fun stripThemeContractHidesRawJsonAndProtectsNavContrast() {
        val reply = """
            谷歌风格给你配好了：
            - 主色 #1A73E8

            {"name":"谷歌蓝","mode":"light","primary":"#1A73E8","navActive":"#1A73E8","glass":false}

            启动图：blue
            字体：default
        """.trimIndent()
        val stripped = stripThemeContractForDisplay(reply)
        assertTrue(stripped.contains("谷歌风格给你配好了"))
        assertTrue(!stripped.contains("\"navActive\""))
        assertTrue(!stripped.contains("启动图：blue"))
        assertTrue(!stripped.contains("字体：default"))

        // Saturated blue active pill must auto-select crisp white text, never blue-on-blue.
        val blue = androidx.compose.ui.graphics.Color(0xFF1A73E8)
        assertEquals(androidx.compose.ui.graphics.Color.White, readableOnColor(blue, blue))
    }
}
