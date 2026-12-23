package app.aniplayer.shared.model

import kotlinx.serialization.Serializable

@Serializable
data class ReplacementTorrentFile(val path: String, val size: Long)

@Serializable
data class ReplacementTorrentManifest(
    val episode: Double,
    val token: String,
    val unavailable: Boolean = false,
    val files: List<ReplacementTorrentFile> = emptyList(),
)

@Serializable
data class ReplacementTorrentChoice(val episode: Double, val token: String, val path: String? = null)

/** A missing result means the preview still needs a selection or confirmation. */
fun replacementTorrentChoices(
    manifests: List<ReplacementTorrentManifest>,
    pathsByToken: Map<String, String>,
    allowUnavailable: Boolean,
): List<ReplacementTorrentChoice>? =
    manifests.map { manifest ->
        if (manifest.unavailable && !allowUnavailable) return null
        val path = if (!manifest.unavailable && manifest.files.size > 1) {
            pathsByToken[manifest.token]?.takeIf { path -> manifest.files.any { it.path == path } }
                ?: return null
        } else {
            null
        }
        ReplacementTorrentChoice(manifest.episode, manifest.token, path)
    }
