package app.aniplayer.shared.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class TranscodeStart(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int,
    @SerialName("quality_height") val qualityHeight: Int? = null,
    /** 有界码率档位 id（p360/p480/p720/p1080/auto），服务端白名单解析。 */
    @SerialName("profile_id") val profileId: String? = null,
    @SerialName("start_time") val startTime: Double,
    @SerialName("subtitle_id") val subtitleId: String? = null,
    @SerialName("client_id") val clientId: String,
    @SerialName("audio_stream") val audioStream: Int? = null,
    @SerialName("source_version") val sourceVersion: String? = null,
    @SerialName("episode_kind") val episodeKind: String = "tv",
)
