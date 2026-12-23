package app.aniplayer.shared.playback

/** Only AniPlayer's VTT endpoint uses the local HLS clock; external subtitles are untouched. */
fun subtitleUrlForSource(url: String, sourceStartSeconds: Double, trustedEndpoint: String? = null): String {
    val fragment = url.substringAfter('#', "")
    val withoutFragment = url.substringBefore('#')
    val path = withoutFragment.substringBefore('?')
    if (path != "/api/subtitles/vtt" && path != "api/subtitles/vtt" && path != trustedEndpoint) return url
    val millis = kotlin.math.round(sourceStartSeconds.coerceAtLeast(0.0) * 1000).toLong()
    val value = "${millis / 1000}.${(millis % 1000).toString().padStart(3, '0')}"
    val query = withoutFragment.substringAfter('?', "").split('&')
        .filter { it.isNotEmpty() && it.substringBefore('=') != "source_start" }
        .plus("source_start=$value").joinToString("&")
    return "$path?$query" + if (fragment.isNotEmpty()) "#$fragment" else ""
}
