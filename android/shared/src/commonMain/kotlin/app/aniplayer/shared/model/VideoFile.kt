package app.aniplayer.shared.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class VideoFile(
    val index: Int = 0,
    val size: Long = 0L,
    val duration: Double = 0.0,
    val width: Int? = null,
    val height: Int? = null,
    @SerialName("codec_name") val codecName: String = "",
    @SerialName("pix_fmt") val pixelFormat: String = "",
    @SerialName("audio_codec") val audioCodec: String = "",
    val profile: String = "",
    @SerialName("compatibility_required") val compatibilityRequired: Boolean = false,
    @SerialName("quality_options") val qualityOptions: List<VideoQuality> = emptyList(),
    @SerialName("source_id") val sourceId: String = "",
    @SerialName("source_label") val sourceLabel: String = "",
    @SerialName("audio_tracks") val audioTracks: List<VideoAudioTrack> = emptyList(),
    @SerialName("source_version") val sourceVersion: String? = null,
)

/** The stream index is absolute within the probed file. */
@Serializable
data class VideoAudioTrack(
    @SerialName("stream_index") val streamIndex: Int,
    val codec: String = "",
    val language: String = "",
    val title: String = "",
    @SerialName("default") val isDefault: Boolean = false,
) {
    fun displayTitle(trackNumber: Int): String = title.trim().ifEmpty { "音轨 $trackNumber" }

    val displayDetails: String
        get() = listOf(
            language.trim().takeUnless { it.equals("und", ignoreCase = true) }.orEmpty(),
            codec.trim().uppercase(),
            if (isDefault) "默认" else "",
        ).filter { it.isNotEmpty() }.joinToString(" · ")
}

/** /api/video/meta 返回的 files[]：同一集的多个可用版本（不同字幕组/分辨率）。 */
@Serializable
data class VideoFileSummary(
    val index: Int = 0,
    val name: String? = null,
    val size: Long = 0L,
    @SerialName("source_id") val sourceId: String = "",
    @SerialName("source_label") val sourceLabel: String = "",
    @SerialName("media_info") val mediaInfo: VideoFileMediaInfo? = null,
    @SerialName("source_version") val sourceVersion: String? = null,
)
