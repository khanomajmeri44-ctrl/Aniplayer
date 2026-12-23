package app.aniplayer.shared.store

import app.aniplayer.shared.network.AniPlayerApi
import app.aniplayer.shared.network.InMemorySecureCookieStore
import io.ktor.client.HttpClient
import io.ktor.client.engine.mock.MockEngine
import io.ktor.client.plugins.websocket.WebSockets
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.util.Base64
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout

/** Exercise the same Ktor socket, readers and cleanup as the app, with a loopback peer. */
class WatchRoomLifecycleTest {
    private fun ServerSocket.connect(): Socket {
        val socket = accept()
        socket.soTimeout = 4000
        val reader = socket.getInputStream().bufferedReader()
        val key = generateSequence { reader.readLine() }.takeWhile(String::isNotEmpty).toList()
            .first { it.startsWith("Sec-WebSocket-Key:", ignoreCase = true) }.substringAfter(':').trim()
        val accept = MessageDigest.getInstance("SHA-1").digest((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").toByteArray())
        socket.getOutputStream().write((
            "HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n" +
                "Sec-WebSocket-Accept: ${Base64.getEncoder().encodeToString(accept)}\r\n\r\n"
            ).toByteArray())
        return socket
    }

    private fun Socket.frame(body: String) {
        val bytes = body.toByteArray()
        require(bytes.size < 126)
        getOutputStream().write(byteArrayOf(0x81.toByte(), bytes.size.toByte()) + bytes)
    }

    private fun terminated(policy: Boolean) = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")).use { listener ->
            listener.soTimeout = 5000
            val api = AniPlayerApi("http://127.0.0.1:${listener.localPort}", InMemorySecureCookieStore())
            try {
                val store = WatchRoomStore(api, scope)
                withTimeout(12000) {
                    for (role in listOf("guest", "host")) {
                        val event = async(start = CoroutineStart.UNDISPATCHED) { store.events.first() }
                        store.join("session")
                        listener.connect().use { peer ->
                            peer.frame("""{"type":"room","role":"$role","room":{"id":"session","name":"Old","members":3}}""")
                            val active = store.state.first { it.phase == WatchRoomPhase.SYNCED }
                            assertEquals(role, active.role)
                            assertEquals(3, active.members)
                            assertNotNull(active.room)
                            if (role == "guest") store.guestTimeline.first { it != null }
                            if (policy) {
                                peer.frame("""{"type":"error","message":"denied"}""")
                                peer.getOutputStream().write(byteArrayOf(0x88.toByte(), 2, 3, 0xF0.toByte())) // 1008, policy violation
                            } else {
                                peer.frame("""{"type":"room_closed","reason":"ended"}""")
                            }
                            val closed = store.state.first { it.phase == WatchRoomPhase.CLOSED }
                            val reason = if (policy) "denied" else "ended"
                            assertEquals(WatchRoomViewState(phase = WatchRoomPhase.CLOSED, notice = reason), closed)
                            assertNull(store.guestTimeline.value)
                            assertEquals<WatchRoomEvent>(
                                if (policy) WatchRoomEvent.Failure(reason) else WatchRoomEvent.RoomClosed(reason),
                                event.await(),
                            )
                        }
                    }
                }
            } finally {
                scope.cancel()
                api.close()
            }
        }
    }

    @Test
    fun reconnectLimitClearsIdentityWithoutDiscardingTransientMembership() = runTest {
        val api = AniPlayerApi(
            "http://127.0.0.1",
            InMemorySecureCookieStore(),
            httpClientFactory = { _, _ -> HttpClient(MockEngine { error("offline") }) { install(WebSockets) } },
        )
        try {
            val store = WatchRoomStore(api, backgroundScope)
            store.join("unavailable")
            assertEquals("unavailable", store.state.first { it.phase == WatchRoomPhase.RECONNECTING }.roomId)
            val event = store.events.first() as WatchRoomEvent.Failure
            assertEquals(WatchRoomViewState(phase = WatchRoomPhase.CLOSED, notice = event.message), store.state.value)
            assertNull(store.guestTimeline.value)
        } finally {
            api.close()
        }
    }

    @Test fun hostCloseReleasesMembershipAndAllowsRejoin() = terminated(policy = false)
    @Test fun policyCloseReleasesMembershipAndAllowsRejoin() = terminated(policy = true)
}
