package app.aniplayer.ui.playback

import androidx.compose.runtime.Composable
import androidx.compose.runtime.State
import androidx.compose.runtime.remember
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.aniplayer.shared.playback.PlaybackViewState
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map

/** Only leaf consumers may read the timeline; these placeholders keep the screen stable. */
internal fun PlaybackViewState.forPlayerScreen(): PlaybackViewState = when (this) {
    is PlaybackViewState.Ready -> copy(positionSeconds = 0.0, durationSeconds = 0.0, bufferedSeconds = 0.0)
    else -> this
}

/** The reload skeleton may reuse the last frame only while staying in the same title. */
internal fun frozenFrameSource(
    previous: PlaybackViewState.Ready?,
    loading: PlaybackViewState.Loading,
): PlaybackViewState.Ready? = previous?.takeIf { it.request.bangumiId == loading.request.bangumiId }

@Composable
internal fun rememberPlayerScreenState(playbackState: StateFlow<PlaybackViewState>): State<PlaybackViewState> {
    val screenState = remember(playbackState) { playbackState.map { it.forPlayerScreen() }.distinctUntilChanged() }
    val initial = remember(playbackState) { playbackState.value.forPlayerScreen() }
    return screenState.collectAsStateWithLifecycle(initialValue = initial)
}

internal data class PlaybackTimeline(
    val positionSeconds: Double,
    val durationSeconds: Double,
    val bufferedSeconds: Double,
    val session: Pair<app.aniplayer.shared.model.PlaybackRequest, app.aniplayer.shared.model.PlaybackSource>,
)

internal fun PlaybackViewState.timelineSnapshot(): PlaybackTimeline? =
    (this as? PlaybackViewState.Ready)?.let {
        PlaybackTimeline(it.positionSeconds, it.durationSeconds, it.bufferedSeconds, it.request to it.source)
    }

@Composable
internal fun rememberPlaybackTimeline(playbackState: StateFlow<PlaybackViewState>): State<PlaybackTimeline?> {
    val timeline = remember(playbackState) { playbackState.map { it.timelineSnapshot() }.distinctUntilChanged() }
    val initial = remember(playbackState) { playbackState.value.timelineSnapshot() }
    return timeline.collectAsStateWithLifecycle(initialValue = initial)
}

@Composable
internal fun rememberPlaybackPosition(playbackState: StateFlow<PlaybackViewState>): State<Double?> {
    val position = remember(playbackState) {
        playbackState.map { (it as? PlaybackViewState.Ready)?.positionSeconds }.distinctUntilChanged()
    }
    val initial = remember(playbackState) { (playbackState.value as? PlaybackViewState.Ready)?.positionSeconds }
    return position.collectAsStateWithLifecycle(initialValue = initial)
}

/** Subtract in the clock's integer domain before converting the short frame interval. */
internal fun frameDeltaSeconds(previousNanos: Long, nowNanos: Long, playbackRate: Float): Float =
    if (previousNanos == 0L || nowNanos <= previousNanos) 0f
    else ((nowNanos - previousNanos).toDouble() * playbackRate / 1e9).toFloat()
