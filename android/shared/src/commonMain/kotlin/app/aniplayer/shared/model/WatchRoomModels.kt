package app.aniplayer.shared.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// ---- 一起看房间（REST + WS 实时同步） ----

@Serializable
data class WatchRoom(
    val id: String = "",
    val name: String = "",
    val title: String = "",
    @SerialName("host_username") val hostUsername: String = "",
    @SerialName("bangumi_id") val bangumiId: Int = 0,
    val episode: Double = 0.0,
    val file: Int = 0,
    val members: Int = 0,
    @SerialName("host_connected") val hostConnected: Boolean = false,
    @SerialName("episode_kind") val episodeKind: String = "tv",
) {
    val mediaKey get() = PlaybackMediaKey(bangumiId, episode, file, episodeKind)

    /** A room name or host label belongs to the session, never to the series.
     * Resolve the series title from the current media after opening it. */
    fun playbackRequest() = PlaybackRequest(bangumiId, episode, file, title = "", episodeKind = episodeKind)
}

/** 房主广播的播放状态；position 为绝对媒体位置（含转码源起点）。 */
@Serializable
data class WatchRoomState(
    val position: Double = 0.0,
    val duration: Double = 0.0,
    val playing: Boolean = false,
    val buffering: Boolean = false,
    @SerialName("playback_rate") val playbackRate: Double = 1.0,
    @SerialName("server_time") val serverTime: Double = 0.0,
)

@Serializable
data class WatchRoomsPayload(val ok: Boolean = true, val rooms: List<WatchRoom> = emptyList())

@Serializable
data class WatchRoomPayload(val ok: Boolean = true, val room: WatchRoom)

@Serializable
data class CreateWatchRoomRequest(
    val name: String,
    val title: String,
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int,
    @SerialName("episode_kind") val episodeKind: String = "tv",
)

@Serializable
data class MoveWatchRoomRequest(
    @SerialName("bangumi_id") val bangumiId: Int,
    val episode: Double,
    val file: Int,
    val title: String? = null,
    @SerialName("episode_kind") val episodeKind: String = "tv",
)
