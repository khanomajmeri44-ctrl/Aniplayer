package app.aniplayer.shared.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

@Serializable
data class User(
    val id: String = "",
    val username: String = "",
    val role: String = "user",
    val enabled: Boolean = true,
    val permissions: List<String> = emptyList(),
    @SerialName("is_admin") val isAdmin: Boolean = false,
    @SerialName("daily_traffic_limit_gb") val dailyTrafficLimitGb: Double? = null,
    @SerialName("daily_traffic_used_bytes") val dailyTrafficUsedBytes: Long? = null,
    @SerialName("daily_traffic_date") val dailyTrafficDate: String? = null,
    /** 管理列表里的掩码邮箱(本人完整邮箱走 AuthState.email)。 */
    val email: String? = null,
)

@Serializable
data class AuthState(
    val ok: Boolean = true,
    val initialized: Boolean = true,
    val authenticated: Boolean = false,
    val user: User? = null,
    /** 当前登录账户绑定的邮箱(全量, 仅本人可见)。 */
    val email: String? = null,
)

@Serializable
data class AuthCredentials(val username: String, val password: String)

@Serializable
data class EpisodeStatus(
    val episode: Double = 0.0,
    @SerialName("episode_kind") val episodeKind: String = "tv",
    val status: String = "unknown",
    @SerialName("official_airdate") val officialAirdate: String? = null,
    val tooltip: String? = null,
    @SerialName("display_episode") val displayEpisode: Double? = null,
) {
    val displayNumber: Double get() = displayEpisode?.takeIf { it.isFinite() && it > 0 } ?: episode
}

@Serializable
data class SeriesEntry(
    val id: Int = 0,
    val title: String = "",
    val season: Int = 1,
    val kind: String = "tv",
    val label: String = "正片",
    @SerialName("landed_count") val landedCount: Int = 0,
    @SerialName("expected_count") val expectedCount: Int = 0,
)

@Serializable
data class CatalogSubjectImages(
    val large: String? = null,
    val common: String? = null,
    val medium: String? = null,
)

@Serializable
data class CatalogRating(val score: Double? = null, val total: Int? = null)

@Serializable
data class CatalogSubject(
    val id: Int? = null,
    val name: String? = null,
    @SerialName("name_cn") val nameCn: String? = null,
    val summary: String? = null,
    val image: String? = null,
    val images: CatalogSubjectImages? = null,
    val rating: CatalogRating? = null,
    @SerialName("air_date") val airDate: String? = null,
)

@Serializable
data class CatalogBangumiTv(val subject: CatalogSubject? = null)

@Serializable
data class CatalogSummary(
    @SerialName("expected_count") val expectedCount: Int = 0,
    @SerialName("landed_count") val landedCount: Int = 0,
    @SerialName("missing_count_estimate") val missingCount: Int = 0,
)

@Serializable
data class CatalogQbSummary(
    @SerialName("progress_ratio") val progressRatio: Double? = null,
    @SerialName("download_speed") val downloadSpeed: Double? = null,
    @SerialName("active_count") val activeCount: Int? = null,
)

@Serializable
data class CatalogItem(
    val id: Int = 0,
    val title: String = "",
    val status: String = "unknown",
    val cover: String? = null,
    /** 远程原图地址（服务端本地缓存未命中时 cover 与此相同；用作客户端加载失败回退）。 */
    @SerialName("cover_remote") val coverRemote: String? = null,
    val season: Int = 1,
    @SerialName("series_key") val seriesKey: String? = null,
    @SerialName("series_title") val seriesTitle: String? = null,
    @SerialName("installment_kind") val installmentKind: String = "tv",
    @SerialName("installment_label") val installmentLabel: String = "正片",
    @SerialName("series_entries") val seriesEntries: List<SeriesEntry> = emptyList(),
    @SerialName("official_completed") val officialCompleted: Boolean = false,
    @SerialName("episode_statuses") val episodeStatuses: List<EpisodeStatus> = emptyList(),
    @SerialName("special_episode_statuses") val specialEpisodeStatuses: List<EpisodeStatus> = emptyList(),
    val summary: CatalogSummary? = null,
    @SerialName("bangumi_tv") val bangumiTv: CatalogBangumiTv? = null,
    val followed: Boolean = false,
    @SerialName("user_followed") val userFollowed: Boolean = false,
    @SerialName("group_name") val groupName: String? = null,
    @SerialName("raw_title") val rawTitle: String? = null,
    @SerialName("library_key") val libraryKey: String? = null,
    @SerialName("latest_episode_at") val latestEpisodeAt: Double = 0.0,
    @SerialName("scrape_state") val scrapeState: String? = null,
    val qb: CatalogQbSummary? = null,
) {
    val displayTitle: String get() = seriesTitle?.takeIf(String::isNotBlank) ?: title
    val coverUrl: String?
        get() = cover
            ?: bangumiTv?.subject?.image
            ?: bangumiTv?.subject?.images?.large
            ?: bangumiTv?.subject?.images?.common
            ?: bangumiTv?.subject?.images?.medium
    /** 主地址加载失败时的回退地址（与主地址不同才返回）。 */
    val coverFallbackUrl: String?
        get() = coverRemote?.takeIf { it.isNotBlank() && it != coverUrl }
    /** 追番状态：user_followed 是当前账户的标记，followed 是聚合后的任一标记。 */
    val followedByUser: Boolean get() = userFollowed || followed
}

@Serializable
data class CatalogPayload(
    val ok: Boolean = true,
    val refreshing: Boolean = false,
    @SerialName("generated_at") val generatedAt: String? = null,
    val items: List<CatalogItem> = emptyList(),
    val error: String? = null,
)

@Serializable
data class EpisodeMedia(
    val episode: Double = 0.0,
    val status: String = "unknown",
    val name: String = "",
    @SerialName("name_original") val originalName: String? = null,
    val airdate: String? = null,
    val description: String? = null,
    val playable: Boolean = false,
    val file: Int = 0,
    val thumbnail: String? = null,
    val kind: String = "tv",
    @SerialName("display_episode") val displayEpisode: Double? = null,
    @SerialName("official_episode") val officialEpisode: Double? = null,
) {
    val displayNumber: Double get() = displayEpisode?.takeIf { it.isFinite() && it > 0 } ?: episode
    val downloadKind: String get() = if (kind == "tv") "tv" else "sp"
    val downloadStatusKey: String get() = "$downloadKind:${episode.toString().removeSuffix(".0")}"
    val waitsForDownload: Boolean get() = !playable && status in activeDownloadStatuses
}

