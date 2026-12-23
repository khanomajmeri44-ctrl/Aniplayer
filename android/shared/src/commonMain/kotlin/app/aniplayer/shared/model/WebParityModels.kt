package app.aniplayer.shared.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/** 访客登录状态（GET /api/v1/auth/guest）。 */
@Serializable
data class GuestStatusPayload(
    val ok: Boolean = true,
    val initialized: Boolean = true,
    val enabled: Boolean = false,
)

/** 邀请码注册发码请求（POST /api/v1/register/email-code）。 */
@Serializable
data class RegisterEmailCodeRequest(
    @SerialName("invite_code") val inviteCode: String,
    val email: String,
)

/** 邀请码注册请求（POST /api/v1/register）。 */
@Serializable
data class RegisterWithInviteRequest(
    @SerialName("invite_code") val inviteCode: String,
    val email: String,
    val code: String,
    val username: String,
    val password: String,
)

/** 管理员访客浏览开关状态（GET/POST /api/v1/users/guest-access）。 */
@Serializable
data class GuestAccessPayload(
    val ok: Boolean = true,
    @SerialName("guest_access") val guestAccess: Boolean = false,
)

/** 邀请码记录（GET /api/v1/invites）。 */
@Serializable
data class InviteRecord(
    val id: Int = 0,
    val code: String = "",
    val name: String? = null,
    @SerialName("created_by") val createdBy: String = "",
    val permissions: List<String> = emptyList(),
    @SerialName("daily_traffic_limit_gb") val dailyTrafficLimitGb: Double = 0.0,
    @SerialName("max_uses") val maxUses: Int = 1,
    @SerialName("used_count") val usedCount: Int = 0,
    @SerialName("expires_at") val expiresAt: Double? = null,
    val expired: Boolean = false,
    val disabled: Boolean = false,
    @SerialName("created_at") val createdAt: Double = 0.0,
)

@Serializable
data class InvitesPayload(
    val ok: Boolean = true,
    val invites: List<InviteRecord> = emptyList(),
)

@Serializable
data class CreateInviteRequest(
    val name: String? = null,
    val code: String? = null,
    val permissions: List<String> = emptyList(),
    @SerialName("daily_traffic_limit_gb") val dailyTrafficLimitGb: Double = 0.0,
    @SerialName("max_uses") val maxUses: Int = 1,
    @SerialName("expires_days") val expiresDays: Int = 7,
)

@Serializable
data class InviteCreatedPayload(
    val ok: Boolean = true,
    val invite: InviteRecord? = null,
)

/** 手动 RSS 订阅偏好与请求/响应模型。 */
@Serializable
data class ManualRssPreferences(
    val requirements: String = "",
    val filters: List<String> = emptyList(),
    @SerialName("download_existing") val downloadExisting: Boolean = true,
)

@Serializable
data class ManualRssRequest(
    val url: String,
    val title: String = "",
    @SerialName("group_name") val groupName: String = "",
    val season: Int = 0,
    val requirements: String = "",
    val filters: List<String> = emptyList(),
    @SerialName("download_existing") val downloadExisting: Boolean = true,
    @SerialName("dry_run") val dryRun: Boolean = true,
)

@Serializable
data class ManualRssAnalysis(
    val confidence: Double = 0.0,
    val warnings: List<String> = emptyList(),
    val dpi: String? = null,
    val source: String? = null,
    val subtitle: String? = null,
)

@Serializable
data class ManualRssDownloadPlanItem(
    val episode: Double? = null,
    val name: String = "",
)

@Serializable
data class ManualRssResult(
    val ok: Boolean = true,
    @SerialName("dry_run") val dryRun: Boolean = false,
    val subscribed: Boolean = false,
    @SerialName("already_subscribed") val alreadySubscribed: Boolean = false,
    val title: String = "",
    @SerialName("group_name") val groupName: String = "",
    val season: Int = 0,
    val cover: String? = null,
    @SerialName("item_count") val itemCount: Int = 0,
    val samples: List<String> = emptyList(),
    val analysis: ManualRssAnalysis = ManualRssAnalysis(),
    @SerialName("initial_download_plan") val initialDownloadPlan: List<ManualRssDownloadPlanItem> = emptyList(),
    val message: String = "",
)

@Serializable
data class ManualRssSubscription(
    @SerialName("rss_id") val rssId: Int = 0,
    @SerialName("bangumi_id") val bangumiId: Int = 0,
    val title: String = "",
    @SerialName("group_name") val groupName: String = "",
    val season: Int = 0,
    val filters: List<String> = emptyList(),
    val cover: String? = null,
    @SerialName("source_host") val sourceHost: String = "",
)

@Serializable
data class ManualRssListResult(
    val ok: Boolean = true,
    val items: List<ManualRssSubscription> = emptyList(),
    val count: Int = 0,
)

@Serializable
data class ManualRssUpdateRequest(
    val title: String? = null,
    @SerialName("group_name") val groupName: String? = null,
    val season: Int? = null,
    val filters: List<String>? = null,
)

/** 番剧元数据手动修改（PATCH /api/v1/library/{key}/metadata）。 */
@Serializable
data class LibraryMetadataPatch(
    @SerialName("bangumi_subject_id") val bangumiSubjectId: Int? = null,
    val title: String? = null,
    @SerialName("original_title") val originalTitle: String? = null,
    val year: Int? = null,
    @SerialName("clear_cover") val clearCover: Boolean? = null,
)

/** 剧集优先下载响应（POST /api/v1/library/{id}/episodes/{ep}/prioritize）。 */
@Serializable
data class PrioritizeEpisodeResponse(
    val ok: Boolean = true,
    val prioritized: List<String> = emptyList(),
    val resumed: List<String> = emptyList(),
)

