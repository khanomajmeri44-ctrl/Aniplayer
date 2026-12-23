package app.aniplayer.shared.playback

import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.VideoAudioTrack
import app.aniplayer.shared.model.VideoFile

class PlaybackAudioOptions internal constructor(
    internal val source: AudioTrackSource? = null,
    val tracks: List<VideoAudioTrack> = emptyList(),
    val selectedStreamIndex: Int? = null,
) {
    val canSelect: Boolean get() = tracks.size > 1 || selectedStreamIndex != null
}

internal data class AudioTrackSource(
    val bangumiId: Int,
    val episode: Double,
    val sourceId: String?,
    val fileIndex: Int?,
    val episodeKind: String,
)

internal class AudioTrackPreference(
    private val source: AudioTrackSource,
    private val track: VideoAudioTrack,
    selectedFrom: List<VideoAudioTrack>,
) {
    private val identity = track.identity().takeIf { candidate ->
        (candidate.first.isNotEmpty() || candidate.second.isNotEmpty()) &&
            selectedFrom.count { it.identity() == candidate } == 1
    }

    fun resolve(target: AudioTrackSource, tracks: List<VideoAudioTrack>): Int? {
        if (source.bangumiId != target.bangumiId || source.episode != target.episode || source.episodeKind != target.episodeKind) return null
        if (source == target && tracks.any { it == track }) return track.streamIndex
        val key = identity ?: return null
        return tracks.singleOrNull { it.identity() == key }?.streamIndex
    }
}

internal fun playbackAudioOptions(
    request: PlaybackRequest,
    file: VideoFile,
    preference: AudioTrackPreference?,
): PlaybackAudioOptions {
    val sourceId = file.sourceId.ifBlank { null }
    val target = AudioTrackSource(request.bangumiId, request.episode, sourceId, request.file.takeIf { sourceId == null }, request.episodeKind)
    return PlaybackAudioOptions(target, file.audioTracks, preference?.resolve(target, file.audioTracks))
}

private val LANGUAGE_ALIASES = mapOf(
    "jpn" to "ja", "eng" to "en", "chi" to "zh", "zho" to "zh", "kor" to "ko",
    "fre" to "fr", "fra" to "fr", "ger" to "de", "deu" to "de",
    "spa" to "es", "por" to "pt", "rus" to "ru",
)

private fun VideoAudioTrack.identity(): Pair<String, String> {
    val normalized = language.trim().lowercase().takeUnless { it == "und" }.orEmpty()
    return (LANGUAGE_ALIASES[normalized] ?: normalized) to title.trim().lowercase()
}