@Serializable
data class EpisodeCatalog(
    val ok: Boolean = true,
    val cover: String? = null,
    @SerialName("series_key") val seriesKey: String? = null,
    @SerialName("series_title") val seriesTitle: String? = null,
    @SerialName("installment_kind") val installmentKind: String = "tv",
    @SerialName("installment_label") val installmentLabel: String = "正片",
    @SerialName("series_entries") val seriesEntries: List<SeriesEntry> = emptyList(),
    val items: List<EpisodeMedia> = emptyList(),
) {
    fun nextPlayableEpisode(currentEpisode: Double, episodeKind: String = "tv"): EpisodeMedia? {
        val ordered = items.filter { it.kind == episodeKind }.sortedBy { it.displayNumber }
        val index = ordered.indexOfFirst { it.episode == currentEpisode }
        if (index < 0) return null
        return ordered.getOrNull(index + 1)?.takeIf { it.playable }
    }
}

@Serializable
data class VideoQuality(
    val height: Int = 0,
    val label: String = "",
    val original: Boolean = false,
)

@Serializable
data class VideoFileMediaInfo(
    val height: Int? = null,
    val width: Int? = null,
    @SerialName("codec_name") val codecName: String? = null,
    @SerialName("pix_fmt") val pixelFormat: String? = null,
    @SerialName("audio_codec") val audioCodec: String? = null,
)

@Serializable
data class VideoMeta(
    val ok: Boolean = true,
    @SerialName("bangumi_id") val bangumiId: Int = 0,
    val title: String = "",
    @SerialName("raw_title") val rawTitle: String? = null,
    @SerialName("group_name") val groupName: String? = null,
    val cover: String? = null,
    val episode: Double = 0.0,
    val file: VideoFile = VideoFile(),
    val duration: Double = 0.0,
    val width: Int? = null,
    val height: Int? = null,
    @SerialName("quality_options") val qualityOptions: List<VideoQuality> = emptyList(),
    val files: List<VideoFileSummary> = emptyList(),
)

@Serializable
data class TranscodeControl(val key: String, @SerialName("client_id") val clientId: String)

@Serializable
data class TranscodeSource(
    val duration: Double? = null,
    @SerialName("start_time") val startTime: Double? = null,
    @SerialName("audio_stream") val audioStream: Int? = null,
)

@Serializable
data class TranscodeStatus(
    val ok: Boolean = true,
    val key: String = "",
    val status: String = "unknown",
    val ready: Boolean = false,
    @SerialName("playlist_url") val playlistUrl: String? = null,
    val error: String? = null,
    val source: TranscodeSource? = null,
    val duration: Double? = null,
    /** 服务端已编码到的媒体秒数（绝对时间），seek 是否需要重启转码的判据。 */
    @SerialName("transcoded_until") val transcodedUntil: Double = 0.0,
)

@Serializable
data class OkResponse(val ok: Boolean = true)

/** 当前账号绑定的邮箱。 */
@Serializable
data class AccountEmail(
    val ok: Boolean = true,
    val email: String = "",
    @SerialName("push_enabled") val pushEnabled: Boolean = false,
)

/** 绑定验证码发送回执(cooldown 为重发冷却秒数)。 */
@Serializable
data class EmailCodeResponse(val ok: Boolean = true, val cooldown: Int = 60)

data class PlaybackSource(
    val url: String,
    val sourceStartSeconds: Double,
    val durationSeconds: Double,
    val isHls: Boolean,
    //// 外挂 VTT 字幕（绝对地址）；ExoPlayer 以旁挂文本轨渲染。
    val subtitleUrl: String? = null,
)

// ---- 偏好设置（/api/v1/preferences） ----

@Serializable
data class DanmakuSettings(
    @SerialName("show_scrolling") val showScrolling: Boolean = true,
    @SerialName("show_fixed") val showFixed: Boolean = true,
    @SerialName("show_colored") val showColored: Boolean = true,
    @SerialName("scale_with_screen") val scaleWithScreen: Boolean = true,
    @SerialName("display_area") val displayArea: Double = 0.8,
    val density: String = "normal",
    val opacity: Double = 0.8,
    @SerialName("font_scale") val fontScale: Double = 1.0,
    val speed: Double = 1.0,
    @SerialName("font_id") val fontId: String = "",
)

@Serializable
data class SongSubtitleStyleSettings(
    val position: String = "top",
    @SerialName("offset_x") val offsetX: Double = 0.0,
    @SerialName("line_spacing") val lineSpacing: Double = 1.32,
    @SerialName("text_color") val textColor: String = "#FFF6EB",
    @SerialName("edge_color") val edgeColor: String = "#1E528A",
    @SerialName("edge_width") val edgeWidth: Double = 2.5,
    @SerialName("size_scale") val sizeScale: Double = 1.0,
    val italic: Boolean = true,
    @SerialName("italic_translation") val italicTranslation: Boolean = false,
    val fade: Boolean = true,
    @SerialName("bg_color") val bgColor: String = "#141824",
    @SerialName("bg_opacity") val bgOpacity: Double = 0.0,
)

@Serializable
data class SubtitleStyleSettings(
    val preset: String = "classic",
    @SerialName("font_preset") val fontPreset: String = "default",
    @SerialName("font_id") val fontId: String = "",
    @SerialName("size_percent") val sizePercent: Double = 100.0,
    @SerialName("line_percent") val linePercent: Double = 90.0,
    @SerialName("offset_x") val offsetX: Double = 0.0,
    @SerialName("font_weight") val fontWeight: String = "medium",
    val italic: Boolean = false,
    @SerialName("text_color") val textColor: String = "#FFFFFF",
    @SerialName("text_opacity") val textOpacity: Double = 1.0,
    @SerialName("edge_style") val edgeStyle: String = "outline",
    @SerialName("edge_color") val edgeColor: String = "#0A0C10",
    @SerialName("edge_opacity") val edgeOpacity: Double = 0.92,
    @SerialName("edge_width") val edgeWidth: Double = 2.0,
    @SerialName("bg_color") val bgColor: String = "#0E1218",
    @SerialName("bg_opacity") val bgOpacity: Double = 0.0,
    @SerialName("letter_spacing") val letterSpacing: Double = 0.02,
    @SerialName("line_height") val lineHeight: Double = 1.35,
    @SerialName("op_style") val opStyle: SongSubtitleStyleSettings? = null,
    @SerialName("ed_style") val edStyle: SongSubtitleStyleSettings? = null,
    @SerialName("lyric_style") val lyricStyle: SongSubtitleStyleSettings? = null,
)

