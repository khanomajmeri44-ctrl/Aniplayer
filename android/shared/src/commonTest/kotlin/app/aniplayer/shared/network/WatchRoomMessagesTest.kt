package app.aniplayer.shared.network

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue

class WatchRoomMessagesTest {
    @Test
    fun parsesRoomSnapshotWithRoleAndOptionalState() {
        val text = """
            {"type":"room","role":"guest","room":{
                "id":"abc123","name":"周五夜","title":"某番 · 第 3 集","host_username":"owner",
                "bangumi_id":42,"episode":3.0,"file":0,"members":2,"host_connected":true,
                "created_at":1.0,"updated_at":2.0
            },"state":null}
        """.trimIndent()
        val message = assertIs<WatchRoomServerMessage.Room>(WatchRoomMessages.parse(text))
        assertEquals("guest", message.role)
        assertEquals("abc123", message.room.id)
        assertEquals(42, message.room.bangumiId)
        assertEquals(3.0, message.room.episode)
        assertEquals(2, message.room.members)
        assertEquals(null, message.state)
    }

    @Test
    fun parsesRoomSnapshotWithHostState() {
        val text = """
            {"type":"room","role":"host","room":{"id":"r1","name":"n","title":"t",
                "host_username":"u","bangumi_id":1,"episode":1,"file":0,"members":1,
                "host_connected":true,"created_at":0,"updated_at":0},
             "state":{"position":65.5,"duration":1420.0,"playing":true,"buffering":false,
                "playback_rate":1.25,"server_time":1000.0}}
        """.trimIndent()
        val message = assertIs<WatchRoomServerMessage.Room>(WatchRoomMessages.parse(text))
        assertEquals("host", message.role)
        val state = message.state
        assertEquals(65.5, state?.position)
        assertEquals(1420.0, state?.duration)
        assertEquals(true, state?.playing)
        assertEquals(false, state?.buffering)
        assertEquals(1.25, state?.playbackRate)
        assertEquals(1000.0, state?.serverTime)
    }

    @Test
    fun parsesStateBroadcastMembersClosedAndError() {
        val state = assertIs<WatchRoomServerMessage.PlaybackState>(
            WatchRoomMessages.parse("""{"type":"state","position":10,"duration":20,"playing":false,"buffering":true,"playback_rate":2,"server_time":5.0}"""),
        )
        assertEquals(10.0, state.state.position)
        assertTrue(state.state.buffering)

        val members = assertIs<WatchRoomServerMessage.Members>(
            WatchRoomMessages.parse("""{"type":"members","members":3}"""),
        )
        assertEquals(3, members.count)

        val closed = assertIs<WatchRoomServerMessage.Closed>(
            WatchRoomMessages.parse("""{"type":"room_closed","reason":"房主已结束房间"}"""),
        )
        assertEquals("房主已结束房间", closed.reason)

        val failure = assertIs<WatchRoomServerMessage.Failure>(
            WatchRoomMessages.parse("""{"type":"error","message":"房间不存在或已结束"}"""),
        )
        assertEquals("房间不存在或已结束", failure.message)

        assertIs<WatchRoomServerMessage.Pong>(WatchRoomMessages.parse("""{"type":"pong","server_time":1.0}"""))
    }

    @Test
    fun garbageFramesReturnNull() {
        assertNull(WatchRoomMessages.parse("not json"))
        assertNull(WatchRoomMessages.parse("""{"type":"unknown_kind"}"""))
        assertNull(WatchRoomMessages.parse("""{"type":"room","role":"guest"}"""))
        assertNull(WatchRoomMessages.parse("""{"type":"members","members":"two"}"""))
    }

    @Test
    fun encodedHostStateCarriesAllFields() {
        val encoded = WatchRoomMessages.encodeHostState(
            position = 12.5,
            duration = 100.0,
            playing = true,
            buffering = false,
            playbackRate = 1.5,
        )
        val parsed = assertIs<WatchRoomServerMessage.PlaybackState>(WatchRoomMessages.parse(encoded))
        assertEquals(12.5, parsed.state.position)
        assertEquals(100.0, parsed.state.duration)
        assertTrue(parsed.state.playing)
        assertFalse(parsed.state.buffering)
        assertEquals(1.5, parsed.state.playbackRate)
        // server_time 由服务端写入，客户端上报帧不包含该字段。
        assertNull(WatchRoomMessages.json.parseToJsonElement(encoded).let {
            (it as kotlinx.serialization.json.JsonObject)["server_time"]
        })
        assertEquals("{\"type\":\"ping\"}", WatchRoomMessages.encodePing())
    }
}
