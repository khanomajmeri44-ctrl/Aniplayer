package app.aniplayer.shared.playback

import io.ktor.http.Url
import io.ktor.http.encodedPath

/** HTTP media conflicts are distinct from decoder and subtitle failures. */
fun isPlaybackSourceConflict(status: Int, resourceUrl: String?, errorMarker: String?): Boolean {
    if (errorMarker != null) {
        return errorMarker.equals("source-changed", ignoreCase = true) && (status == 409 || status <= 0)
    }
    return status == 409 && isVersionedPlaybackResource(resourceUrl)
}

fun isVersionedPlaybackResource(resourceUrl: String?): Boolean {
    if (resourceUrl == null) return false
    val url = runCatching { Url(resourceUrl) }.getOrNull() ?: return false
    val path = url.encodedPath
    return (path == "/api/video" && !url.parameters["source_version"].isNullOrBlank()) ||
        (path.startsWith("/api/transcode/hls/") && !url.parameters["generation"].isNullOrBlank())
}
