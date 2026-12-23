package app.aniplayer.ui.playback

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.DanmakuMatchRequest
import app.aniplayer.shared.model.DanmakuRefreshRequest
import app.aniplayer.shared.playback.EpisodeDanmakuLoader
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.shared.playback.episodeRequest

/** Stable across Loading -> Ready and same-episode reopens; replaced on episode change/error/exit. */
@Composable
fun rememberEpisodeDanmaku(client: AniPlayerClient, state: PlaybackViewState, enabled: Boolean): EpisodeDanmakuLoader {
    val request = episodeRequest(state)
    val scope = rememberCoroutineScope()
    val loader = remember(client, request?.mediaKey) {
        EpisodeDanmakuLoader(scope,
            fetch = { requireNotNull(request); client.services.danmaku(request.bangumiId, request.episode, request.file, request.episodeKind) },
            refresh = { requireNotNull(request); client.services.refreshDanmaku(DanmakuRefreshRequest(request.bangumiId, request.episode, request.file, request.episodeKind)) },
            choose = { id -> requireNotNull(request); client.services.chooseDanmaku(DanmakuMatchRequest(request.bangumiId, request.episode, request.file, id, request.episodeKind)) },
        )
    }
    DisposableEffect(loader) { onDispose { loader.close() } }
    LaunchedEffect(loader, enabled, request != null) { loader.setEnabled(enabled && request != null) }
    LaunchedEffect(loader, state is PlaybackViewState.Ready) {
        if (state is PlaybackViewState.Ready) loader.retryAfterReady()
    }
    return loader
}