@Serializable
data class Preferences(
    @SerialName("status_filter") val statusFilter: String? = null,
    @SerialName("ui_font") val uiFont: String? = null,
    @SerialName("ui_font_scale") val uiFontScale: Double? = null,
    @SerialName("mine_only") val mineOnly: Boolean? = null,
    @SerialName("follow_quick_auto") val followQuickAuto: Boolean? = null,
    @SerialName("last_discover_day") val lastDiscoverDay: String? = null,
    @SerialName("danmaku_enabled") val danmakuEnabled: Boolean? = null,
    @SerialName("danmaku_settings") val danmakuSettings: DanmakuSettings? = null,
    @SerialName("subtitle_style") val subtitleStyle: SubtitleStyleSettings? = null,
    @SerialName("song_badge_enabled") val songBadgeEnabled: Boolean? = null,
    @SerialName("player_volume") val playerVolume: Double? = null,
    @SerialName("player_muted") val playerMuted: Boolean? = null,
    @SerialName("player_client_transcode") val playerClientTranscode: Boolean? = null,
    @SerialName("series_installments") val seriesInstallments: Map<String, Int>? = null,
    @SerialName("episode_sources") val episodeSources: Map<String, String>? = null,
)

@Serializable
data class PreferencesPayload(val ok: Boolean = true, val preferences: Preferences = Preferences())

/** PATCH /api/v1/preferences 只提交出现的字段（explicitNulls=false + 默认值忽略）。 */
@Serializable
data class PreferencesPatch(
    @SerialName("status_filter") val statusFilter: String? = null,
    @SerialName("ui_font") val uiFont: String? = null,
    @SerialName("ui_font_scale") val uiFontScale: Double? = null,
    @SerialName("mine_only") val mineOnly: Boolean? = null,
    @SerialName("follow_quick_auto") val followQuickAuto: Boolean? = null,
    @SerialName("last_discover_day") val lastDiscoverDay: String? = null,
    @SerialName("danmaku_enabled") val danmakuEnabled: Boolean? = null,
    @SerialName("danmaku_settings") val danmakuSettings: DanmakuSettings? = null,
    @SerialName("subtitle_style") val subtitleStyle: SubtitleStyleSettings? = null,
    @SerialName("song_badge_enabled") val songBadgeEnabled: Boolean? = null,
    @SerialName("player_volume") val playerVolume: Double? = null,
    @SerialName("player_muted") val playerMuted: Boolean? = null,
    @SerialName("player_client_transcode") val playerClientTranscode: Boolean? = null,
    @SerialName("expected_user_id") val expectedUserId: String? = null,
    @SerialName("series_installments") val seriesInstallments: Map<String, Int>? = null,
    @SerialName("episode_sources") val episodeSources: Map<String, String>? = null,
)

@Serializable
data class FollowRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    val follow: Boolean,
)

@Serializable
data class FollowResponse(val ok: Boolean = true, val followed: Boolean = false)

// ---- 弹幕（/api/v1/danmaku*） ----

@Serializable
data class DanmakuComment(
    val cid: Long = 0,
    val time: Double = 0.0,
    val mode: String = "rtl",
    val color: String = "#FFFFFF",
    val text: String = "",
)

@Serializable
data class DanmakuCandidate(
    @SerialName("episode_id") val episodeId: Long = 0,
    @SerialName("anime_title") val animeTitle: String = "",
    @SerialName("episode_title") val episodeTitle: String = "",
    val shift: Double = 0.0,
)

@Serializable
data class DanmakuPayload(
    val ok: Boolean = true,
    val state: String = "ready",
    @SerialName("episode_id") val episodeId: Long? = null,
    val comments: List<DanmakuComment> = emptyList(),
    val count: Int = 0,
    val candidates: List<DanmakuCandidate> = emptyList(),
    val message: String? = null,
)

@Serializable
data class DanmakuFontEntry(
    val id: String = "",
    val family: String = "",
    val name: String = "",
    val format: String = "",
    val source: String = "system",
    val url: String = "",
)

@Serializable
data class DanmakuFontsPayload(val ok: Boolean = true, val fonts: List<DanmakuFontEntry> = emptyList())

// ---- 声学识别与自动识曲（/api/v1/acoustic*） ----

@Serializable
data class AcousticSongInfo(
    @SerialName("song_id") val songId: Long = 0L,
    val title: String = "",
    val artists: String = "",
    val album: String = "",
    @SerialName("cover_url") val coverUrl: String = "",
    @SerialName("netease_url") val neteaseUrl: String = "",
)

@Serializable
data class AcousticSegment(
    val kind: String = "lyric",
    val start: Double = 0.0,
    val end: Double = 0.0,
    val confidence: Double = 0.0,
    val source: String = "",
    val song: AcousticSongInfo = AcousticSongInfo(),
)

@Serializable
data class AcousticEpisodePayload(
    val ok: Boolean = true,
    val enabled: Boolean = false,
    @SerialName("song_recognize_enabled") val songRecognizeEnabled: Boolean = false,
    val state: String = "disabled",
    val segments: List<AcousticSegment> = emptyList(),
)

@Serializable
data class AcousticRecognizeRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int = 0,
    @SerialName("episode_kind") val episodeKind: String = "tv",
)

@Serializable
data class DanmakuMatchRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int,
    @SerialName("episode_id") val episodeId: Long,
    @SerialName("episode_kind") val episodeKind: String = "tv",
)

@Serializable
data class DanmakuRefreshRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int,
    @SerialName("episode_kind") val episodeKind: String = "tv",
)

// ---- 弹弹play 个人账号发送弹幕（/api/v1/danmaku/danmu/*，与 web 端同源） ----

@Serializable
data class DanmuPlayStatus(val ok: Boolean = true, @SerialName("logged_in") val loggedIn: Boolean = false)

@Serializable
data class DanmuAccountRequest(val token: String)

