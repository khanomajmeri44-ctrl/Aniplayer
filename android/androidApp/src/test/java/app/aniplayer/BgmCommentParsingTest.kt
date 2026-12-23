package app.aniplayer

import app.aniplayer.ui.screens.BgmBlock
import app.aniplayer.ui.screens.BgmSegment
import app.aniplayer.ui.screens.BgmTextStyle
import app.aniplayer.ui.screens.bgmDirectImageFallback
import app.aniplayer.ui.screens.blocksOf
import app.aniplayer.ui.screens.parseBgmEpComments
import app.aniplayer.ui.screens.parseBgmMessageHtml
import app.aniplayer.ui.screens.proxiedBgmImageUrl
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 用 bgm.tv/ep 页面真实结构锁住吐槽箱解析（官方 v0 API 无评论端点）。 */
class BgmCommentParsingTest {

    @Test
    fun parsesEpPageBlocksIntoComments() {
        val page = """
            <html><body>
            <div id="post_12919" class="light_odd row row_reply clearit" data-item-user="dsm">
              <div class="post_actions re_info"><div class="action"><small>
                <a href="#post_12919" class="floor-anchor">#1</a> - 2011-1-7 09:19</small></div></div>
              <a href="/user/dsm" class="avatar"><span class="avatarNeue avatarReSize40 ll"
                style="background-image:url('//lain.bgm.tv/pic/user/l/000/00/85/8520.jpg?r=1')"></span></a>
              <div class="inner"><strong><a href="/user/dsm" class="l">_(・ω・｣ DSM∠)_</a></strong>
                <div class="reply_content"><div class="message clearit">
                  沙发<br />
                  <span style="text-decoration: line-through;">下载中</span><br />
                  好耶<img src="/img/smiles/bgm/20.png" smileid="36" class="smile" alt="(bgm20)" />
                </div>
                <div class="likes_grid" id="likes_grid_12919"></div></div></div></div>
            <div id="post_12920" class="light_even row row_reply clearit" data-item-user="carening">
              <div class="post_actions re_info"><div class="action"><small>
                <a href="#post_12920" class="floor-anchor">#2</a> - 2011-1-7 10:47</small></div></div>
              <div class="inner"><strong><a href="/user/carening">carening</a></strong>
                <div class="reply_content"><div class="message clearit">前排</div>
                <div class="likes_grid"></div></div></div></div>
            </body></html>
        """.trimIndent()
        val comments = parseBgmEpComments(page)
        assertEquals(2, comments.size)
        assertEquals("_(・ω・｣ DSM∠)_", comments[0].nickname)
        // 头像走服务端代理路径(客户端直连 lain.bgm.tv 常不可达), 保留 ?r= 查询串
        assertEquals(
            "/api/v1/media/image?purpose=bangumi&url=" +
                "https%3A%2F%2Flain.bgm.tv%2Fpic%2Fuser%2Fl%2F000%2F00%2F85%2F8520.jpg%3Fr%3D1",
            comments[0].avatarUrl,
        )
        assertEquals("2011-1-7 09:19", comments[0].date)
        assertEquals("carening", comments[1].nickname)
        assertEquals("", comments[1].avatarUrl)
    }

