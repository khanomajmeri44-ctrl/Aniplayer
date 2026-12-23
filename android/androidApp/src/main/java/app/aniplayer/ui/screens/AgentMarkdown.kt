package app.aniplayer.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import android.content.Intent
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.TextLayoutResult

/** 行内片段: 纯文本 / 加粗 / 行内代码 / 链接 / 删除线。 */
data class AgentMdInline(
    val text: String,
    val bold: Boolean = false,
    val code: Boolean = false,
    val link: String? = null,
    val strike: Boolean = false,
)

/** Agent 回答的轻量 Markdown 块(与网页端 AgentMarkdown.tsx 同一子集, 另加表格)。 */
sealed class AgentMdBlock {
    data class Paragraph(val inline: List<AgentMdInline>) : AgentMdBlock()
    data class Heading(val text: String) : AgentMdBlock()
    data class BulletList(val items: List<List<AgentMdInline>>) : AgentMdBlock()
    data class NumberedList(val items: List<List<AgentMdInline>>) : AgentMdBlock()
    data class CodeBlock(val code: String) : AgentMdBlock()
    data class Quote(val inline: List<AgentMdInline>) : AgentMdBlock()
    data object HorizontalRule : AgentMdBlock()
    data class Table(val header: List<String>, val rows: List<List<String>>) : AgentMdBlock()
}

private val INLINE_TOKEN = Regex("(\\*\\*[^*]+\\*\\*|~~[^~]+~~|`[^`]+`|\\[[^\\]]+\\]\\(https?://[^\\s)]+\\))")
private val LINK_TOKEN = Regex("\\[([^\\]]+)\\]\\((https?://[^\\s)]+)\\)")
private val BULLET_PREFIX = Regex("^\\s*[-*] ")
private val NUMBERED_PREFIX = Regex("^\\s*\\d+[.)] ")
private val TABLE_SEPARATOR_CELL = Regex("^:?-{2,}:?$")
private val QUOTE_PREFIX = Regex("^\\s{0,3}> ?")
private val HORIZONTAL_RULE = Regex("^\\s*(?:-{3,}|\\*{3,})\\s*$")

fun parseAgentInline(text: String): List<AgentMdInline> {
    val out = mutableListOf<AgentMdInline>()
    var cursor = 0
    for (match in INLINE_TOKEN.findAll(text)) {
        if (match.range.first > cursor) out += AgentMdInline(text.substring(cursor, match.range.first))
        val token = match.value
        out += when {
            token.startsWith("**") -> AgentMdInline(token.trim('*'), bold = true)
            token.startsWith("~~") -> AgentMdInline(token.trim('~'), strike = true)
            token.startsWith("`") -> AgentMdInline(token.trim('`'), code = true)
            token.startsWith("[") -> {
                val link = LINK_TOKEN.find(token)
                AgentMdInline(link?.groupValues?.get(1) ?: token, link = link?.groupValues?.get(2))
            }
            else -> AgentMdInline(token)
        }
        cursor = match.range.last + 1
    }
    if (cursor < text.length) out += AgentMdInline(text.substring(cursor))
    return out.filter { it.text.isNotEmpty() }
}

fun parseAgentMarkdown(content: String): List<AgentMdBlock> {
    val blocks = mutableListOf<AgentMdBlock>()
    // Kotlin 的 Regex.split 不保留捕获组(与 JS 不同), 代码围栏必须 findAll 显式定位
    val fence = Regex("```[^\\n]*\\n[\\s\\S]*?```|```[^\\n]*")
    var fenceCursor = 0
    for (match in fence.findAll(content)) {
        if (match.range.first > fenceCursor) {
            blocks += parseProse(content.substring(fenceCursor, match.range.first))
        }
        blocks += AgentMdBlock.CodeBlock(
            match.value.removePrefix("```").replace(Regex("^[^\n]*\n"), "").removeSuffix("```").trim(),
        )
        fenceCursor = match.range.last + 1
    }
    if (fenceCursor < content.length) {
        blocks += parseProse(content.substring(fenceCursor))
    }
    return blocks
}

private val HEADING_PREFIX = Regex("^#{1,6}\\s+(.*)$")