@Serializable
data class DanmuAccountResult(val ok: Boolean = true, @SerialName("logged_in") val loggedIn: Boolean = false)

@Serializable
data class DanmuPlayMatchRequest(val title: String, val episode: Int)

/** POST /api/v1/danmaku/danmu/match → {ok, episodeId, cached}（episodeId 为驼峰）。 */
@Serializable
data class DanmuPlayMatchResult(
    val ok: Boolean = true,
    @SerialName("episodeId") val episodeId: Long = 0,
    val cached: Boolean = false,
)

@Serializable
data class DanmuPlaySendRequest(
    @SerialName("episode_id") val episodeId: Long,
    val text: String,
    val mode: Int = 0,
    val color: Int = 0xFFFFFF,
    val position: Double = 0.0,
)

@Serializable
data class DanmuPlaySendResult(val ok: Boolean = true, val sent: Boolean = false)

// ---- 字幕（/api/subtitles*） ----

@Serializable
data class SubtitleItem(
    val id: String = "",
    val name: String? = null,
    val language: String? = null,
    @SerialName("language_code") val languageCode: String? = null,
    val format: String? = null,
    val source: String? = null,
    @SerialName("ai_generated") val aiGenerated: Boolean = false,
    @SerialName("render_mode") val renderMode: String? = null,
    @SerialName("high_fidelity") val highFidelity: Boolean = false,
    @SerialName("embedded_font_count") val embeddedFontCount: Int = 0,
    val usable: Boolean = true,
) {
    val isAniPlayerAiSubtitle: Boolean
        get() = aiGenerated || name.orEmpty().startsWith("[aniplayer生成]")
}

@Serializable
data class SubtitlesPayload(val ok: Boolean = true, val subtitles: List<SubtitleItem> = emptyList())

@Serializable
data class OpenSubtitlesRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int,
    @SerialName("episode_kind") val episodeKind: String = "tv",
)

// ---- 后台任务（/api/v1/jobs） ----

@Serializable
data class Job(
    val id: String = "",
    val type: String = "",
    val status: String = "queued",
    val percent: Double = 0.0,
    val title: String = "",
    val message: String? = null,
    val error: String? = null,
    val cancelable: Boolean = true,
    @SerialName("media_item_id") val mediaItemId: Long? = null,
    @SerialName("series_pair") val seriesPair: JobSeriesPair? = null,
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
)

/** 系列归并确认任务的待确认对（key 供 resolve 端点）。 */
@Serializable
data class JobSeriesPair(val key: String = "", val left: String = "", val right: String = "")

@Serializable
data class JobsPayload(val ok: Boolean = true, val jobs: List<Job> = emptyList())

@Serializable
data class JobActionRequest(val job_id: String, val action: String)

// ---- 追番新集提醒（/api/v1/notifications） ----

@Serializable
data class EpisodeReleaseNotification(
    val id: String = "",
    @SerialName("bangumi_id") val bangumiId: Int? = null,
    val title: String = "",
    val episodes: List<Double> = emptyList(),
    val cover: String = "",
    @SerialName("created_at") val createdAt: String = "",
    val read: Boolean = false,
)

@Serializable
data class NotificationsPayload(
    val ok: Boolean = true,
    val items: List<EpisodeReleaseNotification> = emptyList(),
    @SerialName("unread_count") val unreadCount: Int = 0,
)

@Serializable
data class NotificationsReadRequest(val ids: List<String> = emptyList(), @SerialName("mark_all") val markAll: Boolean = false)

// ---- 界面字体（/api/v1/ui/fonts） ----

@Serializable
data class UiFontEntry(
    val id: String = "",
    val name: String = "",
    val format: String = "truetype",
    /** 相对地址（/static/fonts/ui/…），由客户端拼服务端基址下载。 */
    val url: String = "",
    val size: Long = 0,
)

@Serializable
data class UiFontsPayload(val ok: Boolean = true, val fonts: List<UiFontEntry> = emptyList())

@Serializable
data class PushRegistration(
    val provider: String = "",
    @SerialName("reg_id") val regId: String = "",
    @SerialName("updated_at") val updatedAt: Double = 0.0,
)

@Serializable
data class PushStatusPayload(
    val ok: Boolean = true,
    val registration: PushRegistration? = null,
    /** 服务端厂商推送通道已配置(任一家密钥就绪), 客户端据此呈现"厂商推送可用"。 */
    @SerialName("server_ready") val serverReady: Boolean = false,
)

// ---- Mikan 发现与订阅 ----

@Serializable
data class MikanBangumiInfo(
    val id: Int? = null,
    val score: Double? = null,
    val total: Int? = null,
    @SerialName("rating_score") val ratingScore: Double? = null,
    @SerialName("rating_total") val ratingTotal: Int? = null,
    val url: String? = null,
) {
    val bestScore: Double? get() = score ?: ratingScore
    val bestTotal: Int? get() = total ?: ratingTotal
}

@Serializable
data class MikanCard(
    val id: Int = 0,
    val title: String = "",
    val cover: String? = null,
    val image: String? = null,
    @SerialName("image_local") val imageLocal: String? = null,
    @SerialName("cover_remote") val coverRemote: String? = null,
    @SerialName("update_text") val updateText: String? = null,
    @SerialName("rating_state") val ratingState: String? = null,
    val bangumi: MikanBangumiInfo? = null,
) {
    val bestImage: String? get() = cover ?: imageLocal ?: image ?: coverRemote
}

@Serializable
data class MikanGroup(
    val id: Int = 0,
    val name: String = "",
    val rss: String? = null,
    val latest: String? = null,
    @SerialName("update_text") val updateText: String? = null,
    val subscribed: Boolean = false,
    @SerialName("already_subscribed") val alreadySubscribed: Boolean = false,
)

/** 字幕组 RSS 预览条目（服务端 feed_items 规范化后字段的子集）。 */
@Serializable
data class MikanRssPreviewItem(
    val name: String = "",
    val pubdate: String? = null,
    val episode: Double? = null,
)

