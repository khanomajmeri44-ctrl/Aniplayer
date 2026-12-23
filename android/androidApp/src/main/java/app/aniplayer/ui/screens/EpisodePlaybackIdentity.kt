package app.aniplayer.ui.screens

import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.WatchProgress

internal fun EpisodeMedia.matches(request: PlaybackRequest) =
    kind == request.episodeKind && episode == request.episode && file == request.file

internal fun EpisodeMedia.progressKey(owner: Int) =
    "$owner:${episode.compact}:$file" + if (kind == "sp") "::sp" else ""

internal fun episodeLabel(kind: String, number: Double) =
    if (kind == "sp") "SP ${number.compact}" else "第 ${number.compact} 集"

internal val EpisodeMedia.playbackLabel get() = episodeLabel(kind, displayNumber)

internal fun CatalogItem.progressLabel(progress: WatchProgress): String {
    val statuses = if (progress.episodeKind == "sp") specialEpisodeStatuses else episodeStatuses
    val number = statuses.firstOrNull { it.episode == progress.episode }?.displayNumber ?: progress.episode
    return episodeLabel(progress.episodeKind, number)
}

internal val EpisodeMedia.cardTitle: String
    get() {
        val title = name.trim()
        if (title.isEmpty() || title == playbackLabel) return playbackLabel
        val prefix = if (kind == "sp") playbackLabel else displayNumber.compact
        return "$prefix $title"
    }