/** AI 语音识别与双语字幕状态/提交模型。 */
@Serializable
data class AiSubsTrackInfo(
    val index: Int = 0,
    val codec: String? = null,
    val channels: Int? = null,
    val language: String? = null,
    val title: String? = null,
    val default: Boolean = false,
    val label: String? = null,
)

@Serializable
data class AiSubsEstimate(
    @SerialName("min_seconds") val minSeconds: Double? = null,
    @SerialName("max_seconds") val maxSeconds: Double? = null,
    val note: String? = null,
    val basis: String? = null,
)

@Serializable
data class AiSubsExistingItem(
    val id: String = "",
    val name: String = "",
)

@Serializable
data class AiSubsStageSummary(
    val key: String? = null,
    val label: String? = null,
    val status: String? = null,
)

@Serializable
data class AiSubsJobView(
    val stage: AiSubsStageSummary? = null,
)

@Serializable
data class AiSubsStatusJob(
    val id: String = "",
    val status: String = "",
    val message: String? = null,
    val error: String? = null,
    val percent: Double = 0.0,
    val aisubs: AiSubsJobView? = null,
)

@Serializable
data class AiSubsStatus(
    val ok: Boolean = true,
    val enabled: Boolean = false,
    val configured: Boolean = false,
    val duration: Double? = null,
    val tracks: List<AiSubsTrackInfo> = emptyList(),
    @SerialName("default_track_index") val defaultTrackIndex: Int? = null,
    @SerialName("ambiguous_track") val ambiguousTrack: Boolean = false,
    @SerialName("active_job") val activeJob: AiSubsStatusJob? = null,
    @SerialName("recent_job") val recentJob: AiSubsStatusJob? = null,
    val existing: List<AiSubsExistingItem> = emptyList(),
    val estimate: AiSubsEstimate? = null,
)

@Serializable
data class AiSubsSubmitRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int = 0,
    @SerialName("track_index") val trackIndex: Int? = null,
    @SerialName("episode_kind") val episodeKind: String = "tv",
)

@Serializable
data class JobSubmitId(val id: String = "")

@Serializable
data class JobSubmitPayload(
    val ok: Boolean = true,
    val job: JobSubmitId = JobSubmitId(),
)

/** 硬字幕 OCR 画面文字翻译状态/提交模型。 */
@Serializable
data class HardsubJobView(
    val stage: AiSubsStageSummary? = null,
    val eta: String? = null,
)

@Serializable
data class HardsubStatusJob(
    val id: String = "",
    val status: String = "",
    val message: String? = null,
    val error: String? = null,
    @SerialName("result_message") val resultMessage: String? = null,
    val percent: Double = 0.0,
    val hardsub: HardsubJobView? = null,
)

@Serializable
data class HardsubStatus(
    val ok: Boolean = true,
    val enabled: Boolean = false,
    @SerialName("engine_available") val engineAvailable: Boolean = false,
    @SerialName("active_job") val activeJob: HardsubStatusJob? = null,
    @SerialName("last_job") val lastJob: HardsubStatusJob? = null,
    @SerialName("existing_output") val existingOutput: Boolean = false,
)

@Serializable
data class HardsubSubmitRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int = 0,
    val mode: String = "generate",
    @SerialName("episode_kind") val episodeKind: String = "tv",
)

/** 任务页活跃 qBittorrent 下载总览（GET /api/v1/downloads/active）。 */
@Serializable
data class ActiveDownloadRow(
    @SerialName("bangumi_id") val bangumiId: Int = 0,
    val title: String = "",
    val episode: Double? = null,
    @SerialName("display_episode") val displayEpisode: Double? = null,
    val waiting: Boolean = false,
    val progress: DownloadProgress = DownloadProgress(),
)

@Serializable
data class DownloadsOverview(
    val ok: Boolean = true,
    val items: List<ActiveDownloadRow> = emptyList(),
    @SerialName("updated_at") val updatedAt: String? = null,
)

/** 小寻视觉能力查询（GET /api/v1/agent/vision）。 */
@Serializable
data class AgentVisionCapability(
    val capable: Boolean? = null,
    val configured: Boolean = false,
    val model: String = "",
    val detail: String? = null,
)

/** AI 任务执行轨迹追踪（GET /api/v1/jobs/{job_id}/agent-trace）。 */
@Serializable
data class AgentTraceJob(
    val id: String = "",
    val type: String = "",
    val status: String = "",
    val title: String = "",
    val message: String? = null,
    val error: String? = null,
    val percent: Double = 0.0,
)

@Serializable
data class AgentTraceRetrievalStats(
    @SerialName("tool_calls") val toolCalls: Map<String, Int> = emptyMap(),
)

@Serializable
data class AgentTraceRun(
    @SerialName("run_id") val runId: String = "",
    @SerialName("thread_id") val threadId: String = "",
    val status: String = "",
    val mode: String = "",
    val query: String = "",
    val answer: String = "",
    val error: String = "",
    @SerialName("retrieval_stats") val retrievalStats: AgentTraceRetrievalStats = AgentTraceRetrievalStats(),
    val steps: List<AgentStep> = emptyList(),
    val log: List<AgentLogLine> = emptyList(),
)

@Serializable
data class AgentTraceSourceAudit(
    val source: String = "",
    val status: String = "",
    val candidates: Int? = null,
    val detail: String = "",
)

@Serializable
data class AgentTraceProposal(
    val title: String? = null,
    val state: String? = null,
    @SerialName("source_audit") val sourceAudit: List<AgentTraceSourceAudit> = emptyList(),
)

@Serializable
data class AgentJobTracePayload(
    val ok: Boolean = true,
    val job: AgentTraceJob = AgentTraceJob(),
    val run: AgentTraceRun? = null,
    val proposal: AgentTraceProposal? = null,
)