@Serializable
data class MikanDetail(
    val id: Int = 0,
    val title: String = "",
    val cover: String? = null,
    val image: String? = null,
    val summary: String? = null,
    val bangumi: MikanBangumiInfo? = null,
    val groups: List<MikanGroup> = emptyList(),
    @SerialName("already_subscribed") val alreadySubscribed: Boolean = false,
    /** 带 subgroup_id 查询时返回：该字幕组 RSS 最近条目（预览），失败时为空并填充 rssPreviewError。 */
    @SerialName("rss_preview") val rssPreview: List<MikanRssPreviewItem> = emptyList(),
    @SerialName("rss_preview_error") val rssPreviewError: String? = null,
) {
    val bestImage: String? get() = cover ?: image
}

@Serializable
data class MikanListPayload(val ok: Boolean = true, val items: List<MikanCard> = emptyList())

@Serializable
data class MikanDetailPayload(
    val ok: Boolean = true,
    val item: MikanDetail? = null,
    val detail: MikanDetail? = null,
) {
    val resolved: MikanDetail? get() = item ?: detail
}

@Serializable
data class SubscribeRequest(
    @SerialName("mikan_bangumi_id") val mikanBangumiId: Int? = null,
    @SerialName("subgroup_id") val subgroupId: Int? = null,
    val filters: List<String> = emptyList(),
    @SerialName("quick_auto") val quickAuto: Boolean = false,
    val requirements: String? = null,
    @SerialName("dry_run") val dryRun: Boolean = false,
    @SerialName("display_title") val displayTitle: String = "",
    @SerialName("client_action_key") val clientActionKey: String = "",
)

// ---- 声优 / 制作人员 / 人物相关作品 ----

@Serializable
data class VoiceRole(val id: Int = 0, val name: String = "", val avatar: String? = null)

@Serializable
data class VoiceActor(
    val id: Int = 0,
    val name: String = "",
    val avatar: String? = null,
    val roles: List<VoiceRole> = emptyList(),
)

@Serializable
data class VoiceCastPayload(
    val ok: Boolean = true,
    val state: String = "ready",
    val items: List<VoiceActor> = emptyList(),
)

@Serializable
data class ProductionCredit(val relation: String = "", val episodes: String? = null)

@Serializable
data class ProductionStaff(
    val id: Int = 0,
    val name: String = "",
    val avatar: String? = null,
    val credits: List<ProductionCredit> = emptyList(),
)

@Serializable
data class ProductionStaffPayload(
    val ok: Boolean = true,
    val state: String = "ready",
    val items: List<ProductionStaff> = emptyList(),
)

@Serializable
data class PersonWorkRole(val id: Int = 0, val name: String = "")

@Serializable
data class PersonWork(
    @SerialName("subject_id") val subjectId: Int = 0,
    val title: String = "",
    val cover: String? = null,
    val rating: Double? = null,
    @SerialName("local_bangumi_id") val localBangumiId: Int? = null,
    val roles: List<PersonWorkRole> = emptyList(),
)

@Serializable
data class PersonInfo(
    val id: Int = 0,
    val name: String = "",
    @SerialName("name_cn") val nameCn: String? = null,
    val summary: String? = null,
    val avatar: String? = null,
    @SerialName("bangumi_url") val bangumiUrl: String? = null,
)

@Serializable
data class PersonWorksPayload(
    val ok: Boolean = true,
    val state: String = "ready",
    val person: PersonInfo = PersonInfo(),
    val items: List<PersonWork> = emptyList(),
)

// 一起看房间模型已迁至同包 WatchRoomModels.kt。

// ---- 客户端自动更新 ----

@Serializable
data class AppRelease(
    val file: String = "",
    val version: String = "",
    val variant: String = "release",
    val size: Long = 0,
    val sha256: String = "",
    @SerialName("download_url") val downloadUrl: String = "",
    /** 本次版本更新内容（服务端读 AniPlayer-<version>[variant].md 侧车文件，缺失为空串）。 */
    val notes: String = "",
)

@Serializable
data class AppLatestPayload(
    val ok: Boolean = true,
    val releases: List<AppRelease> = emptyList(),
    val latest: AppRelease? = null,
)

// ---- 诊断 / 审计（管理员） ----

@Serializable
data class AuditEvent(
    val id: Long = 0,
    @SerialName("request_id") val requestId: String? = null,
    @SerialName("actor_id") val actorId: String? = null,
    val action: String = "",
    val resource: String? = null,
    @SerialName("created_at") val createdAt: String? = null,
)

@Serializable
data class AuditPayload(val ok: Boolean = true, val events: List<AuditEvent> = emptyList())

// ---- 单集下载实时状态（详情页下载中弹层） ----

@Serializable
data class DownloadProgress(
    val ratio: Double = 0.0,
    val percent: Double = 0.0,
    @SerialName("total_size") val totalSize: Double = 0.0,
    @SerialName("completed_size") val completedSize: Double = 0.0,
    @SerialName("download_speed") val downloadSpeed: Double = 0.0,
    @SerialName("eta_seconds") val etaSeconds: Double? = null,
)

@Serializable
data class EpisodeDownloadStatus(
    val ok: Boolean = true,
    @SerialName("bangumi_id") val bangumiId: Int = 0,
    val episode: Double = 0.0,
    val status: String = "unknown",
    val progress: DownloadProgress = DownloadProgress(),
)

// ---- 二维码登录（/api/v1/auth/qr/*） ----

@Serializable
data class QrLoginTicket(
    val ok: Boolean = true,
    val ticket: String = "",
    val secret: String = "",
    val device: String = "",
    @SerialName("expires_at") val expiresAt: Double = 0.0,
)

@Serializable
data class QrCredentials(val ticket: String, val secret: String)

@Serializable
data class QrLoginStatus(
    val ok: Boolean = true,
    val state: String = "pending",
    val device: String? = null,
    @SerialName("expires_at") val expiresAt: Double? = null,
    val user: User? = null,
)

// ---- AI 找番 Agent（/api/v1/discover/ai-search、runs、threads） ----

@Serializable
data class AgentCitation(val label: String = "", val url: String = "")

@Serializable
data class AgentAction(
    val id: String = "",
    val type: String = "",
    val label: String = "",
    @SerialName("source_label") val sourceLabel: String = "",
    val state: String = "ready",
)

