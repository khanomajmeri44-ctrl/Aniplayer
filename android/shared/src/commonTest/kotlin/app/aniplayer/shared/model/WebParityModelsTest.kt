package app.aniplayer.shared.model

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertTrue

/** Web 端补齐功能的共享契约解析与序列化测试。 */
class WebParityModelsTest {
    private val json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        coerceInputValues = true
    }

    @Test
    fun audioTracksAndExplicitStreamMatchWireContract() {
        val meta = json.decodeFromString<VideoMeta>(
            """{"file":{"audio_tracks":[
                {"stream_index":1,"codec":"aac","language":"jpn","title":"","default":true},
                {"stream_index":4,"codec":"opus","language":"eng","title":"Dub","default":false}
            ]}}""",
        )
        assertEquals(listOf(1, 4), meta.file.audioTracks.map { it.streamIndex })
        assertTrue(meta.file.audioTracks.first().isDefault)
        assertEquals("Dub", meta.file.audioTracks.last().title)
        assertTrue(json.decodeFromString<VideoMeta>("{}").file.audioTracks.isEmpty())

        val legacy = TranscodeStart(bangumiId = 1, episode = 1.0, file = 0, startTime = 9.0, clientId = "native")
        assertFalse("audio_stream" in json.encodeToJsonElement(TranscodeStart.serializer(), legacy).jsonObject)
        val explicit = legacy.copy(audioStream = 4)
        assertEquals("4", json.encodeToJsonElement(TranscodeStart.serializer(), explicit).jsonObject["audio_stream"].toString())
        assertEquals(4, json.decodeFromString<TranscodeStatus>("""{"source":{"audio_stream":4}}""").source?.audioStream)
    }

    @Test
    fun guestStatusAndInvitesParsing() {
        val guest = json.decodeFromString(
            GuestStatusPayload.serializer(),
            """{"ok":true,"initialized":true,"enabled":true}""",
        )
        assertTrue(guest.enabled)

        val invites = json.decodeFromString(
            InvitesPayload.serializer(),
            """
            {"ok":true,"invites":[
              {"id":3,"code":"ANI-2026","name":"朋友邀请","created_by":"admin",
               "permissions":["library.view"],"daily_traffic_limit_gb":10.5,
               "max_uses":5,"used_count":2,"expired":false,"disabled":false,"created_at":1700000000.0}
            ]}
            """.trimIndent(),
        )
        assertEquals(1, invites.invites.size)
        val rec = invites.invites.single()
        assertEquals("ANI-2026", rec.code)
        assertEquals(5, rec.maxUses)
        assertEquals(2, rec.usedCount)
        assertFalse(rec.expired)
    }

    @Test
    fun manualRssPreviewAndListParsing() {
        val result = json.decodeFromString(
            ManualRssResult.serializer(),
            """
            {"ok":true,"dry_run":true,"subscribed":false,"already_subscribed":false,
             "title":"葬送的芙莉莲","group_name":"LoliHouse","season":1,"item_count":12,
             "samples":["[LoliHouse] Frieren - 01 [1080p].mkv"],
             "analysis":{"confidence":0.92,"warnings":["含合集种子"],"dpi":"1080p","subtitle":"CHS"},
             "initial_download_plan":[{"episode":1.0,"name":"第 1 集"}],
             "message":"识别成功"}
            """.trimIndent(),
        )
        assertTrue(result.dryRun)
        assertEquals("葬送的芙莉莲", result.title)
        assertEquals("LoliHouse", result.groupName)
        assertEquals(0.92, result.analysis.confidence)
        assertEquals(1, result.initialDownloadPlan.size)

        val list = json.decodeFromString(
            ManualRssListResult.serializer(),
            """
            {"ok":true,"count":1,"items":[
              {"rss_id":7,"bangumi_id":42,"title":"芙莉莲","group_name":"LoliHouse",
               "season":1,"filters":["720p"],"source_host":"mikanani.me"}
            ]}
            """.trimIndent(),
        )
        assertEquals(1, list.count)
        assertEquals(7, list.items.single().rssId)
        assertEquals("mikanani.me", list.items.single().sourceHost)
    }

    @Test
    fun aiSubsAndHardsubStatusParsing() {
        val ai = json.decodeFromString(
            AiSubsStatus.serializer(),
            """
            {"ok":true,"enabled":true,"configured":true,"duration":1440.0,
             "tracks":[{"index":0,"codec":"aac","language":"jpn","default":true,"label":"日语 AAC"}],
             "default_track_index":0,"ambiguous_track":false,
             "active_job":{"id":"job-ai-1","status":"running","percent":45.5,"message":"正在翻译",
               "aisubs":{"stage":{"key":"translate","label":"双语翻译","status":"running"}}},
             "existing":[{"id":"ai-sub-1","name":"AI 中日双语.ass"}],
             "estimate":{"min_seconds":90.0,"max_seconds":180.0,"note":"基于 24 分钟视频估算"}}
            """.trimIndent(),
        )
        assertTrue(ai.enabled && ai.configured)
        assertEquals(1, ai.tracks.size)
        assertEquals("双语翻译", ai.activeJob?.aisubs?.stage?.label)
        assertEquals("ai-sub-1", ai.existing.single().id)

        val hardsub = json.decodeFromString(
            HardsubStatus.serializer(),
            """
            {"ok":true,"enabled":true,"engine_available":true,"existing_output":true,
             "active_job":{"id":"job-hs-1","status":"running","percent":62.0,"message":"OCR 扫描中",
               "hardsub":{"stage":{"key":"ocr","label":"文字识别"},"eta":"1分20秒"}}}
            """.trimIndent(),
        )
        assertTrue(hardsub.engineAvailable)
        assertTrue(hardsub.existingOutput)
        assertEquals("1分20秒", hardsub.activeJob?.hardsub?.eta)
    }

    @Test
    fun activeDownloadsVisionAndAgentTraceParsing() {
        val downloads = json.decodeFromString(
            DownloadsOverview.serializer(),
            """
            {"ok":true,"updated_at":"2026-11-23T12:00:00Z","items":[
              {"bangumi_id":10,"title":"测试番剧","episode":3.0,"display_episode":3.0,"waiting":false,
               "progress":{"percent":78.5,"ratio":0.785,"download_speed":4194304.0,"eta_seconds":42.0}}
            ]}
            """.trimIndent(),
        )
        assertEquals(1, downloads.items.size)
        assertEquals(78.5, downloads.items.single().progress.percent)

        val vision = json.decodeFromString(
            AgentVisionCapability.serializer(),
            """{"capable":true,"configured":true,"model":"gpt-4o"}""",
        )
        assertEquals(true, vision.capable)

        val trace = json.decodeFromString(
            AgentJobTracePayload.serializer(),
            """
            {"ok":true,
             "job":{"id":"j-9","type":"agent_search","status":"succeeded","title":"找番","percent":100.0},
             "run":{"run_id":"r-9","thread_id":"t-9","status":"succeeded","query":"帮我找番",
               "answer":"推荐《芙莉莲》",
               "retrieval_stats":{"tool_calls":{"mikan_search":2,"local_lookup":1}},
               "steps":[{"id":"s1","title":"检索","detail":"完成","status":"done"}],
               "log":[{"kind":"think","text":"分析意图"}]},
             "proposal":{"title":"葬送的芙莉莲","state":"ready",
               "source_audit":[{"source":"Mikan","status":"ok","candidates":4,"detail":"找到 4 个字幕组"}]}}
            """.trimIndent(),
        )
        assertNotNull(trace.run)
        assertEquals(2, trace.run?.retrievalStats?.toolCalls?.get("mikan_search"))
        assertEquals(4, trace.proposal?.sourceAudit?.single()?.candidates)
    }

    @Test
    fun requestSerializationMatchesContract() {
        val searchReq = json.encodeToString(
            AgentSearchRequest.serializer(),
            AgentSearchRequest(
                content = "识图",
                threadId = "th-1",
                clientActionKey = "k-1",
                localSearch = true,
                images = listOf("data:image/jpeg;base64,AAAA"),
            ),
        )
        assertTrue(searchReq.contains("\"images\":[\"data:image/jpeg;base64,AAAA\"]"))

        val patchJson = json.encodeToString(
            LibraryMetadataPatch.serializer(),
            LibraryMetadataPatch(title = "新标题", bangumiSubjectId = 12345, year = 2025),
        )
        assertTrue(patchJson.contains("\"bangumi_subject_id\":12345"))
        assertTrue(patchJson.contains("\"year\":2025"))
    }
}
