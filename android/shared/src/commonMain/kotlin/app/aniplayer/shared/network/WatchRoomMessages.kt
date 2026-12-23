package app.aniplayer.shared.network

import app.aniplayer.shared.model.WatchRoom
import app.aniplayer.shared.model.WatchRoomState
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put

/** 服务端 WS 帧（协议见 backend/ab_monitor/services/watch_rooms.py）。 */
sealed interface WatchRoomServerMessage {
    /** 加入/重连时的房间快照；state 为房主最近一次播放状态，可能为 null。 */
    data class Room(val role: String, val room: WatchRoom, val state: WatchRoomState?) : WatchRoomServerMessage

    data class Members(val count: Int) : WatchRoomServerMessage

    /** 房主播放状态广播（仅宾客会收到）。 */
    data class PlaybackState(val state: WatchRoomState) : WatchRoomServerMessage

    data class Closed(val reason: String) : WatchRoomServerMessage

    data class Failure(val message: String) : WatchRoomServerMessage

    data object Pong : WatchRoomServerMessage
}

object WatchRoomMessages {
    val json: Json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
    }

    /** 解析服务端文本帧；未知类型或结构损坏返回 null（调用方静默忽略）。 */
    fun parse(text: String): WatchRoomServerMessage? {
        val root = runCatching { json.parseToJsonElement(text) }.getOrNull() as? JsonObject ?: return null
        return when (root.str("type") ?: return null) {
            "room" -> {
                val roomElement = root["room"] as? JsonObject ?: return null
                val room = runCatching { json.decodeFromJsonElement(WatchRoom.serializer(), roomElement) }.getOrNull() ?: return null
                val stateElement = root["state"] as? JsonObject
                val state = stateElement?.let {
                    runCatching { json.decodeFromJsonElement(WatchRoomState.serializer(), it) }.getOrNull()
                }
                WatchRoomServerMessage.Room(root.str("role")?.ifBlank { null } ?: "guest", room, state)
            }
            "members" -> {
                val count = root.str("members")?.toIntOrNull() ?: return null
                WatchRoomServerMessage.Members(count)
            }
            "state" -> {
                val state = runCatching { json.decodeFromJsonElement(WatchRoomState.serializer(), root) }.getOrNull() ?: return null
                WatchRoomServerMessage.PlaybackState(state)
            }
            "room_closed" -> WatchRoomServerMessage.Closed(root.str("reason") ?: "房间已结束")
            "error" -> WatchRoomServerMessage.Failure(root.str("message") ?: "房间连接失败")
            "pong" -> WatchRoomServerMessage.Pong
            else -> null
        }
    }

    /** 房主状态上报帧；服务端限速为每 40ms 一条。 */
    fun encodeHostState(
        position: Double,
        duration: Double,
        playing: Boolean,
        buffering: Boolean,
        playbackRate: Double,
        room: WatchRoom? = null,
    ): String = buildJsonObject {
        put("type", "state")
        put("position", position)
        put("duration", duration)
        put("playing", playing)
        put("buffering", buffering)
        put("playback_rate", playbackRate)
        if (room != null) put("media", buildJsonArray {
            add(JsonPrimitive(room.bangumiId))
            add(JsonPrimitive(room.episode))
            add(JsonPrimitive(room.file))
            if (room.episodeKind == "sp") add(JsonPrimitive("sp"))
        })
    }.toString()

    fun encodePing(): String = "{\"type\":\"ping\"}"

    private fun JsonObject.str(key: String): String? = (this[key] as? JsonPrimitive)?.contentOrNull
}