private fun parseProse(segment: String): List<AgentMdBlock> {
    val blocks = mutableListOf<AgentMdBlock>()
    for (paragraph in segment.split(Regex("\\n\\s*\\n"))) {
        val lines = paragraph.split('\n').map { it.trimEnd() }.filter { it.isNotBlank() }
        if (lines.isEmpty()) continue
        if (lines.size == 1 && HORIZONTAL_RULE.matches(lines[0])) {
            blocks += AgentMdBlock.HorizontalRule
            continue
        }
        if (lines.all { QUOTE_PREFIX.containsMatchIn(it) }) {
            blocks += AgentMdBlock.Quote(
                parseAgentInline(lines.joinToString("\n") { QUOTE_PREFIX.replaceFirst(it, "") }),
            )
            continue
        }
        if (lines.all { it.trimStart().startsWith("|") }) {
            blocks += parseMdTable(lines)
            continue
        }
        if (lines.size == 1) {
            HEADING_PREFIX.find(lines[0])?.let { match ->
                blocks += AgentMdBlock.Heading(match.groupValues[1].trim())
                continue
            }
        }
        if (lines.all { BULLET_PREFIX.containsMatchIn(it) }) {
            blocks += AgentMdBlock.BulletList(lines.map { parseAgentInline(BULLET_PREFIX.replaceFirst(it, "")) })
            continue
        }
        if (lines.all { NUMBERED_PREFIX.containsMatchIn(it) }) {
            blocks += AgentMdBlock.NumberedList(lines.map { parseAgentInline(NUMBERED_PREFIX.replaceFirst(it, "")) })
            continue
        }
        blocks += AgentMdBlock.Paragraph(parseAgentInline(lines.joinToString("\n")))
    }
    return blocks
}

private fun parseMdTable(lines: List<String>): AgentMdBlock.Table {
    val rows = lines.map { line ->
        line.trim().removePrefix("|").removeSuffix("|").split("|").map { it.trim() }
    }
    val hasHeaderSeparator = rows.size >= 2 && rows[1].isNotEmpty() && rows[1].all { TABLE_SEPARATOR_CELL.matches(it) }
    return if (hasHeaderSeparator) {
        AgentMdBlock.Table(header = rows.first(), rows = rows.drop(2))
    } else {
        AgentMdBlock.Table(header = emptyList(), rows = rows)
    }
}

/** 按列内容长度分配权重, 让表格各列对齐。 */
private fun tableColumnWeights(header: List<String>, rows: List<List<String>>, columnCount: Int): List<Float> =
    List(columnCount) { column ->
        val longest = maxOf(
            header.getOrNull(column)?.length ?: 0,
            rows.maxOfOrNull { row -> row.getOrNull(column)?.length ?: 0 } ?: 0,
        )
        (longest.coerceIn(3, 22)).toFloat()
    }

@Composable
fun AgentMarkdownText(content: String, modifier: Modifier = Modifier) {
    val blocks = remember(content) { parseAgentMarkdown(content) }
    val context = LocalContext.current
    Column(modifier, verticalArrangement = Arrangement.spacedBy(4.dp)) {
        blocks.forEach { block ->
            when (block) {
                is AgentMdBlock.Paragraph -> AgentMdInlineText(block.inline, modifier = Modifier.fillMaxWidth())
                is AgentMdBlock.Heading -> Text(
                    block.text,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.padding(top = 2.dp),
                )
                is AgentMdBlock.BulletList -> block.items.forEach { item ->
                    Row {
                        Text("•  ", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.75f))
                        AgentMdInlineText(item, modifier = Modifier.weight(1f))
                    }
                }
                is AgentMdBlock.NumberedList -> block.items.forEachIndexed { index, item ->
                    Row {
                        Text("${index + 1}. ", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.75f))
                        AgentMdInlineText(item, modifier = Modifier.weight(1f))
                    }
                }
                is AgentMdBlock.CodeBlock -> Surface(
                    shape = RoundedCornerShape(8.dp),
                    color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.07f),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        block.code,
                        style = MaterialTheme.typography.bodySmall,
                        fontFamily = FontFamily.Monospace,
                        color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.92f),
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp),
                    )
                }
                is AgentMdBlock.Quote -> Row {
                    Box(
                        Modifier
                            .padding(top = 2.dp, bottom = 2.dp)
                            .width(2.dp)
                            .height(18.dp)
                            .background(MaterialTheme.colorScheme.onSurface.copy(alpha = 0.35f), RoundedCornerShape(1.dp)),
                    )
                    AgentMdInlineText(
                        block.inline,
                        modifier = Modifier.padding(start = 8.dp).fillMaxWidth(),
                    )
                }
                is AgentMdBlock.HorizontalRule -> Box(
                    Modifier
                        .fillMaxWidth()
                        .padding(vertical = 4.dp)
                        .height(1.dp)
                        .background(MaterialTheme.colorScheme.onSurface.copy(alpha = 0.20f)),
                )
                is AgentMdBlock.Table -> AgentMdTable(block.header, block.rows)
            }
        }
    }
}

