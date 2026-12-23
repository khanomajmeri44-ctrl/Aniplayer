package app.aniplayer.shared.playback

import app.aniplayer.shared.model.*
import kotlinx.coroutines.*
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

/** Episode-scoped UI resources. The playback coordinator owns source/resume decisions. */
class EpisodeResourcesLoader(
    parent: CoroutineScope,
    private val metadata: suspend () -> VideoMeta,
    private val catalog: suspend () -> EpisodeCatalog,
    private val progress: suspend () -> WatchProgressPayload,
    private val subtitles: suspend () -> SubtitlesPayload,
    private val reloadSubtitles: suspend () -> SubtitlesPayload = subtitles,
) {
    data class Resources(
        val metadata: VideoMeta? = null,
        val catalog: EpisodeCatalog? = null,
        val progress: Map<String, WatchProgress> = emptyMap(),
        val subtitles: SubtitlesPayload? = null,
    )
    private val lifetime = SupervisorJob(parent.coroutineContext[Job])
    private val scope = CoroutineScope(parent.coroutineContext + lifetime)
    private val mutable = MutableStateFlow(Resources())
    val state = mutable.asStateFlow()
    private var started = false
    private var catalogJob: Job? = null
    private var subtitleJob: Job? = null
    private var catalogVersion = 0
    private var subtitleVersion = 0

    fun start() {
        if (started || !lifetime.isActive) return
        started = true
        refreshCatalog()
        loadSubtitles(subtitles, null)
        scope.launch { attempt {
            val fresh = metadata()
            ensureActive()
            mutable.update { it.copy(metadata = fresh) }
        } }
        scope.launch { attempt {
            val fresh = progress()
            ensureActive()
            mutable.update { it.copy(progress = fresh.mediaItems) }
        } }
    }

    fun refreshCatalog(onlyGrow: Boolean = false) {
        val version = ++catalogVersion
        catalogJob?.cancel()
        catalogJob = scope.launch { attempt {
            val fresh = catalog()
            ensureActive()
            if (version == catalogVersion) mutable.update {
                if (!onlyGrow || fresh.items.size >= (it.catalog?.items?.size ?: 0)) it.copy(catalog = fresh) else it
            }
        } }
    }
    fun refreshSubtitles(onResult: ((SubtitlesPayload?) -> Unit)? = null) {
        loadSubtitles(reloadSubtitles, onResult)
    }

    private fun loadSubtitles(load: suspend () -> SubtitlesPayload, onResult: ((SubtitlesPayload?) -> Unit)?) {
        val version = ++subtitleVersion
        subtitleJob?.cancel()
        subtitleJob = scope.launch {
            val fresh = try {
                load()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                null
            }
            ensureActive()
            if (version != subtitleVersion) return@launch
            if (fresh != null) mutable.update { it.copy(subtitles = fresh) }
            onResult?.invoke(fresh)
        }
    }
    fun close() { lifetime.cancel() }

    private suspend fun attempt(block: suspend () -> Unit) {
        try { block() } catch (cancelled: CancellationException) { throw cancelled } catch (_: Exception) { }
    }
}
