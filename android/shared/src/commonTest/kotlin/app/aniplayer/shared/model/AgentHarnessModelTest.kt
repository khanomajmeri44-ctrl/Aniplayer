package app.aniplayer.shared.model

import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class AgentHarnessModelTest {

    private val json = Json { ignoreUnknownKeys = true }

    @Test
    fun parsesModernAgentRunWithStreamingUiAndStages() {
        val raw = """
            {
              "ok": true,
              "run": {
                "id": "run-1",
                "thread_id": "thread-1",
                "job_id": "job-1",
                "status": "researching",
                "mode": "native_tools",
                "query": "推荐恋爱番",
                "created_at": 1700000000.0,
                "result": {
                  "stream_answer": "正在整理推荐列表…",
                  "model_used": "gpt-5.4",
                  "model_mode": "native_tools",
                  "ui": [
                    { "version": 1, "title": "恋爱番推荐", "root": { "type": "text", "props": { "text": "CLANNAD" } } }
                  ],
                  "ui_stream": {
                    "tool": "render_ui",
                    "arguments": "{\"version\":1,\"title\":\"评分对比\""
                  },
                  "stages": [
                    { "round": 1, "text": "已核对 Bangumi 与本地片库" }
                  ],
                  "log": [
                    { "kind": "search", "text": "检索 Bangumi 条目" }
                  ],
                  "jobs": [
                    { "id": "j1", "type": "subscribe", "status": "queued", "title": "订阅 CLANNAD" }
                  ]
                }
              }
            }
        """.trimIndent()

        val payload = json.decodeFromString<AgentRunPayload>(raw)
        val result = payload.run.result
        assertNotNull(result)
        assertEquals("正在整理推荐列表…", result.streamAnswer)
        assertEquals("gpt-5.4", result.modelUsed)
        assertEquals(1, result.ui.size)
        assertEquals("render_ui", result.uiStream?.tool)
        assertEquals(1, result.stages.size)
        assertEquals("已核对 Bangumi 与本地片库", result.stages.first().text)
        assertEquals(1, result.jobs.size)
        assertEquals("j1", result.jobs.first().id)
    }

    @Test
    fun parsesThreadMessagesWithHiddenFollowupAndLatestRunBackwardCompatibly() {
        val raw = """
            {
              "ok": true,
              "messages": [
                {
                  "id": "m1",
                  "thread_id": "t1",
                  "role": "assistant",
                  "content": "内部续追",
                  "payload": { "followup": true, "hidden": true }
                },
                {
                  "id": "m2",
                  "thread_id": "t1",
                  "role": "assistant",
                  "content": "推荐如下",
                  "payload": {
                    "run_id": "run-2",
                    "model_used": "gemini-2.5-pro",
                    "model_mode": "native_tools",
                    "ui": [{ "version": 1, "title": "精选卡片", "root": { "type": "stack" } }],
                    "stages": [{ "round": 1, "text": "完成核验" }]
                  }
                },
                {
                  "id": "m3",
                  "thread_id": "t1",
                  "role": "assistant",
                  "content": "旧版服务端消息"
                }
              ],
              "latest_run": {
                "id": "run-active",
                "thread_id": "t1",
                "status": "composing",
                "query": "继续"
              }
            }
        """.trimIndent()

        val payload = json.decodeFromString<AgentMessagesPayload>(raw)
        assertEquals(3, payload.messages.size)
        assertTrue(payload.messages[0].payload?.followup == true)
        assertTrue(payload.messages[0].payload?.hidden == true)
        assertFalse(payload.messages[1].payload?.followup == true)
        assertEquals(1, payload.messages[1].payload?.ui?.size)
        assertEquals("gemini-2.5-pro", payload.messages[1].payload?.modelUsed)
        assertEquals("native_tools", payload.messages[1].payload?.modelMode)
        assertNull(payload.messages[2].payload)
        assertEquals("run-active", payload.latestRun?.id)
        assertEquals("composing", payload.latestRun?.status)
    }

    @Test
    fun parsesUserMemoryPayload() {
        val raw = """
            {
              "ok": true,
              "entries": [
                {
                  "id": "mem-1",
                  "category": "taste",
                  "content": "喜欢高口碑日常治愈番",
                  "pinned": true,
                  "created_at": 1700000100.0,
                  "updated_at": 1700000200.0
                }
              ],
              "limit": 40,
              "max_content_chars": 180,
              "categories": { "taste": "口味", "preference": "偏好" }
            }
        """.trimIndent()

        val payload = json.decodeFromString<AgentUserMemoryPayload>(raw)
        assertEquals(1, payload.entries.size)
        assertEquals("mem-1", payload.entries.first().id)
        assertEquals("taste", payload.entries.first().category)
        assertEquals(40, payload.limit)
        assertEquals("口味", payload.categories["taste"])
    }
}
