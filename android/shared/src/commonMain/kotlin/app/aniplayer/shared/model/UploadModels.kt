package app.aniplayer.shared.model

import kotlinx.serialization.EncodeDefault
import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// ---- 分片上传（/api/v1/uploads） ----

@OptIn(ExperimentalSerializationApi::class)
@Serializable
data class UploadCreateRequest(
    val filename: String,
    val size: Long,
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int,
    @SerialName("target_version") val targetVersion: String? = null,
    @EncodeDefault(EncodeDefault.Mode.ALWAYS)
    @SerialName("episode_kind") val episodeKind: String = "tv",
    @SerialName("chunk_size") val chunkSize: Long = 4L * 1024 * 1024,
    @SerialName("conflict_policy") val conflictPolicy: String = "replace",
    @SerialName("confirm_size_mismatch") val confirmSizeMismatch: Boolean = false,
)

@Serializable
data class UploadCreateResponse(
    val ok: Boolean = true,
    @SerialName("upload_id") val uploadId: String = "",
    @SerialName("chunk_size") val chunkSize: Long = 0,
    @SerialName("received_chunks") val receivedChunks: List<Int> = emptyList(),
    val error: String? = null,
    @SerialName("size_mismatch") val sizeMismatch: Boolean = false,
    @SerialName("target_exists") val targetExists: Boolean = false,
)

@Serializable
data class UploadPreflight(
    @SerialName("target_version") val targetVersion: String? = null,
    @SerialName("size_mismatch") val sizeMismatch: Boolean = false,
    @SerialName("target_exists") val targetExists: Boolean = false,
    val target: String? = null,
    @SerialName("expected_size") val expectedSize: Long? = null,
)
