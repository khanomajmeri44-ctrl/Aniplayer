package app.aniplayer.playback

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class LocalTranscodePaceTest {
    @Test fun appliesPlaybackRateAndBufferToSustainedLag() {
        val pace = LocalTranscodePace()
        assertFalse(pace.observe(6_000, 4_000, 3_000, 2f))
        assertFalse(pace.observe(6_000, 4_000, 11_000, 2f))
        assertTrue(pace.observe(6_000, 4_000, 3_000, 2f))
    }

    @Test fun recoveryBreaksTheSlowRun() {
        val pace = LocalTranscodePace()
        assertFalse(pace.observe(6_000, 7_200, 2_000, 1f))
        assertFalse(pace.observe(6_000, 3_000, 2_000, 1f))
        assertFalse(pace.observe(6_000, 7_200, 2_000, 1f))
        assertTrue(pace.observe(6_000, 7_200, 2_000, 1f))
    }
}
