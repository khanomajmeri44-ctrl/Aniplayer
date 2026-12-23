package app.aniplayer

import app.aniplayer.bangumi.BangumiWeb
import app.aniplayer.ui.screens.BgmComment
import app.aniplayer.ui.screens.BgmSegment
import app.aniplayer.ui.screens.BgmTextStyle
import app.aniplayer.ui.screens.buildReplyQuote
import app.aniplayer.ui.screens.plainTextOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 锁住 bgm.tv 网页会话（登录/发吐槽）与回复引用构建的关键解析。 */
class BangumiWebSessionTest {

    @Test
    fun extractsFormhashFromBgmPages() {
        val loginPage = """<form id="loginForm" method="post" name="login" action="/FollowTheRabbit">
            <input type="hidden" name="formhash" value="e92c1b5d">
            <input id="email" name="email" class="inputtext" type="text" />"""
        assertEquals("e92c1b5d", BangumiWeb.formhashOf(loginPage))
        // 无 formhash（登出态章节页/结构变化）应返回 null
        assertNull(BangumiWeb.formhashOf("<html><body>no form here</body></html>"))
    }

    @Test
    fun replyQuoteUsesPlainTextWithTruncation() {
        val segments = listOf(
            BgmSegment.Text("前文 ", setOf(BgmTextStyle.BOLD)),
            BgmSegment.Emoticon("(bgm20)", "https://bgm.tv/img/smiles/bgm/20.png"),
            BgmSegment.Image("https://img.example/pic.jpg"),
            BgmSegment.Text("\n第二段"),
            BgmSegment.Quote("被跳过的引用"),
        )
        val plain = plainTextOf(segments)
        assertEquals("前文 (bgm20)[图片] 第二段", plain)
        val comment = BgmComment(nickname = "小明", segments = segments)
        val quote = buildReplyQuote(comment)
        assertTrue(quote.startsWith("[quote]小明：前文 (bgm20)[图片] 第二段[/quote]"))
        assertTrue(quote.endsWith("\n"))
        // 超长在引用构建时截断到 120 字
        val long = BgmComment(nickname = "小明", segments = listOf(BgmSegment.Text("长".repeat(300))))
        assertEquals(300, plainTextOf(long.segments).length)
        val longQuote = buildReplyQuote(long)
        assertTrue(longQuote.contains("长".repeat(120)))
        assertTrue(!longQuote.contains("长".repeat(121)))
    }

    @Test
    fun episodeCommentFixtureStillParses() {
        val page = """
            <div id="post_1" class="row row_reply clearit">
              <div class="post_actions re_info"><div class="action"><small>
                <a href="#post_1" class="floor-anchor">#1</a> - 2026-9-20 12:00</small></div></div>
              <div class="inner"><strong><a href="/user/tester">tester</a></strong>
                <div class="reply_content"><div class="message clearit">第一条</div>
                <div class="likes_grid"></div></div></div></div>
        """.trimIndent()
        val comments = app.aniplayer.ui.screens.parseBgmEpComments(page)
        assertEquals(1, comments.size)
        assertEquals("tester", comments[0].nickname)
        assertNotNull(comments[0].segments)
    }
}
