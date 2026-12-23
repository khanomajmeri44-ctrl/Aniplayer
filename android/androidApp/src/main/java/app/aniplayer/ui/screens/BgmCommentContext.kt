package app.aniplayer.ui.screens

/** Provider identity is deliberately independent of the displayed episode number. */
internal data class BgmEpisodeIdentity(
    val bangumiId: Int,
    val subjectId: Int?,
    val episode: Double,
    val originalName: String? = null,
    val name: String? = null,
    val episodeKind: String = "tv",
)

internal data class BgmCommentToken(val identity: BgmEpisodeIdentity, val generation: Long)

/** The current comment action state, extracted so asynchronous identity rules are testable. */
internal data class BgmCommentContext(
    val identity: BgmEpisodeIdentity,
    val generation: Long = 0,
    val epId: Int = 0,
    val draft: String = "",
    val replyTo: BgmComment? = null,
    val pendingDelete: BgmComment? = null,
) {
    val token: BgmCommentToken get() = BgmCommentToken(identity, generation)

    fun forEpisode(next: BgmEpisodeIdentity): BgmCommentContext =
        if (identity == next) this else BgmCommentContext(next, generation = generation + 1)

    fun accepts(request: BgmCommentToken): Boolean = token == request

    fun resolve(request: BgmCommentToken, target: Int): BgmCommentContext =
        if (accepts(request)) copy(epId = target) else this

    fun completePost(request: BgmCommentToken): BgmCommentContext =
        if (accepts(request)) copy(draft = "", replyTo = null) else this
}
