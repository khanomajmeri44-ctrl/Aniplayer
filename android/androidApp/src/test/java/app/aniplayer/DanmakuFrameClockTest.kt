package app.aniplayer

import app.aniplayer.ui.playback.frameDeltaSeconds
import org.junit.Assert.assertEquals
import org.junit.Test

class DanmakuFrameClockTest {
    @Test
    fun sixtyAndOneTwentyHertzRemainSmoothAfterOneHourAndOneDay() {
        for (uptime in listOf(3_600_000_000_000L, 86_400_000_000_000L)) {
            assertEquals(0.016666667f, frameDeltaSeconds(uptime, uptime + 16_666_667L, 1f), 0.000000002f)
            assertEquals(0.008333334f, frameDeltaSeconds(uptime, uptime + 8_333_334L, 1f), 0.000000002f)
        }
    }

    @Test
    fun longUptimeFramesAdvanceAtSelectedPlaybackRate() {
        val previous = 86_400_000_000_000L
        assertEquals(0.025000002f, frameDeltaSeconds(previous, previous + 8_333_334L, 3f), 0.000000004f)
        assertEquals(0.004166667f, frameDeltaSeconds(previous, previous + 8_333_334L, 0.5f), 0.000000001f)
    }

    @Test
    fun firstFrameAfterPauseOrRateChangeOnlyEstablishesBaseline() {
        assertEquals(0f, frameDeltaSeconds(0L, 86_400_000_000_000L, 3f), 0f)
    }

    @Test
    fun repeatedOrOutOfOrderFrameNeverRewindsDanmaku() {
        assertEquals(0f, frameDeltaSeconds(100L, 100L, 1f), 0f)
        assertEquals(0f, frameDeltaSeconds(100L, 99L, 1f), 0f)
    }
}