@Composable
private fun AgentMdInlineText(inline: List<AgentMdInline>, modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val linkColor = app.aniplayer.ui.theme.LightBlueText
    val codeBackground = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.08f)
    val annotated = remember(inline, linkColor, codeBackground) { buildAgentMdAnnotated(inline, linkColor, codeBackground) }
    val layout = remember { androidx.compose.runtime.mutableStateOf<TextLayoutResult?>(null) }
    Text(
        annotated,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.94f),
        onTextLayout = { layout.value = it },
        modifier = modifier.pointerInput(inline) {
            detectTapGestures { position ->
                layout.value?.let { result ->
                    val offset = result.getOffsetForPosition(position)
                    // tag 必须与 buildAgentMdAnnotated push 的 BGM_MD_URL 一致：
                    // 历史上这里查询 "BGM_URL"，永远匹配不到注解，小寻回复里的
                    // markdown 链接全部点不动。
                    annotated.getStringAnnotations(BGM_MD_URL, offset, offset).firstOrNull()?.let { annotation ->
                        runCatching {
                            // 只放行网页链接: Agent/远端内容若携带 intent:// 等 schemes,
                            // 可显式定向到其他应用的导出组件 (VULN-032)。
                            val target = android.net.Uri.parse(annotation.item)
                            if (target.scheme == "http" || target.scheme == "https") {
                                context.startActivity(
                                    Intent(Intent.ACTION_VIEW, target)
                                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                                )
                            }
                        }
                    }
                }
            }
        },
    )
}

private const val BGM_MD_URL = "BGM_MD_URL"

private fun buildAgentMdAnnotated(
    inline: List<AgentMdInline>,
    linkColor: Color,
    codeBackground: Color,
): AnnotatedString = buildAnnotatedString {
    inline.forEach { part ->
        if (part.link != null) {
            pushStringAnnotation(BGM_MD_URL, part.link)
            pushStyle(SpanStyle(color = linkColor, textDecoration = androidx.compose.ui.text.style.TextDecoration.Underline))
        }
        if (part.bold) pushStyle(SpanStyle(fontWeight = FontWeight.Bold))
        if (part.strike) pushStyle(SpanStyle(textDecoration = androidx.compose.ui.text.style.TextDecoration.LineThrough))
        if (part.code) pushStyle(SpanStyle(fontFamily = FontFamily.Monospace, background = codeBackground))
        append(part.text)
        if (part.code) pop()
        if (part.strike) pop()
        if (part.bold) pop()
        if (part.link != null) { pop(); pop() }
    }
}

@Composable
private fun AgentMdTable(header: List<String>, rows: List<List<String>>) {
    val columnCount = maxOf(header.size, rows.maxOfOrNull { it.size } ?: 0)
    if (columnCount == 0) return
    val weights = tableColumnWeights(header, rows, columnCount)
    Surface(
        shape = RoundedCornerShape(8.dp),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.72f),
        modifier = Modifier
            .fillMaxWidth()
            .horizontalScroll(rememberScrollState()),
    ) {
        Column {
            if (header.isNotEmpty()) {
                Row {
                    repeat(columnCount) { column ->
                        AgentMdTableCell(
                            header.getOrNull(column).orEmpty(),
                            bold = true,
                            weight = weights[column],
                        )
                    }
                }
                HorizontalDivider(thickness = 0.5.dp, color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.24f))
            }
            rows.forEachIndexed { index, row ->
                Row {
                    repeat(columnCount) { column ->
                        AgentMdTableCell(
                            row.getOrNull(column).orEmpty(),
                            bold = false,
                            weight = weights[column],
                        )
                    }
                }
                if (index < rows.lastIndex) {
                    HorizontalDivider(thickness = 0.5.dp, color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.10f))
                }
            }
        }
    }
}

@Composable
private fun AgentMdTableCell(text: String, bold: Boolean, weight: Float, modifier: Modifier = Modifier) {
    val linkColor = app.aniplayer.ui.theme.LightBlueText
    val codeBackground = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.08f)
    Text(
        remember(text, linkColor, codeBackground) {
            buildAgentMdAnnotated(parseAgentInline(text), linkColor, codeBackground)
        },
        style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.92f),
        fontWeight = if (bold) FontWeight.Bold else FontWeight.Normal,
        modifier = modifier.padding(horizontal = 8.dp, vertical = 5.dp),
    )
}
