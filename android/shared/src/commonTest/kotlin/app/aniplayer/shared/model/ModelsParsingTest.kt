package app.aniplayer.shared.model

import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ModelsParsingTest {
    private val json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        coerceInputValues = true
    }

    @Test
    fun seasonDisplayKeepsPlaybackAndProviderIdentity() {
        val row = json.decodeFromString<EpisodeMedia>("""{"episode":83,"display_episode":11,"official_episode":11}""")
        assertEquals(11.0, row.displayNumber)
        assertEquals(83.0, row.episode)
        assertEquals(11.0, row.officialEpisode)
        val old = json.decodeFromString<EpisodeMedia>("""{"episode":11.5}""")
        assertEquals(11.5, old.displayNumber)
        assertEquals(11.0, json.decodeFromString<EpisodeStatus>("""{"episode":83,"display_episode":11}""").displayNumber)
    }

    @Test
    fun autoNextFollowsSeasonOrderInsteadOfAbsoluteIds() {
        val catalog = EpisodeCatalog(items = listOf(
            EpisodeMedia(episode = 10.0, displayEpisode = 10.0, playable = true),
            EpisodeMedia(episode = 12.0, displayEpisode = 12.0, playable = true),
            EpisodeMedia(episode = 83.0, displayEpisode = 11.0, playable = true),
        ))
        assertEquals(83.0, catalog.nextPlayableEpisode(10.0)?.episode)
        assertEquals(12.0, catalog.nextPlayableEpisode(83.0)?.episode)
        assertNull(catalog.nextPlayableEpisode(12.0))
        assertNull(catalog.nextPlayableEpisode(99.0))
    }

    @Test
    fun catalogItemParsesFollowStateAndQbSummary() {
        val payload = """
            {"id":101,"title":"星海灯火","status":"ok","followed":true,"user_followed":false,
             "group_name":"雪风字幕组","raw_title":"[Sub] Show","library_key":"media-1","scrape_state":"matched",
             "qb":{"progress_ratio":0.5,"download_speed":1024,"active_count":1},
             "episode_statuses":[]}
        """.trimIndent()
        val item = json.decodeFromString<CatalogItem>(payload)
        assertTrue(item.followedByUser)
        assertEquals("雪风字幕组", item.groupName)
        assertEquals("media-1", item.libraryKey)
        assertEquals(1, item.qb?.activeCount)
    }

    @Test
    fun videoMetaParsesAlternateFileSources() {
        val payload = """
            {"ok":true,"title":"星海灯火","episode":5,"duration":1420,
             "file":{"index":0,"size":1,"compatibility_required":true,"quality_options":[{"height":1080,"label":"1080P"}]},
             "files":[
               {"index":0,"name":"1080p","size":7,"source_id":"local-0","source_label":"雪风字幕组",
                "media_info":{"height":1080,"codec_name":"hevc","audio_codec":"flac"}},
               {"index":1,"name":"720p","size":4,"source_id":"local-1","source_label":"薄荷字幕组",
                "media_info":{"height":720,"codec_name":"h264"}}
             ]}
        """.trimIndent()
        val meta = json.decodeFromString<VideoMeta>(payload)
        assertEquals(2, meta.files.size)
        assertEquals("雪风字幕组", meta.files[0].sourceLabel)
        assertEquals("hevc", meta.files[0].mediaInfo?.codecName)
        assertTrue(meta.file.compatibilityRequired)
    }

    @Test
    fun preferencesRoundTripAndPatchOmitDefaults() {
        val payload = """
            {"ok":true,"preferences":{"status_filter":"ongoing","danmaku_enabled":false,
             "danmaku_settings":{"opacity":0.5,"density":"more"},"player_volume":0.7,
             "series_installments":{"series:x":102}}}
        """.trimIndent()
        val parsed = json.decodeFromString<PreferencesPayload>(payload)
        assertEquals("ongoing", parsed.preferences.statusFilter)
        assertFalse(parsed.preferences.danmakuEnabled == true)
        assertEquals(0.5, parsed.preferences.danmakuSettings?.opacity)
        assertEquals("more", parsed.preferences.danmakuSettings?.density)
        assertEquals(102, parsed.preferences.seriesInstallments?.get("series:x"))

        val patch = PreferencesPatch(danmakuEnabled = true, playerMuted = false)
        val encoded = json.encodeToString(PreferencesPatch.serializer(), patch)
        // 未提供的字段不能出现在 PATCH 请求体里，否则会覆盖服务器端已有偏好。
        assertFalse(encoded.contains("status_filter"))
        assertFalse(encoded.contains("series_installments"))
        assertTrue(encoded.contains("danmaku_enabled"))
    }

    @Test
    fun danmakuPayloadParsesCandidatesAndComments() {
        val payload = """
            {"ok":true,"state":"needs_selection","comments":[],"count":0,
             "candidates":[{"episode_id":42,"anime_title":"星海灯火","episode_title":"第5集","shift":0}]}
        """.trimIndent()
        val parsed = json.decodeFromString<DanmakuPayload>(payload)
        assertEquals("needs_selection", parsed.state)
        assertEquals(42L, parsed.candidates.single().episodeId)
    }

    @Test
    fun mikanDetailParsesGroupsAndRatingAliases() {
        val payload = """
            {"ok":true,"item":{"id":7000,"title":"当季新番","cover":"/static/cover.webp",
             "bangumi":{"rating_score":7.8,"rating_total":1200},
             "groups":[{"id":611,"name":"雪风字幕组","update_text":"更新至第8集","subscribed":false},
                       {"id":612,"name":"薄荷字幕组","already_subscribed":true}]}}
        """.trimIndent()
        val parsed = json.decodeFromString<MikanDetailPayload>(payload)
        val detail = parsed.resolved!!
        assertEquals("当季新番", detail.title)
        assertEquals("/static/cover.webp", detail.bestImage)
        assertEquals(7.8, detail.bangumi?.bestScore)
        assertEquals(1200, detail.bangumi?.bestTotal)
        assertTrue(detail.groups[1].alreadySubscribed)
    }

    @Test
    fun jobsAndRoomsParse() {
        val jobs = json.decodeFromString<JobsPayload>(
            """{"ok":true,"jobs":[{"id":"j1","type":"subscription_download","status":"running",
                "percent":62,"title":"下载","cancelable":true}]}""",
        )
        assertEquals(62.0, jobs.jobs.single().percent)

        val rooms = json.decodeFromString<WatchRoomsPayload>(
            """{"ok":true,"rooms":[{"id":"room-1","name":"夜场","title":"第5集","host_username":"a",
                "bangumi_id":101,"episode":5,"file":0,"members":3,"host_connected":true}]}""",
        )
        assertEquals(101, rooms.rooms.single().bangumiId)
        assertEquals(5.0, rooms.rooms.single().episode)
    }

    @Test
    fun castStaffAndAuditParse() {
        val cast = json.decodeFromString<VoiceCastPayload>(
            """{"ok":true,"state":"ready","items":[{"id":1,"name":"花泽香菜",
                "roles":[{"id":2,"name":"星野灯","avatar":"/a.png"}]}]}""",
        )
        assertEquals("星野灯", cast.items.single().roles.single().name)

        val staff = json.decodeFromString<ProductionStaffPayload>(
            """{"ok":true,"items":[{"id":9,"name":"新房","credits":[{"relation":"导演"},{"relation":"分镜","episodes":"1,5"}]}]}""",
        )
        assertEquals("1,5", staff.items.single().credits[1].episodes)

        val audit = json.decodeFromString<AuditPayload>(
            """{"ok":true,"events":[{"id":1,"actor_id":"u1","action":"auth.login",
                "resource":"user:u1","created_at":"2026-09-05T00:00:00Z"}]}""",
        )
        assertEquals("auth.login", audit.events.single().action)
    }

    @Test
    fun subtitleListParsesRenderModes() {
        val payload = """
            {"ok":true,"subtitles":[
              {"id":"s1","name":"05.ass","language":"简体中文","source":"local","render_mode":"track","usable":true},
              {"id":"s2","name":"05.hi.ass","render_mode":"burn","high_fidelity":true,"embedded_font_count":3}]}
        """.trimIndent()
        val parsed = json.decodeFromString<SubtitlesPayload>(payload)
        assertEquals("track", parsed.subtitles[0].renderMode)
        assertEquals("burn", parsed.subtitles[1].renderMode)
        assertEquals(3, parsed.subtitles[1].embeddedFontCount)
    }
}
