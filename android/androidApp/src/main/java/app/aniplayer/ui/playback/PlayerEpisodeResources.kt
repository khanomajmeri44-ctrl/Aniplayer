package app.aniplayer.ui.playback

import androidx.compose.runtime.*
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.playback.EpisodeResourcesLoader
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.shared.playback.episodeRequest

/** Starts at Loading; preserves one owner across Ready and same-episode source changes. */
@Composable
fun rememberPlayerEpisodeResources(client: AniPlayerClient, state: PlaybackViewState): EpisodeResourcesLoader {
    val request = episodeRequest(state)
    val scope = rememberCoroutineScope()
    val loader = remember(client, request?.mediaKey) {
        EpisodeResourcesLoader(scope,
            metadata = { requireNotNull(request); client.services.videoMeta(request.bangumiId, request.episode, request.file, request.episodeKind) },
            catalog = { client.services.episodes(requireNotNull(request).bangumiId) },
            progress = { client.services.watchProgress() },
            subtitles = { requireNotNull(request); client.services.subtitles(request.bangumiId, request.episode, request.file, request.episodeKind) },
            reloadSubtitles = {
                requireNotNull(request)
                client.services.subtitles(request.bangumiId, request.episode, request.file, request.episodeKind, refresh = true)
            },
        )
    }
    DisposableEffect(loader) { onDispose { loader.close() } }
    LaunchedEffect(loader, request != null) { if (request != null) loader.start() }
    return loader
}
