package app.aniplayer.shared.model

import kotlinx.serialization.Serializable

@Serializable
data class EpisodeExtras(val items: List<EpisodeExtra> = emptyList())

@Serializable
data class EpisodeExtra(
    val id: String,
    val name: String,
    val group: String,
    val album: String = "",
    val audio: Boolean = false,
    val duration: Double = 0.0,
    val size: Long = 0,
) {
    val featured: Boolean get() = group in setOf("OVA", "OAD", "SP")
}
