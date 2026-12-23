package app.aniplayer

import app.aniplayer.shared.model.AgentUiStream
import app.aniplayer.ui.components.agentui.AgentInternalRoute
import app.aniplayer.ui.components.agentui.AgentUiAction
import app.aniplayer.ui.components.agentui.AgentUiActionHandlers
import app.aniplayer.ui.components.agentui.buildAgentUiScope
import app.aniplayer.ui.components.agentui.dedupeAgentUiDocuments
import app.aniplayer.ui.components.agentui.dispatchAgentUiAction
import app.aniplayer.ui.components.agentui.evaluateExpression
import app.aniplayer.ui.components.agentui.evaluateTemplate
import app.aniplayer.ui.components.agentui.formatAgentElapsed
import app.aniplayer.ui.components.agentui.isSafeExternalUrl
import app.aniplayer.ui.components.agentui.isSafeInternalPath
import app.aniplayer.ui.components.agentui.isSafeLocalImageUrl
import app.aniplayer.ui.components.agentui.normalizeAgentUiDocument
import app.aniplayer.ui.components.agentui.parseAgentInternalRoute
import app.aniplayer.ui.components.agentui.parseStreamingAgentUi
import app.aniplayer.ui.components.agentui.readStatePath
import app.aniplayer.ui.components.agentui.writeStatePath
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AgentUiProtocolTest {

    private val json = Json { ignoreUnknownKeys = true; isLenient = true }

    @Test
    fun normalizeValidDocumentPreservesSafeUrlsAndBlocksUnsafeOnes() {
        val raw = json.parseToJsonElement(
            """
            {
              "version": 1,
              "title": "恋爱番精选推荐",
              "state": {
                "items": [
                  { "title": "CLANNAD", "score": 8.4, "id": 51, "cover": "/api/v1/agent/ui/image?url=https%3A%2F%2Flain.bgm.tv%2Fa.jpg" }
                ]
              },
              "root": {
                "id": "grid1",
                "type": "grid",
                "props": { "columns": 2, "dangerouslySetInnerHTML": "<script>alert(1)</script>" },
                "children": [
                  {
                    "id": "card1",
                    "type": "card",
                    "each": { "items": "{{ items }}", "as": "it" },
                    "props": { "title": "{{ it.title }}" },
                    "children": [
                      { "id": "img1", "type": "image", "props": { "src": "{{ it.cover }}", "alt": "{{ it.title }}" } },
                      {
                        "id": "btn1",
                        "type": "button",
                        "props": { "label": "去 Bangumi 看看", "variant": "primary" },
                        "action": { "type": "external", "href": "https://bgm.tv/subject/{{ it.id }}" }
                      },
                      {
                        "id": "badBtn",
                        "type": "button",
                        "props": { "label": "坏链接" },
                        "action": { "type": "external", "href": "javascript:alert(1)" }
                      }
                    ]
                  }
                ]
              }
            }
            """.trimIndent(),
        )

        val doc = normalizeAgentUiDocument(raw)
        assertNotNull(doc)
        assertEquals("恋爱番精选推荐", doc!!.title)
        assertFalse(doc.root.props.containsKey("dangerouslySetInnerHTML"))
        val card = doc.root.children.single()
        assertEquals("{{ items }}", card.each?.items)
        assertEquals("it", card.each?.alias)
        val btn = card.children[1]
        assertEquals("external", btn.action?.type)
        assertEquals("https://bgm.tv/subject/{{ it.id }}", btn.action?.href)
        val badBtn = card.children[2]
        assertNull(badBtn.action)
    }

    @Test
    fun dedupeDocumentsKeepsLatestForMatchingTitles() {
        val doc1 = normalizeAgentUiDocument(
            json.parseToJsonElement("""{"version":1,"title":"恋爱番推荐","root":{"type":"text","props":{"text":"v1"}}}"""),
        )!!
        val doc2 = normalizeAgentUiDocument(
            json.parseToJsonElement("""{"version":1,"title":"评分对比","root":{"type":"text","props":{"text":"chart"}}}"""),
        )!!
        val doc3 = normalizeAgentUiDocument(
            json.parseToJsonElement("""{"version":1,"title":"  恋爱番推荐 ","root":{"type":"text","props":{"text":"v2"}}}"""),
        )!!

        val deduped = dedupeAgentUiDocuments(listOf(doc1, doc2, doc3))
        assertEquals(2, deduped.size)
        assertEquals("v2", deduped[0].root.props["text"])
        assertEquals("评分对比", deduped[1].title)
    }

    @Test
    fun parseStreamingAgentUiRepairsTruncatedJsonPrefix() {
        val partial = """{"document":{"version":1,"title":"流式卡片预览","root":{"type":"stack","children":[{"type":"text","props":{"text":"正在生成推荐"""
        val doc = parseStreamingAgentUi(AgentUiStream(tool = "render_ui", arguments = partial))
        assertNotNull(doc)
        assertEquals("流式卡片预览", doc!!.title)
        assertEquals("stack", doc.root.type)
        assertEquals("正在生成推荐", doc.root.children.first().props["text"])
        assertNull(parseStreamingAgentUi(AgentUiStream(tool = "other_tool", arguments = partial)))
    }

    @Test
    fun expressionEvaluatorHandlesTemplatesLogicMathAndBlocksForbiddenKeys() {
        val state = mapOf<String, Any?>(
            "filter" to "all",
            "items" to listOf(
                mapOf("title" to "芙莉莲", "score" to 8.95, "tags" to listOf("奇幻", "治愈")),
            ),
        )
        val scope = buildAgentUiScope(state, mapOf("it" to (state["items"] as List<*>)[0], "index" to 0.0))

        assertEquals("芙莉莲 · 8.95 分", evaluateTemplate("{{ it.title }} · {{ it.score.toFixed(2) }} 分", scope))
        assertEquals("高分推荐", evaluateExpression("it.score >= 8.5 ? '高分推荐' : '一般'", scope))
        assertEquals(true, evaluateExpression("it.tags.includes('治愈') && filter === 'all'", scope))
        assertEquals(9.0, evaluateExpression("Math.round(it.score)", scope))
        assertEquals("奇幻 / 治愈", evaluateExpression("it.tags.join(' / ')", scope))
        assertEquals(state["items"], evaluateTemplate("{{ items }}", scope))

        // 禁用原型链访问与 eval
        assertNull(evaluateExpression("it.__proto__", scope))
        assertNull(evaluateExpression("it.constructor", scope))
        assertNull(evaluateExpression("eval('1+1')", scope))
    }

    @Test
    fun statePathReadWriteAndSetActionWorkImmutably() {
        val initial = mapOf<String, Any?>("tab" to "all", "nested" to mapOf("count" to 1.0))
        var current = initial
        val sent = mutableListOf<String>()
        val handlers = AgentUiActionHandlers(
            onNavigate = {},
            onExternalUrl = {},
            onSend = { sent.add(it) },
            onCopy = {},
            onNotice = {},
        )
        val scope = buildAgentUiScope(current)
        dispatchAgentUiAction(
            action = AgentUiAction(type = "set", updates = mapOf("tab" to "romance", "nested.count" to "{{ nested.count + 2 }}")),
            scope = scope,
            updateState = { updater -> current = updater(current) },
            handlers = handlers,
        )
        assertEquals("romance", readStatePath(current, "tab"))
        assertEquals(3.0, readStatePath(current, "nested.count"))
        assertEquals("all", readStatePath(initial, "tab"))

        val updated = writeStatePath(current, "_private", "blocked")
        assertNull(readStatePath(updated, "_private"))

        dispatchAgentUiAction(
            action = AgentUiAction(type = "send", message = "帮我查 {{ tab }}"),
            scope = buildAgentUiScope(current),
            updateState = {},
            handlers = handlers,
        )
        assertEquals(listOf("帮我查 romance"), sent)
    }

    @Test
    fun urlAndRouteHelpersValidateExpectedPatterns() {
        assertNotNull(isSafeLocalImageUrl("/api/v1/agent/ui/image?url=https%3A%2F%2Flain.bgm.tv%2F1.jpg"))
        assertNull(isSafeLocalImageUrl("https://evil.example/a.jpg"))
        assertNotNull(isSafeInternalPath("/library/42"))
        assertNull(isSafeInternalPath("//evil.example"))
        assertNotNull(isSafeExternalUrl("https://bgm.tv/subject/42"))
        assertNull(isSafeExternalUrl("javascript:alert(1)"))

        assertEquals(AgentInternalRoute.LibraryDetail(42), parseAgentInternalRoute("/library/42"))
        assertEquals(AgentInternalRoute.LibraryDetail(7), parseAgentInternalRoute("/watch/7?ep=2"))
        assertEquals(AgentInternalRoute.Tab("discover"), parseAgentInternalRoute("/discover"))
        assertEquals(AgentInternalRoute.Tab("tasks"), parseAgentInternalRoute("/tasks"))
        assertEquals(AgentInternalRoute.Unknown, parseAgentInternalRoute("/unknown-route"))

        assertEquals("", formatAgentElapsed(0))
        assertEquals("14 秒", formatAgentElapsed(14))
        assertEquals("2 分 05 秒", formatAgentElapsed(125))
    }
}