@Serializable
data class AgentCandidate(
    val key: String = "",
    val title: String = "",
    @SerialName("original_title") val originalTitle: String? = null,
    val summary: String? = null,
    val cover: String? = null,
    val year: Int? = null,
    @SerialName("rating_score") val ratingScore: Double? = null,
    @SerialName("rating_total") val ratingTotal: Int? = null,
    val confidence: Double = 0.0,
    val reason: String = "",
    val sources: List<String> = emptyList(),
    @SerialName("locally_available") val locallyAvailable: Boolean = false,
    @SerialName("local_bangumi_id") val localBangumiId: Int? = null,
    @SerialName("bangumi_subject_id") val bangumiSubjectId: Int? = null,
    @SerialName("mikan_id") val mikanId: Int? = null,
    val citations: List<AgentCitation> = emptyList(),
    val action: AgentAction? = null,
)

@Serializable
data class AgentApproval(
    val title: String = "",
    val operation: String = "",
    val source: String = "",
    val destination: String = "",
    val recursive: Boolean = false,
    val reason: String? = null,
    @SerialName("approval_reason") val approvalReason: String? = null,
    val action: AgentAction? = null,
)

@Serializable
data class AgentStep(
    val id: String = "",
    val title: String = "",
    val detail: String = "",
    val status: String = "pending",
)

@Serializable
data class RetrievalStats(
    @SerialName("query_terms") val queryTerms: Int? = null,
    @SerialName("cloud_candidates") val cloudCandidates: Int? = null,
    @SerialName("local_matches") val localMatches: Int? = null,
    val recommended: Int? = null,
    val autonomous: Boolean? = null,
    @SerialName("tool_calls") val toolCalls: Map<String, Int>? = null,
)

@Serializable
data class AgentStage(
    val round: Int? = null,
    val text: String = "",
)

@Serializable
data class AgentUiStream(
    val tool: String = "",
    val arguments: String = "",
)

@Serializable
data class AgentJobRef(
    val id: String = "",
    val type: String = "",
    val status: String = "",
    val title: String? = null,
)

@Serializable
data class AgentUserMemoryEntry(
    val id: String = "",
    val category: String = "preference",
    val content: String = "",
    @SerialName("source_thread_id") val sourceThreadId: String? = null,
    val pinned: Boolean = false,
    @SerialName("created_at") val createdAt: Double = 0.0,
    @SerialName("updated_at") val updatedAt: Double = 0.0,
)

@Serializable
data class AgentUserMemoryPayload(
    val ok: Boolean = true,
    val entries: List<AgentUserMemoryEntry> = emptyList(),
    val entry: AgentUserMemoryEntry? = null,
    val limit: Int = 40,
    @SerialName("max_content_chars") val maxContentChars: Int = 180,
    val categories: Map<String, String> = emptyMap(),
)

@Serializable
data class AddAgentUserMemoryRequest(
    val content: String,
    val category: String = "preference",
    val pinned: Boolean = false,
)

@Serializable
data class AgentRoundUsage(
    val round: Int = 1,
    @SerialName("prompt_tokens") val promptTokens: Int = 0,
    @SerialName("completion_tokens") val completionTokens: Int = 0,
    @SerialName("total_tokens") val totalTokens: Int = 0,
    @SerialName("cached_tokens") val cachedTokens: Int? = null,
    @SerialName("reasoning_tokens") val reasoningTokens: Int? = null,
    val model: String? = null,
)

@Serializable
data class AgentTokenUsage(
    @SerialName("prompt_tokens") val promptTokens: Int = 0,
    @SerialName("completion_tokens") val completionTokens: Int = 0,
    @SerialName("total_tokens") val totalTokens: Int = 0,
    @SerialName("cached_tokens") val cachedTokens: Int? = null,
    @SerialName("reasoning_tokens") val reasoningTokens: Int? = null,
    val calls: Int? = null,
    val rounds: List<AgentRoundUsage> = emptyList(),
)

@Serializable
data class AgentResult(
    val answer: String? = null,
    @SerialName("stream_answer") val streamAnswer: String? = null,
    val ui: List<JsonElement> = emptyList(),
    @SerialName("ui_stream") val uiStream: AgentUiStream? = null,
    @SerialName("model_mode") val modelMode: String? = null,
    @SerialName("model_used") val modelUsed: String? = null,
    val usage: AgentTokenUsage? = null,
    @SerialName("model_warning") val modelWarning: String? = null,
    @SerialName("error_code") val errorCode: String? = null,
    @SerialName("error_message") val errorMessage: String? = null,
    val partial: Boolean? = null,
    @SerialName("awaiting_clarification") val awaitingClarification: Boolean? = null,
    @SerialName("conversation_only") val conversationOnly: Boolean? = null,
    @SerialName("series_request") val seriesRequest: Boolean? = null,
    val steps: List<AgentStep> = emptyList(),
    val stages: List<AgentStage> = emptyList(),
    val log: List<AgentLogLine> = emptyList(),
    @SerialName("retrieval_stats") val retrievalStats: RetrievalStats? = null,
    val items: List<AgentCandidate> = emptyList(),
    val approvals: List<AgentApproval> = emptyList(),
    val jobs: List<AgentJobRef> = emptyList(),
)

@Serializable
data class AgentLogLine(val kind: String = "", val text: String = "")

@Serializable
data class AgentRun(
    val id: String = "",
    @SerialName("thread_id") val threadId: String = "",
    @SerialName("job_id") val jobId: String = "",
    val status: String = "queued",
    val mode: String = "",
    val query: String = "",
    val error: String? = null,
    @SerialName("error_code") val errorCode: String? = null,
    val result: AgentResult? = null,
    @SerialName("created_at") val createdAt: Double = 0.0,
    @SerialName("updated_at") val updatedAt: Double = 0.0,
)

@Serializable
data class AgentRunPayload(val ok: Boolean = true, val run: AgentRun)

@Serializable
data class AgentRunsPayload(val ok: Boolean = true, val runs: List<AgentRun> = emptyList())

@Serializable
data class AgentThread(
    val id: String = "",
    val title: String = "",
    val state: String = "",
    @SerialName("created_at") val createdAt: Double = 0.0,
    @SerialName("updated_at") val updatedAt: Double = 0.0,
    @SerialName("message_count") val messageCount: Int? = null,
    @SerialName("last_message") val lastMessage: String? = null,
)

@Serializable
data class AgentThreadsPayload(val ok: Boolean = true, val threads: List<AgentThread> = emptyList())

