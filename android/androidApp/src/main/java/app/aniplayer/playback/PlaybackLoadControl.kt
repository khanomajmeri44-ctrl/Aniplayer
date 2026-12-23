package app.aniplayer.playback

import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.DefaultLoadControl

/** Startup and recovery have separate budgets; keep loading beyond the start threshold. */
@OptIn(UnstableApi::class)
internal fun createPlaybackLoadControl(): DefaultLoadControl = DefaultLoadControl.Builder()
    .setBufferDurationsMs(
        /* minBufferMs = */ 15_000,
        /* maxBufferMs = */ 60_000,
        /* bufferForPlaybackMs = */ 750,
        /* bufferForPlaybackAfterRebufferMs = */ 5_000,
    )
    .setBackBuffer(/* backBufferDurationMs = */ 30_000, /* retainBackBufferFromKeyframe = */ true)
    .setPrioritizeTimeOverSizeThresholds(true)
    .build()
