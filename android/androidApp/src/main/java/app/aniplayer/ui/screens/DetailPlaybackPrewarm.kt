package app.aniplayer.ui.screens

import app.aniplayer.shared.model.PlaybackMediaKey
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberUpdatedState
import app.aniplayer.shared.store.DetailViewState

internal fun detailPrewarmTarget(content: DetailViewState.Content?): PlaybackMediaKey? =
    content?.takeIf { it.historyReady }?.let { value ->
        installmentResumeTarget(value.catalog.items, value.watchProgress)
            ?.takeIf { it.playable }
            ?.let { PlaybackMediaKey(value.bangumiId, it.episode, it.file, it.kind) }
    }

/** Resource ownership follows the detail target; progress refreshes keep the same job. */
@Composable
internal fun DetailPlaybackPrewarm(
    content: DetailViewState.Content?,
    prewarm: suspend (PlaybackMediaKey) -> Unit,
) {
    val target = detailPrewarmTarget(content)
    val currentPrewarm by rememberUpdatedState(prewarm)
    LaunchedEffect(target) { target?.let { currentPrewarm(it) } }
}
