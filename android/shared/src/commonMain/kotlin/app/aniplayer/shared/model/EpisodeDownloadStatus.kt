package app.aniplayer.shared.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

internal val activeDownloadStatuses = setOf("downloading", "queued", "complete")
private val mediaProcessingStages = setOf("checking", "moving", "awaiting_media")

@Serializable
data class EpisodeDownloadStatusFull(
    val ok: Boolean = true,
    @SerialName("bangumi_id") val bangumiId: Int = 0,
    val episode: Double = 0.0,
    val status: String = "unknown",
    val progress: DownloadProgress = DownloadProgress(),
    val playable: Boolean? = null,
    /** 换源/校验/排队阶段文案；0% 时用它说明 qB 正在做什么。 */
    val stage: String? = null,
    @SerialName("stage_label") val stageLabel: String? = null,
    @SerialName("qb_state") val qbState: String? = null,
    @SerialName("can_retry_download") val canRetryDownload: Boolean = false,
    @SerialName("retry_source_url") val retrySourceUrl: String? = null,
    @SerialName("retry_source_hash") val retrySourceHash: String? = null,
    @SerialName("retry_torrent_id") val retryTorrentId: Long? = null,
    @SerialName("torrent_links") val torrentLinks: List<TorrentLink> = emptyList(),
    @SerialName("primary_qb_hash") val primaryQbHash: String? = null,
    @SerialName("qb_tasks") val qbTasks: List<QbTaskInfo> = emptyList(),
) {
    val isPlayable: Boolean
        get() = playable ?: (status == "complete" && stage !in mediaProcessingStages)

    val shouldPoll: Boolean
        get() = !isPlayable && (status in activeDownloadStatuses || stage in mediaProcessingStages)

    val showDownloadSpeed: Boolean
        get() = shouldPoll && (stage == "downloading" || stage.isNullOrEmpty()) && progress.percent < 100

    val displayLabel: String
        get() = when {
            isPlayable -> "已落盘（可直接播放）"
            !stageLabel.isNullOrBlank() -> stageLabel
            status == "complete" -> "已下载，等待媒体扫描确认"
            status == "downloading" -> "下载中"
            status == "queued" -> "排队等待下载"
            status == "missing" -> "已放出但暂缺资源，可尝试手动重试或换源"
            status == "upcoming" || status == "not_aired" -> "尚未播出"
            else -> "下载状态未知"
        }
}

@Serializable
data class EpisodeDownloads(val episodes: Map<String, EpisodeDownloadStatusFull> = emptyMap())
