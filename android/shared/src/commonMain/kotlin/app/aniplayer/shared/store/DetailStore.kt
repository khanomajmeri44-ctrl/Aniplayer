package app.aniplayer.shared.store

import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.SeriesEntry
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.model.WatchProgressSaved
import app.aniplayer.shared.model.WatchProgressUpdate
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.shared.repository.LibraryRepository
import app.aniplayer.shared.repository.PlaybackRepository
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

sealed interface DetailViewState {
    data object Idle : DetailViewState
    data object Loading : DetailViewState
    data class Content(
        val bangumiId: Int,
        val catalog: EpisodeCatalog,
        val selectedEpisode: EpisodeMedia? = null,
        val watchProgress: List<WatchProgress> = emptyList(),
        val historyReady: Boolean = true,
        val refreshError: String? = null,
    ) : DetailViewState
    data class Error(val message: String) : DetailViewState
}

class DetailStore(
    private val repository: LibraryRepository,
    private val scope: CoroutineScope,
    private val playbackRepository: PlaybackRepository? = null,
    private val cache: app.aniplayer.shared.cache.ResponseCache? = null,
) {
    private val mutableState = MutableStateFlow<DetailViewState>(DetailViewState.Idle)
    val state: StateFlow<DetailViewState> = mutableState.asStateFlow()
    private var loadJob: Job? = null
    private val session = MutableStateFlow(Any())

    /** The final save can finish after PlayerScreen has already returned to Detail.
     * Apply the actual server receipt (including stale-revision conflicts) to the
     * matching detail, without fetching the entire library on every heartbeat. */
    internal fun observingProgress(source: PlaybackRepository): PlaybackRepository =
        object : PlaybackRepository by source {
            override suspend fun saveProgress(update: WatchProgressUpdate): WatchProgressSaved {
                val owner = session.value
                val response = source.saveProgress(update)
                if (!response.ok) return response
                // Older servers only included the kind in the PUT request.
                val item = response.item.copy(episodeKind = update.episodeKind)
                if (item.bangumiId != update.bangumiId || item.episode != update.episode || item.file != update.file) return response
                mutableState.update { current ->
                    if (owner !== session.value || current !is DetailViewState.Content || current.bangumiId != item.bangumiId) current
                    else current.copy(watchProgress = current.watchProgress.withReceipt(item))
                }
                return response
            }
        }

    fun load(bangumiId: Int) {
        loadJob?.cancel()
        loadJob = scope.launch {
            val previous = (mutableState.value as? DetailViewState.Content)?.takeIf { it.bangumiId == bangumiId }
            // 先即时补水上次缓存的剧集与进度，再请求网络刷新。
            val hydratedCatalog = if (previous == null) cache?.get("episodes:$bangumiId:v1", app.aniplayer.shared.model.EpisodeCatalog.serializer()) else null
            val hydratedProgress = if (previous == null) cache?.get("progress:v1", app.aniplayer.shared.model.WatchProgressPayload.serializer()) else null
            val knownProgress = previous?.watchProgress ?: hydratedProgress?.value?.mediaItems?.values
                ?.filter { it.bangumiId == bangumiId }.orEmpty()
            val historyReady = playbackRepository == null || previous?.historyReady == true || hydratedProgress != null
            if (hydratedCatalog != null) {
                mutableState.value = DetailViewState.Content(
                    bangumiId = bangumiId,
                    catalog = hydratedCatalog.value,
                    watchProgress = knownProgress,
                    historyReady = historyReady,
                )
            } else if (previous == null) {
                mutableState.value = DetailViewState.Loading
            } else {
                mutableState.value = previous.copy(refreshError = null)
            }
            try {
                coroutineScope {
                    val progress = async {
                        try {
                            playbackRepository?.progress()?.also {
                                ensureActive()
                                cache?.put("progress:v1", it)
                            }
                                ?.mediaItems?.values?.filter { it.bangumiId == bangumiId } ?: knownProgress
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (_: Throwable) {
                            knownProgress
                        }
                    }
                    val catalog = repository.episodes(bangumiId)
                    ensureActive()
                    cache?.put("episodes:$bangumiId:v1", catalog)
                    // History is secondary: render usable episodes immediately, while it is still in flight.
                    mutableState.update { current ->
                        val active = (current as? DetailViewState.Content)?.takeIf { it.bangumiId == bangumiId }
                        DetailViewState.Content(
                            bangumiId, catalog, active?.selectedEpisode, active?.watchProgress ?: knownProgress, historyReady,
                        )
                    }
                    val freshProgress = progress.await()
                    ensureActive()
                    mutableState.update { current ->
                        if (current is DetailViewState.Content && current.bangumiId == bangumiId)
                            current.copy(
                                // A GET started before a PUT may complete after it. Preserve
                                // only updates since this load, not removed historical entries.
                                watchProgress = current.watchProgress.filterNot { it in knownProgress }
                                    .fold(freshProgress) { rows, saved -> rows.withReceipt(saved) },
                                historyReady = true,
                            )
                        else current
                    }
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Throwable) {
                ensureActive()
                // 已有水合内容时刷新失败保留旧列表，不用错误页顶掉可用数据。
                val current = mutableState.value
                if (current is DetailViewState.Content && current.bangumiId == bangumiId) {
                    mutableState.value = current.copy(refreshError = error.userFacingMessage())
                } else {
                    mutableState.value = DetailViewState.Error(error.userFacingMessage())
                }
            }
        }
    }

    fun selectInstallment(entry: SeriesEntry) = load(entry.id)

    fun selectEpisode(episode: EpisodeMedia) {
        mutableState.update { current ->
            if (current is DetailViewState.Content) current.copy(selectedEpisode = episode) else current
        }
    }

    fun clear() {
        session.value = Any()
        loadJob?.cancel()
        mutableState.value = DetailViewState.Idle
    }
}

private fun List<WatchProgress>.withReceipt(item: WatchProgress): List<WatchProgress> {
    fun matches(row: WatchProgress) = row.bangumiId == item.bangumiId && row.episodeKind == item.episodeKind &&
        row.episode == item.episode && row.file == item.file
    if (any { matches(it) && it.updatedAt > item.updatedAt }) return this
    return filterNot(::matches) + item
}
