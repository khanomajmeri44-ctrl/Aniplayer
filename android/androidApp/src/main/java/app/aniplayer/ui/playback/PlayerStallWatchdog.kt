package app.aniplayer.ui.playback

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.shared.store.PlaybackStore
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive

/** Source-owned timer only; lease validation and recovery live in the coordinator.
 * Position samples do not reset the timer. Seek rebuild, source replacement,
 * successful rebuffer and leaving the player cancel this composition's work.
 */
@Composable
fun PlayerStallWatchdog(store: PlaybackStore, ready: PlaybackViewState.Ready?) {
    LaunchedEffect(store, ready?.source, ready?.buffering, ready?.rebuilding) {
        if (ready?.buffering != true || ready.rebuilding) return@LaunchedEffect
        while (isActive) {
            delay(8_000)
            store.recoverStalledPlayback()
        }
    }
}