@Serializable
data class AgentMessage(
    val id: String = "",
    @SerialName("thread_id") val threadId: String = "",
    val role: String = "assistant",
    val content: String = "",
    val citations: List<AgentCitation> = emptyList(),
    val payload: AgentMessagePayload? = null,
    @SerialName("created_at") val createdAt: Double = 0.0,
)

@Serializable
data class AgentMessagePayload(
    val kind: String? = null,
    @SerialName("run_id") val runId: String? = null,
    val images: List<String> = emptyList(),
    val ui: List<JsonElement> = emptyList(),
    val followup: Boolean = false,
    val hidden: Boolean = false,
    val items: List<AgentCandidate> = emptyList(),
    val approvals: List<AgentApproval> = emptyList(),
    val steps: List<AgentStep> = emptyList(),
    val stages: List<AgentStage> = emptyList(),
    val log: List<AgentLogLine> = emptyList(),
    val jobs: List<AgentJobRef> = emptyList(),
    @SerialName("model_used") val modelUsed: String? = null,
    @SerialName("model_mode") val modelMode: String? = null,
    val usage: AgentTokenUsage? = null,
    @SerialName("model_warning") val modelWarning: String? = null,
)

@Serializable
data class AgentMessagesPayload(
    val ok: Boolean = true,
    val thread: AgentThread? = null,
    val messages: List<AgentMessage> = emptyList(),
    @SerialName("latest_run") val latestRun: AgentRun? = null,
)

@Serializable
data class AgentSearchRequest(
    val content: String,
    @SerialName("thread_id") val threadId: String,
    @SerialName("client_action_key") val clientActionKey: String,
    @SerialName("local_search") val localSearch: Boolean = true,
    val images: List<String> = emptyList(),
)

@Serializable
data class AgentSearchResponse(
    val ok: Boolean = true,
    @SerialName("thread_id") val threadId: String = "",
    val run: AgentRun,
    val job: Job? = null,
)

@Serializable
data class AgentConfirmResponse(
    val ok: Boolean = true,
    val existing: Boolean? = null,
    val action: AgentAction? = null,
    val job: Job? = null,
)

// ---- 用户管理（/api/users、/api/v1/users） ----

@Serializable
data class PermissionItem(
    val id: String = "",
    val label: String = "",
    val description: String? = null,
)

@Serializable
data class PermissionGroup(val id: String = "", val label: String = "", val permissions: List<PermissionItem> = emptyList())

@Serializable
data class ManagedUser(
    val id: String = "",
    val username: String = "",
    val role: String = "user",
    val enabled: Boolean = true,
    val permissions: List<String> = emptyList(),
    @SerialName("daily_traffic_limit_gb") val dailyTrafficLimitGb: Double? = null,
    @SerialName("daily_traffic_used_bytes") val dailyTrafficUsedBytes: Long? = null,
)

@Serializable
data class UsersPayload(
    val ok: Boolean = true,
    val users: List<ManagedUser> = emptyList(),
    val permissions: List<PermissionGroup> = emptyList(),
)

@Serializable
data class CreateUserRequest(
    val username: String,
    val password: String,
    val permissions: List<String> = emptyList(),
    @SerialName("daily_traffic_limit_gb") val dailyTrafficLimitGb: Double = 0.0,
)

@Serializable
data class UpdateUserRequest(
    @SerialName("user_id") val userId: String,
    val permissions: List<String>? = null,
    val enabled: Boolean? = null,
    @SerialName("daily_traffic_limit_gb") val dailyTrafficLimitGb: Double? = null,
    val password: String? = null,
)

// ---- 设置（/api/settings，按节提交；值统一转字符串展示，提交时按白名单还原类型） ----

@Serializable
data class SettingsSectionPayload(val section: String, val values: Map<String, String>)

@Serializable
data class ConnectivityTestResult(
    val ok: Boolean = true,
    val message: String? = null,
    @SerialName("elapsed_ms") val elapsedMs: Double? = null,
    val count: Int? = null,
    @SerialName("latency_ms") val latencyMs: Double? = null,
)

// ---- 媒体目录（/api/v1/media-roots*） ----

@Serializable
data class MediaRoot(
    val id: Int = 0,
    val name: String = "",
    @SerialName("host_path") val hostPath: String? = null,
    @SerialName("downloader_path") val downloaderPath: String? = null,
    @SerialName("is_primary") val isPrimary: Boolean = false,
    val enabled: Boolean = true,
    @SerialName("layout_mode") val layoutMode: String = "auto",
    @SerialName("scan_interval_seconds") val scanIntervalSeconds: Int = 21600,
    @SerialName("recursive_depth") val recursiveDepth: Int = 5,
    @SerialName("source_priority") val sourcePriority: List<String> = emptyList(),
    @SerialName("metadata_language") val metadataLanguage: String = "zh-CN",
    @SerialName("ignore_patterns") val ignorePatterns: List<String> = emptyList(),
    @SerialName("llm_assist") val llmAssist: Boolean = true,
    val status: String = "pending",
    @SerialName("last_error") val lastError: String? = null,
    @SerialName("last_scan_at") val lastScanAt: Double? = null,
)

@Serializable
data class MediaRootPayload(val ok: Boolean = true, val item: MediaRoot? = null)

@Serializable
data class MediaRootsPayload(val ok: Boolean = true, val items: List<MediaRoot> = emptyList())

@Serializable
data class MediaRootRequest(
    val name: String,
    @SerialName("host_path") val hostPath: String,
    @SerialName("downloader_path") val downloaderPath: String? = null,
    @SerialName("is_primary") val isPrimary: Boolean = false,
    val enabled: Boolean = true,
    @SerialName("layout_mode") val layoutMode: String = "auto",
    @SerialName("scan_interval_seconds") val scanIntervalSeconds: Int = 21600,
    @SerialName("recursive_depth") val recursiveDepth: Int = 5,
    @SerialName("source_priority") val sourcePriority: List<String> = listOf("bangumi", "tmdb"),
    @SerialName("metadata_language") val metadataLanguage: String = "zh-CN",
    @SerialName("ignore_patterns") val ignorePatterns: List<String> = emptyList(),
    @SerialName("llm_assist") val llmAssist: Boolean = true,
)

@Serializable
data class StorageDirectory(
    val name: String? = null,
    val path: String = "",
    val filesystem: String? = null,
)

@Serializable
data class StorageDirectoriesPayload(
    val ok: Boolean = true,
    val path: String = "",
    val parent: String? = null,
    val directories: List<StorageDirectory> = emptyList(),
)

