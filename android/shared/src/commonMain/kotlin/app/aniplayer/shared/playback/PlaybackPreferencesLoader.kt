package app.aniplayer.shared.playback

import app.aniplayer.shared.model.DanmakuFontEntry
import app.aniplayer.shared.model.PreferencesPayload
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

/** Page-owned bootstrap; UI edits and preference persistence belong to its Android adapter. */
class PlaybackPreferencesLoader(
    parent: CoroutineScope,
    private val hydrate: suspend ((PreferencesPayload) -> Unit) -> PreferencesPayload,
    private val fonts: suspend () -> List<DanmakuFontEntry>,
) {
    data class Resources(val preferences: PreferencesPayload? = null, val fonts: List<DanmakuFontEntry> = emptyList())
    private val lifetime = SupervisorJob(parent.coroutineContext[Job])
    private val scope = CoroutineScope(parent.coroutineContext + lifetime)
    private val mutable = MutableStateFlow(Resources())
    val state = mutable.asStateFlow()
    private var started = false
    fun start() {
        if (started || !lifetime.isActive) return
        started = true
        scope.launch {
            try {
                val fresh = hydrate { cached -> if (lifetime.isActive) mutable.update { it.copy(preferences = cached) } }
                ensureActive()
                mutable.update { it.copy(preferences = fresh) }
            } catch (cancelled: CancellationException) { throw cancelled } catch (_: Exception) { }
        }
        scope.launch {
            try {
                val fresh = fonts()
                ensureActive()
                mutable.update { it.copy(fonts = fresh) }
            } catch (cancelled: CancellationException) { throw cancelled } catch (_: Exception) { }
        }
    }
    fun close() { lifetime.cancel() }
}