    @Test
    fun messageHtmlMapsStylesEmoticonsAndImages() {
        val html = """
            普通<b>加粗</b>&amp;&lt;转义&gt;<br />
            <span style="text-decoration: line-through;">删除线</span>
            <span style="text-decoration: underline;">下划线</span>
            <span style="font-weight: bold;">粗体span</span>
            <img src="/img/smiles/bgm/20.png" class="smile" alt="(bgm20)" />
            <img src="/img/smiles/blake/21.gif" class="smile" alt="(blake_21)" />
            <img src="https://img.example/pic.jpg" class="code" />
            <a href="https://bgm.tv/subject/9717">链接</a>
            @小白 <small>小字</small>
        """.trimIndent()
        val segments = parseBgmMessageHtml(html)
        val strike = segments.filterIsInstance<BgmSegment.Text>().first { it.text == "删除线" }
        assertTrue(BgmTextStyle.STRIKE in strike.styles)
        val underline = segments.filterIsInstance<BgmSegment.Text>().first { it.text == "下划线" }
        assertTrue(BgmTextStyle.UNDERLINE in underline.styles)
        val bold = segments.filterIsInstance<BgmSegment.Text>().first { it.text == "粗体span" }
        assertTrue(BgmTextStyle.BOLD in bold.styles)
        val boldTag = segments.filterIsInstance<BgmSegment.Text>().first { it.text == "加粗" }
        assertTrue(BgmTextStyle.BOLD in boldTag.styles)
        val decoded = segments.filterIsInstance<BgmSegment.Text>().map { it.text }
        assertTrue(decoded.any { it == "普通" })
        assertTrue(decoded.any { it.startsWith("&<转义>") })
        val emo1 = segments.filterIsInstance<BgmSegment.Emoticon>().first { it.code == "(bgm20)" }
        assertEquals(
            "/api/v1/media/image?purpose=bangumi&url=https%3A%2F%2Fbgm.tv%2Fimg%2Fsmiles%2Fbgm%2F20.png",
            emo1.src,
        )
        val emo2 = segments.filterIsInstance<BgmSegment.Emoticon>().first { it.code == "(blake_21)" }
        assertEquals(
            "/api/v1/media/image?purpose=bangumi&url=https%3A%2F%2Fbgm.tv%2Fimg%2Fsmiles%2Fblake%2F21.gif",
            emo2.src,
        )
        val image = segments.filterIsInstance<BgmSegment.Image>().single()
        assertEquals("https://img.example/pic.jpg", image.url)
        val link = segments.filterIsInstance<BgmSegment.Text>().first { it.text == "链接" }
        assertTrue(BgmTextStyle.LINK in link.styles)
        assertEquals("https://bgm.tv/subject/9717", link.linkUrl)
        val mention = segments.filterIsInstance<BgmSegment.Text>().first { it.text == "@小白" }
        assertTrue(BgmTextStyle.MENTION in mention.styles)
        val small = segments.filterIsInstance<BgmSegment.Text>().first { it.text.contains("小字") }
        assertTrue(BgmTextStyle.STRIKE !in small.styles)
    }

    @Test
    fun bgmImageUrlsGoThroughServerProxy() {
        // 协议相对/站内相对/带查询串统一绝对化后代理; 外站直连不变
        assertEquals(
            "/api/v1/media/image?purpose=bangumi&url=https%3A%2F%2Flain.bgm.tv%2Fpic%2Fuser%2Fl%2F1.jpg%3Fr%3D9",
            proxiedBgmImageUrl("//lain.bgm.tv/pic/user/l/1.jpg?r=9"),
        )
        assertEquals(
            "/api/v1/media/image?purpose=bangumi&url=https%3A%2F%2Fbgm.tv%2Fimg%2Fsmiles%2Fbgm%2F20.png",
            proxiedBgmImageUrl("/img/smiles/bgm/20.png"),
        )
        assertEquals("https://img.example/pic.jpg", proxiedBgmImageUrl("https://img.example/pic.jpg"))
        // 相似域名不得误命中
        assertEquals("https://evil.bgm.tv.example.net/a.png", proxiedBgmImageUrl("https://evil.bgm.tv.example.net/a.png"))
    }

    @Test
    fun directFallbackRestoresProxiedUrl() {
        val proxied = proxiedBgmImageUrl("//lain.bgm.tv/pic/user/l/1.jpg?r=9")
        assertEquals("https://lain.bgm.tv/pic/user/l/1.jpg?r=9", bgmDirectImageFallback(proxied))
        assertNull(bgmDirectImageFallback("https://img.example/pic.jpg"))
        assertNull(bgmDirectImageFallback("/api/v1/media/image?purpose=bangumi&url="))
    }

    @Test
    fun quoteBecomesSeparateBlock() {
        val html = """
            前文<div class="quote"><q>引用的原话</q></div>后文
            <img src="https://img.example/2.png" />
        """.trimIndent()
        val blocks = blocksOf(parseBgmMessageHtml(html))
        assertEquals(4, blocks.size)
        assertTrue(blocks[0] is BgmBlock.Rich)
        assertTrue((blocks[0] as BgmBlock.Rich).segments.any { it is BgmSegment.Text && it.text.contains("前文") })
        assertTrue(blocks[1] is BgmBlock.Quote)
        assertEquals("引用的原话", (blocks[1] as BgmBlock.Quote).content)
        assertTrue(blocks[2] is BgmBlock.Rich)
        assertTrue(blocks[3] is BgmBlock.Image)
    }
}
