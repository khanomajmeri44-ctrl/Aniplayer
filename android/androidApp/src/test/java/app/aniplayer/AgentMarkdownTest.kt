package app.aniplayer

import app.aniplayer.ui.screens.AgentMdBlock
import app.aniplayer.ui.screens.parseAgentMarkdown
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Agent 回答的轻量 Markdown 解析: 表格/列表/代码围栏/行内样式与网页端同一子集。 */
class AgentMarkdownTest {

    @Test
    fun parsesPipeTableWithHeaderSeparator() {
        val blocks = parseAgentMarkdown(
            """
            |集数|状态|速度
            |---|---|---
            |01|下载中|2.5MB/s
            |02|卡死|0
            """.trimIndent(),
        )
        assertEquals(1, blocks.size)
        val table = blocks.first() as AgentMdBlock.Table
        assertEquals(listOf("集数", "状态", "速度"), table.header)
        assertEquals(2, table.rows.size)
        assertEquals("下载中", table.rows[0][1])
    }

    @Test
    fun parsesTableWithoutSeparatorAsAllData() {
        val blocks = parseAgentMarkdown("|01|下载中|\n|02|卡死|")
        val table = blocks.first() as AgentMdBlock.Table
        assertEquals(emptyList<String>(), table.header)
        assertEquals(2, table.rows.size)
    }

    @Test
    fun parsesBoldCodeAndLinks() {
        val blocks = parseAgentMarkdown("**重点** 与 `code` 与 [名称](https://bgm.tv/subject/1)")
        val paragraph = blocks.filterIsInstance<AgentMdBlock.Paragraph>().single()
        val texts = paragraph.inline.map { it.text to it.bold to (it.code to it.link) }
        assertTrue(texts.contains(Pair("重点" to true, false to null)))
        assertTrue(texts.contains(Pair("code" to false, true to null)))
        assertEquals("名称", paragraph.inline.first { it.link != null }.text)
    }

    @Test
    fun parsesBulletAndNumberedLists() {
        val blocks = parseAgentMarkdown("- 第一条\n- 第二条\n\n1. 步骤一\n2. 步骤二")
        val bullets = blocks.filterIsInstance<AgentMdBlock.BulletList>().single()
        val numbered = blocks.filterIsInstance<AgentMdBlock.NumberedList>().single()
        assertEquals(2, bullets.items.size)
        assertEquals(2, numbered.items.size)
        assertTrue(bullets.items[0].single().text.contains("第一条"))
    }

    @Test
    fun parsesCodeFence() {
        val blocks = parseAgentMarkdown("```json\n{\"a\":1}\n```")
        val code = blocks.filterIsInstance<AgentMdBlock.CodeBlock>().single()
        assertEquals("{\"a\":1}", code.code)
    }

    @Test
    fun headingBecomesHeadingBlock() {
        val blocks = parseAgentMarkdown("## 下载体检")
        assertEquals(1, blocks.size)
        assertTrue(blocks.first() is AgentMdBlock.Heading)
        assertEquals("下载体检", (blocks.first() as AgentMdBlock.Heading).text)
    }

    @Test
    fun multiLineParagraphKeepsLineBreaks() {
        val blocks = parseAgentMarkdown("第一行\n第二行")
        val paragraph = blocks.filterIsInstance<AgentMdBlock.Paragraph>().single()
        assertTrue(paragraph.inline.any { it.text.contains("\n") })
    }

    @Test
    fun mixedDocumentSplitsBlocks() {
        val blocks = parseAgentMarkdown("**结论**：找到 2 部。\n\n|番剧|评分|\n|---|---|\n|A|8.1|\n|B|7.2|\n\n- 备注")
        assertEquals(3, blocks.size)
        assertTrue(blocks[0] is AgentMdBlock.Paragraph)
        assertTrue(blocks[1] is AgentMdBlock.Table)
        assertTrue(blocks[2] is AgentMdBlock.BulletList)
    }

    @Test
    fun parsesQuoteRuleAndStrikethrough() {
        val blocks = parseAgentMarkdown("> 资料来源：Bangumi\n> 评分 9.4\n\n---\n\n~~已过期~~ 现价 9.4")
        assertEquals(3, blocks.size)
        val quote = blocks[0] as AgentMdBlock.Quote
        assertTrue(quote.inline.any { it.text.contains("资料来源") })
        assertTrue(blocks[1] is AgentMdBlock.HorizontalRule)
        val paragraph = blocks[2] as AgentMdBlock.Paragraph
        val strike = paragraph.inline.first { it.strike }
        assertEquals("已过期", strike.text)
        assertTrue(paragraph.inline.none { it.text.contains("~~") })
    }

    @Test
    fun tableSeparatorRowsDoNotBecomeHorizontalRules() {
        val blocks = parseAgentMarkdown("|番剧|评分|\n|---|---|\n|A|8.1|")
        assertEquals(1, blocks.size)
        assertTrue(blocks.first() is AgentMdBlock.Table)
    }
}
