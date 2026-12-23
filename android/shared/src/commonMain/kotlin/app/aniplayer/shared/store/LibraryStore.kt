package app.aniplayer.shared.store

import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.shared.repository.LibraryRepository
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

sealed interface LibraryViewState {
    data object Idle : LibraryViewState
    data object Loading : LibraryViewState
    data class Content(val items: List<CatalogItem>, val refreshing: Boolean = false, val refreshError: String? = null) : LibraryViewState
    data object Empty : LibraryViewState
    data class Error(val message: String) : LibraryViewState
}

class LibraryStore(
    private val repository: LibraryRepository,
    private val scope: CoroutineScope,
    private val cache: app.aniplayer.shared.cache.ResponseCache? = null,
) {
    private val mutableState = MutableStateFlow<LibraryViewState>(LibraryViewState.Idle)
    val state: StateFlow<LibraryViewState> = mutableState.asStateFlow()
    private var loadJob: Job? = null

    fun refresh(force: Boolean = false) {
        loadJob?.cancel()
        loadJob = scope.launch {
            val previous = (mutableState.value as? LibraryViewState.Content)?.items
            // 冷启动先即时补水缓存内容，再后台刷新（stale-while-revalidate）。
            val hydrated = if (!force && previous == null) cache?.get("catalog:v1", app.aniplayer.shared.model.CatalogPayload.serializer()) else null
            mutableState.value = when {
                hydrated != null -> LibraryViewState.Content(hydrated.value.items, refreshing = true)
                previous != null -> LibraryViewState.Content(previous, true)
                else -> LibraryViewState.Loading
            }
            try {
                val payload = repository.catalog(force)
                ensureActive()
                if (payload.items.isNotEmpty()) cache?.put("catalog:v1", payload)
                mutableState.value = if (payload.items.isEmpty()) LibraryViewState.Empty else LibraryViewState.Content(payload.items)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Throwable) {
                ensureActive()
                mutableState.value = previous?.let { LibraryViewState.Content(it, refreshError = error.userFacingMessage()) }
                    ?: hydrated?.let { LibraryViewState.Content(it.value.items, refreshError = error.userFacingMessage()) }
                    ?: LibraryViewState.Error(error.userFacingMessage())
            }
        }
    }

    fun clear() {
        loadJob?.cancel()
        mutableState.value = LibraryViewState.Idle
    }
}
