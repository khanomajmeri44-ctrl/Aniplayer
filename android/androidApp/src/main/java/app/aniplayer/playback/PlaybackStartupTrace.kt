package app.aniplayer.playback

/** Monotonic, source-scoped measurements. Logging never claims acceptance. */
class PlaybackStartupRecorder(private val clock: () -> Long, private val emit: (Map<String, Any>) -> Unit) {
    private var serial = 0L
    private var active: Session? = null
    fun begin(bangumiId: Int, episode: Double, file: Int): Session {
        val session = Session(++serial, clock(), bangumiId, episode, file)
        active = session
        session.mark("click")
        return session
    }
    fun end() { active = null }
    fun matching(bangumiId: Int, episode: Double, file: Int): Session? = active?.takeIf {
        it.bangumiId == bangumiId && it.episode == episode && it.file == file
    }
    fun current(): Session? = active

    inner class Session internal constructor(val id: Long, private val clickAt: Long, val bangumiId: Int, val episode: Double, val file: Int) {
        var currentSource: Source? = null
            private set
        private var prepareCount = 0
        fun mark(stage: String, details: Map<String, Any> = emptyMap()) {
            if (active !== this) return
            // The click is the anchor itself, not the later instant at which it is logged.
            // Keep subsequent measurements relative to that original monotonic timestamp.
            val elapsed = if (stage == "click") 0L else clock() - clickAt
            emit(details + mapOf("session" to id, "click_at_ms" to clickAt, "stage" to stage, "elapsed_ms" to elapsed,
                "bangumi_id" to bangumiId, "episode" to episode, "file" to file))
        }
        fun prepare(sourceStart: Double, resume: Double, hls: Boolean, subtitle: Boolean, origin: String = ""): Source {
            val source = Source(this, ++prepareCount)
            currentSource = source
            source.mark("prepare", mapOf("source_start" to sourceStart, "resume_seconds" to resume, "hls" to hls, "subtitle_expected" to subtitle, "origin" to origin))
            return source
        }
    }
    inner class Source internal constructor(private val session: Session, val prepareId: Int) {
        private val marked = mutableSetOf<String>()
        fun mark(stage: String, details: Map<String, Any> = emptyMap()) {
            if (session.currentSource !== this) return
            session.mark(stage, details + ("prepare_id" to prepareId))
        }
        fun once(stage: String, details: Map<String, Any> = emptyMap()) {
            if (session.currentSource === this && marked.add(stage)) mark(stage, details)
        }
    }
}

/** Debug-only evidence collection; no URLs, credentials, media filenames or server paths. */
object AndroidPlaybackTrace {
    fun begin(bangumiId: Int, episode: Double, file: Int) {
        if (app.aniplayer.BuildConfig.DEBUG) recorder.begin(bangumiId, episode, file)
    }
    val recorder = PlaybackStartupRecorder(android.os.SystemClock::elapsedRealtime) { event ->
        if (app.aniplayer.BuildConfig.DEBUG) {
            android.util.Log.i("AniStartup", org.json.JSONObject(event).toString())
        }
    }
}
