package app.aniplayer.shared.playback

import app.aniplayer.shared.model.VideoFile

/** Optional platform path. Null leaves the ordinary server-compatible route available. */
interface ClientTranscodePlatform {
    suspend fun openClientTranscode(
        sourceUrl: String,
        file: VideoFile,
        durationSeconds: Double,
        resumeSeconds: Double,
    ): ClientTranscodeAsset?
}

class ClientTranscodeAsset(val url: String, val close: () -> Unit)
