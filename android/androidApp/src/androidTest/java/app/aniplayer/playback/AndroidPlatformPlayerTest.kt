package app.aniplayer.playback

import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.shared.model.PlaybackSource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import okhttp3.CookieJar
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AndroidPlatformPlayerTest {
    @Test
    fun commandsFromBackgroundThreadAreAcceptedAndMarshaledToMain() = runBlocking {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val events = mutableListOf<String>()
        val player = AndroidPlatformPlayer(context, CookieJar.NO_COOKIES)
        player.setEventListener { event -> synchronized(events) { events += event::class.simpleName.orEmpty() } }

        val source = PlaybackSource(
            url = "http://127.0.0.1:9/unreachable.mp4",
            sourceStartSeconds = 0.0,
            durationSeconds = 600.0,
            isHls = false,
        )
        withContext(Dispatchers.Default) {
            // Before looper confinement these calls threw
            // IllegalStateException("Player is accessed on the wrong thread").
            player.prepare(source, resumePositionSeconds = 5.0)
            player.play()
            player.seekTo(30.0)
            player.setVolume(0.5f)
            player.setMuted(true)
            player.pause()
        }

        withTimeout(10_000) {
            while (synchronized(events) { events.isEmpty() }) {
                withContext(Dispatchers.Default) { Thread.sleep(50) }
            }
        }
        synchronized(events) {
            assertTrue("expected position events, got $events", events.contains("Position"))
        }
        assertTrue(player.currentPlayer() != null)

        withContext(Dispatchers.Default) { player.release() }
        withTimeout(10_000) {
            while (player.currentPlayer() != null) {
                withContext(Dispatchers.Default) { Thread.sleep(50) }
            }
        }
        assertEquals(null, player.currentPlayer())
        player.destroy()
    }
}
