package app.aniplayer.shared.model

import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** 批次 A–F 新增能力的契约测试：锁定网页端实际返回的 payload 形状。 */
class ParityModelsParsingTest {
    private val json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        coerceInputValues = true
    }

    @Test
    fun qrTicketAndStatus() {
        val ticket = json.decodeFromString(QrLoginTicket.serializer(), """
            {"ok":true,"ticket":"t-1","secret":"s-1","device":"Android","expires_at":1893456000.0}
        """.trimIndent())
        assertEquals("t-1", ticket.ticket)
        assertEquals("s-1", ticket.secret)

        val approved = json.decodeFromString(QrLoginStatus.serializer(), """
            {"ok":true,"state":"approved","device":"Android","user":{"id":"u1","username":"owner","role":"admin","is_admin":true}}
        """.trimIndent())
        assertEquals("approved", approved.state)
        assertEquals("owner", approved.user?.username)
    }

    @Test
    fun agentSearchRunAndCandidates() {
        val payload = """
            {"ok":true,"thread_id":"th-1","run":{"id":"r1","thread_id":"th-1","job_id":"j1","status":"researching",
             "mode":"native_tools","query":"轻松恋爱喜剧",
             "result":{"answer":null,"awaiting_clarification":false,
               "steps":[{"id":"cloud","title":"云端检索","detail":"mikan","status":"completed"}],
               "log":[{"kind":"think","text":"理解需求"}],
               "items":[{"key":"k1","title":"星海灯火","confidence":0.9,"reason":"匹配",
                 "sources":["local"],"locally_available":true,"local_bangumi_id":101,
                 "action":{"id":"a1","type":"mikan_auto_subscribe","label":"加入订阅","source_label":"Mikan","state":"ready"}}]},
             "created_at":1893456000.0,"updated_at":1893456000.0}}
        """.trimIndent()
        val parsed = json.decodeFromString(AgentSearchResponse.serializer(), payload)
        assertEquals("th-1", parsed.threadId)
        assertEquals("researching", parsed.run.status)
        val candidate = parsed.run.result?.items?.single()
        assertEquals(101, candidate?.localBangumiId)
        assertEquals("mikan_auto_subscribe", candidate?.action?.type)
        assertEquals("理解需求", parsed.run.result?.log?.single()?.text)
    }

    @Test
    fun agentThreadMessages() {
        val payload = """
            {"ok":true,"thread":{"id":"th-1","title":"找番","state":"active","message_count":2},
             "messages":[{"id":"m1","thread_id":"th-1","role":"user","content":"想看轻松的",
                          "payload":{"kind":"conversation","run_id":"r1","items":[]}}]}
        """.trimIndent()
        val parsed = json.decodeFromString(AgentMessagesPayload.serializer(), payload)
        assertEquals(2, parsed.thread?.messageCount)
        assertEquals("conversation", parsed.messages.single().payload?.kind)
    }

    @Test
    fun usersWithQuotaAndPermissionCatalog() {
        val payload = """
            {"ok":true,"users":[{"id":"u1","username":"owner","role":"admin","enabled":true,"permissions":[]},
              {"id":"u2","username":"viewer","role":"user","enabled":true,
               "permissions":["monitor.view"],"daily_traffic_limit_gb":5,"daily_traffic_used_bytes":1073741824}],
             "permissions":[{"id":"library","label":"片库",
               "permissions":[{"id":"monitor.view","label":"查看监控","description":"浏览"}]}]}
        """.trimIndent()
        val parsed = json.decodeFromString(UsersPayload.serializer(), payload)
        val viewer = parsed.users[1]
        assertEquals(5.0, viewer.dailyTrafficLimitGb)
        assertEquals(1073741824L, viewer.dailyTrafficUsedBytes)
        assertEquals("monitor.view", parsed.permissions.single().permissions.single().id)
    }

    @Test
    fun mediaRootsAndStorageDirectories() {
        val roots = json.decodeFromString(MediaRootsPayload.serializer(), """
            {"ok":true,"items":[{"id":1,"name":"主库","host_path":"/media/anime","is_primary":true,
              "enabled":true,"status":"online","source_priority":["bangumi","tmdb"],
              "last_scan_at":1893456000.0,"ignore_patterns":[]}]}
        """.trimIndent())
        val root = roots.items.single()
        assertTrue(root.isPrimary)
        assertEquals("online", root.status)
        assertEquals("/media/anime", root.hostPath)

        val dirs = json.decodeFromString(StorageDirectoriesPayload.serializer(), """
            {"ok":true,"path":"/media","parent":"/","directories":[{"name":"anime","path":"/media/anime","filesystem":"ext4"}]}
        """.trimIndent())
        assertEquals("/media/anime", dirs.directories.single().path)
        assertEquals("/", dirs.parent)
    }

    @Test
    fun scrapeReviewsWithProviders() {
        val payload = """
            {"ok":true,"items":[{"item":{"id":9,"library_key":"media-9","folder_name":"Folder",
              "title":"番剧","year":2026,"season":1},
              "candidates":[{"id":55,"item_id":9,"provider":"bangumi","provider_id":"4242",
                "title":"番剧 Bangumi","year":2026,"score":7.8,"llm_explanation":"高置信"}],
              "display_title":"番剧 第1季","media_path":"/media/library/番剧/Season 1"},
             {"item":{"id":10,"library_key":"media-10","folder_name":"旧","title":"旧"}},
             {"item":{"id":11,"library_key":"media-11","folder_name":"新","title":"新"},
              "candidates":[]}],
             "providers":{"bangumi":{"enabled":true,"label":"Bangumi"},"tmdb":{"enabled":false,"label":"TMDB","reason":"未配置"}}}
        """.trimIndent()
        val parsed = json.decodeFromString(ScrapeReviewsPayload.serializer(), payload)
        val review = parsed.items.first()
        assertEquals("media-9", review.item.libraryKey)
        assertEquals(55L, review.candidates.single().id)
        assertEquals("番剧 第1季", review.displayTitle)
        assertEquals("/media/library/番剧/Season 1", review.mediaPath)
        // 旧载荷(无新字段)仍可解析: 默认 null, 面板回落 folder_name。
        assertEquals(null, parsed.items[1].displayTitle)
        assertEquals(null, parsed.items[1].mediaPath)
        assertTrue(parsed.items[2].candidates.isEmpty())
        assertFalse(parsed.providers["tmdb"]?.enabled ?: true)
    }

    @Test
    fun bulkUploadPlanEntries() {
        val payload = """
            {"ok":true,"entries":[{"file_index":0,"name":"[Sub] E05.mkv","size":734003200,
              "episode":5,"suggested_episode":5,"confidence":0.97,"needs_resolution":false,
              "size_mismatch":true,"has_existing":true,
              "target_options":[{"mode":"hash","target_key":"h1","hash":"abc","episode":5,"name":"现有任务"}],
              "default_target_key":"h1"}],"needs_resolution_count":0}
        """.trimIndent()
        val parsed = json.decodeFromString(BulkUploadPlan.serializer(), payload)
        val entry = parsed.entries.single()
        assertEquals(5.0, entry.episode)
        assertTrue(entry.sizeMismatch)
        assertEquals("hash", entry.targetOptions.single().mode)
        assertEquals("h1", entry.defaultTargetKey)
    }

    @Test
    fun replacementOptionsAndPreview() {
        val options = json.decodeFromString(ReplacementOptionsPayload.serializer(), """
            {"ok":true,"groups":[{"id":611,"name":"雪风字幕组","updated_text":"更新至8集","current":true},
              {"id":612,"name":"薄荷字幕组"}],"default_filters":["720p"]}
        """.trimIndent())
        assertTrue(options.groups[0].current)
        assertEquals("720p", options.defaultFilters.single())

        val preview = json.decodeFromString(ReplacementPreviewPayload.serializer(), """
            {"ok":true,"submitted":[{"episode":5,"group_name":"薄荷字幕组","title":"E05"}],"missing":[6]}
        """.trimIndent())
        assertEquals(5.0, preview.submitted.single().episode)
        assertEquals(6.0, preview.missing.single())
    }

    @Test
    fun uploadCreateAck() {
        val ack = json.decodeFromString(UploadCreateResponse.serializer(), """
            {"ok":true,"upload_id":"up-1","chunk_size":4194304,"received_chunks":[0,1]}
        """.trimIndent())
        assertEquals("up-1", ack.uploadId)
        assertEquals(listOf(0, 1), ack.receivedChunks)

        val conflict = json.decodeFromString(UploadCreateResponse.serializer(), """
            {"ok":false,"error":"大小差异较大","size_mismatch":true}
        """.trimIndent())
        assertTrue(conflict.sizeMismatch)
        assertNotNull(conflict.error)
        assertNull(conflict.uploadId.takeIf { it.isNotEmpty() })
    }

    @Test
    fun userQuotaFieldsOnAuthState() {
        val payload = """
            {"ok":true,"initialized":true,"authenticated":true,
             "user":{"id":"u2","username":"viewer","role":"user","enabled":true,"permissions":["monitor.view"],
              "is_admin":false,"daily_traffic_limit_gb":10,"daily_traffic_used_bytes":2147483648,"daily_traffic_date":"2026-09-05"}}
        """.trimIndent()
        val state = json.decodeFromString(AuthState.serializer(), payload)
        val user = state.user!!
        assertEquals(10.0, user.dailyTrafficLimitGb)
        assertEquals(2147483648L, user.dailyTrafficUsedBytes)
        assertEquals("2026-09-05", user.dailyTrafficDate)
    }
}
