package app.aniplayer.shared.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class WatchProgress(
    @SerialName("bangumi_id") val bangumiId: Int = 0,
    val episode: Double = 0.0,
    val file: Int = 0,
    val position: Double = 0.0,
    val duration: Double = 0.0,
    val completed: Boolean = false,
    @SerialName("updated_at") val updatedAt: Double = 0.0,
    @SerialName("episode_kind") val episodeKind: String = "tv",
)

@Serializable
data class WatchProgressPayload(
    val ok: Boolean = true,
    val items: Map<String, WatchProgress> = emptyMap(),
) {
    /** Older responses and cached payloads only mark special episodes in the key. */
    val mediaItems: Map<String, WatchProgress>
        get() = items.mapValues { (key, value) ->
            if (key.endsWith("::sp") && value.episodeKind != "sp") value.copy(episodeKind = "sp") else value
        }
}

@Serializable
data class WatchProgressUpdate(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int,
    val position: Double,
    val duration: Double,
    @SerialName("episode_kind") val episodeKind: String = "tv",
    val revision: Long? = null,
)

@Serializable
data class WatchProgressSaved(val ok: Boolean = true, val item: WatchProgress)

data class PlaybackRequest(
    val bangumiId: Int,
    val episode: Double,
    val file: Int,
    val title: String,
    /** 清晰度切换：仅对兼容播放（HLS 转码）生效。 */
    @SerialName("quality_height") val qualityHeight: Int? = null,
    /** 字幕烧录模式：非空时强制走转码并把字幕烧进画面。 */
    @SerialName("subtitle_id") val subtitleId: String? = null,
    /** 外挂 VTT 轨道字幕（服务端按偏移/位置/字号渲染后的绝对地址）。 */
    @SerialName("subtitle_url") val subtitleUrl: String? = null,
    val originalQuality: Boolean = false,
    val episodeKind: String = "tv",
) {
    val mediaKey get() = PlaybackMediaKey(bangumiId, episode, file, episodeKind)
    val sourcePreferenceKey: String
        get() = "$bangumiId:${episode.toString().removeSuffix(".0")}" + if (episodeKind == "sp") "::sp" else ""
}

@Serializable
data class PlaybackMediaKey(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int,
    @SerialName("episode_kind") val episodeKind: String,
)