// ---- 刮削审核（/api/v1/scrape/reviews*） ----

@Serializable
data class ScrapeCandidate(
    val id: Long = 0,
    @SerialName("item_id") val itemId: Long = 0,
    val provider: String = "",
    @SerialName("provider_id") val providerId: String = "",
    val title: String = "",
    val year: Int? = null,
    val score: Double = 0.0,
    @SerialName("llm_explanation") val llmExplanation: String? = null,
)

@Serializable
data class ScrapeReviewItem(
    val id: Long = 0,
    @SerialName("library_key") val libraryKey: String = "",
    @SerialName("folder_name") val folderName: String = "",
    val title: String = "",
    val year: Int? = null,
    val season: Int = 1,
)

@Serializable
data class ScrapeReview(
    val item: ScrapeReviewItem = ScrapeReviewItem(),
    val candidates: List<ScrapeCandidate> = emptyList(),
    // 确认面可读标题: 季号/类型词目录(「Season 1」)由后端用系列层重建。
    @SerialName("display_title") val displayTitle: String? = null,
    // 条目完整落盘路径(媒体根 host_path + 相对路径), 供核对。
    @SerialName("media_path") val mediaPath: String? = null,
)

@Serializable
data class ScrapeReviewsPayload(
    val ok: Boolean = true,
    val items: List<ScrapeReview> = emptyList(),
    val providers: Map<String, ProviderAvailability> = emptyMap(),
)

@Serializable
data class ProviderAvailability(val enabled: Boolean = false, val label: String = "", val reason: String? = null)

@Serializable
data class ScrapeResolveRequest(
    @SerialName("candidate_id") val candidateId: Long? = null,
    @SerialName("provider_id") val providerId: String? = null,
    val provider: String? = null,
    val action: String? = null,
    @SerialName("tmdb_id") val tmdbId: Int? = null,
)

// ---- 本地/批量换源上传（/api/bulk-upload-plan、/api/upload*、/api/v1/uploads 分片） ----

@Serializable
data class BulkUploadTarget(
    val mode: String = "direct",
    @SerialName("target_key") val targetKey: String = "",
    val hash: String? = null,
    @SerialName("source_url") val sourceUrl: String? = null,
    @SerialName("source_hash") val sourceHash: String? = null,
    val episode: Double = 0.0,
    val name: String? = null,
)

@Serializable
data class BulkUploadEntry(
    @SerialName("file_index") val fileIndex: Int = 0,
    val name: String = "",
    @SerialName("relative_path") val relativePath: String? = null,
    val size: Long = 0,
    val episode: Double? = null,
    @SerialName("suggested_episode") val suggestedEpisode: Double? = null,
    val confidence: Double? = null,
    val reason: String? = null,
    @SerialName("needs_resolution") val needsResolution: Boolean = false,
    @SerialName("size_mismatch") val sizeMismatch: Boolean = false,
    @SerialName("has_existing") val hasExisting: Boolean = false,
    @SerialName("target_options") val targetOptions: List<BulkUploadTarget> = emptyList(),
    @SerialName("default_target_key") val defaultTargetKey: String? = null,
)

@Serializable
data class BulkUploadPlan(
    val ok: Boolean = true,
    val entries: List<BulkUploadEntry> = emptyList(),
    @SerialName("needs_resolution_count") val needsResolutionCount: Int = 0,
    @SerialName("fallback_reason") val fallbackReason: String? = null,
)

@Serializable
data class BulkPlanRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    @SerialName("selected_episodes") val selectedEpisodes: List<Double> = emptyList(),
    val files: List<BulkPlanFile> = emptyList(),
)

@Serializable
data class BulkPlanFile(
    val index: Int,
    val name: String,
    @SerialName("relative_path") val relativePath: String? = null,
    val size: Long,
)

@Serializable
data class ReplacementOption(
    val id: Long = 0,
    val name: String = "",
    @SerialName("updated_text") val updatedText: String? = null,
    val current: Boolean = false,
    @SerialName("already_subscribed") val alreadySubscribed: Boolean = false,
)

@Serializable
data class ReplacementOptionsPayload(
    val ok: Boolean = true,
    val groups: List<ReplacementOption> = emptyList(),
    @SerialName("default_filters") val defaultFilters: List<String> = emptyList(),
)

@Serializable
data class ReplacementSource(
    val episode: Double = 0.0,
    @SerialName("group_name") val groupName: String? = null,
    val title: String? = null,
)

@Serializable
data class ReplacementPreviewPayload(
    val ok: Boolean = true,
    val submitted: List<ReplacementSource> = emptyList(),
    val missing: List<Double> = emptyList(),
    val message: String? = null,
    @SerialName("torrent_files") val torrentFiles: List<ReplacementTorrentManifest> = emptyList(),
)

@Serializable
data class ReplacementDownloadRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    @SerialName("subgroup_id") val subgroupId: Long? = null,
    val episodes: List<Double> = emptyList(),
    val scope: String = "single",
    val filters: List<String> = emptyList(),
    @SerialName("dry_run") val dryRun: Boolean = false,
    /** qB 接收任务后立即返回；元数据补种由服务端后台继续。 */
    @SerialName("fast_return") val fastReturn: Boolean = false,
    @SerialName("episode_kind") val episodeKind: String? = null,
    @SerialName("inspect_files") val inspectFiles: Boolean = false,
    @SerialName("torrent_choices") val torrentChoices: List<ReplacementTorrentChoice> = emptyList(),
)

@Serializable
data class RetryDownloadRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    @SerialName("torrent_id") val torrentId: Long? = null,
    @SerialName("source_url") val sourceUrl: String? = null,
    @SerialName("source_hash") val sourceHash: String? = null,
)

@Serializable
data class TorrentLink(
    val id: Long? = null,
    @SerialName("torrent_id") val torrentId: Long? = null,
    @SerialName("source_type") val sourceType: String? = null,
    val name: String? = null,
    val magnet: String? = null,
    val url: String? = null,
    val hash: String? = null,
)

@Serializable
data class QbTaskInfo(
    val hash: String? = null,
    val name: String? = null,
    val state: String? = null,
    val progress: Double? = null,
    val size: Double? = null,
    val completed: Double? = null,
    val dlspeed: Double? = null,
)
