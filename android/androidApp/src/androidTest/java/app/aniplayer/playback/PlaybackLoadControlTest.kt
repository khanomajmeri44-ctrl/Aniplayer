package app.aniplayer.playback

import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.LoadControl
import androidx.media3.exoplayer.analytics.PlayerId
import androidx.media3.exoplayer.source.MediaSource.MediaPeriodId
import androidx.media3.exoplayer.source.SinglePeriodTimeline
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test

/** Real Media3 loading decisions on device; not a production playback result. */
@OptIn(UnstableApi::class)
class PlaybackLoadControlTest {
    private val playerId = PlayerId.UNSET
    private val timeline = SinglePeriodTimeline(90_000_000L, true, false, false, null,
        MediaItem.fromUri("http://10.0.2.2:17930/local-loading-policy"))
    private lateinit var control: DefaultLoadControl

    @Before fun prepare() { control = createPlaybackLoadControl(); control.onPrepared(playerId) }
    @After fun release() { control.onReleased(playerId) }
    private fun parameters(bufferUs: Long, rebuffering: Boolean = false, speed: Float = 1f) = LoadControl.Parameters(
        playerId, timeline, MediaPeriodId(timeline.getUidOfPeriod(0)), 1_000_000L,
        bufferUs, speed, true, rebuffering, C.TIME_UNSET, C.TIME_UNSET,
    )

    @Test fun startAndSeekCanUseRemainderOfFirstSegment() {
        assertFalse(control.shouldStartPlayback(parameters(749_000)))
        assertTrue(control.shouldStartPlayback(parameters(750_000)))
        assertTrue("A 900ms remainder should not require a second HLS segment",
            control.shouldStartPlayback(parameters(900_000)))
    }
    @Test fun depletedBufferKeepsFiveSecondRecoveryProtection() {
        assertFalse(control.shouldStartPlayback(parameters(900_000, rebuffering = true)))
        assertFalse(control.shouldStartPlayback(parameters(4_999_000, rebuffering = true)))
        assertTrue(control.shouldStartPlayback(parameters(5_000_000, rebuffering = true)))
    }
    @Test fun fasterPlaybackStillNeedsEnoughWallTimeInBuffer() {
        assertFalse(control.shouldStartPlayback(parameters(1_400_000, speed = 2f)))
        assertTrue(control.shouldStartPlayback(parameters(1_500_000, speed = 2f)))
    }
    @Test fun startDoesNotReduceLoadingTargetOrSeekBackBuffer() {
        assertTrue(control.shouldContinueLoading(parameters(14_000_000)))
        assertFalse(control.shouldContinueLoading(parameters(60_000_000)))
        assertEquals(30_000_000L, control.getBackBufferDurationUs(playerId))
        assertTrue(control.retainBackBufferFromKeyframe(playerId))
    }
}
