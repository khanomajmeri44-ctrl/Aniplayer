package app.aniplayer.shared.playback

import app.aniplayer.shared.model.DanmakuPayload
import app.aniplayer.shared.model.PlaybackRequest
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/** Request identity exists during initial video preparation; Error/Idle must cancel work. */
fun episodeRequest(state: PlaybackViewState): PlaybackRequest? = when (state) {
    is PlaybackViewState.Loading -> state.request
    is PlaybackViewState.Ready -> state.request
    else -> null
}

/** One episode owns its polling, manual refresh/match, retries and cancellation. */
class EpisodeDanmakuLoader(
    private val scope: CoroutineScope,
    private val fetch: suspend () -> DanmakuPayload,
    private val refresh: suspend () -> DanmakuPayload,
    private val choose: suspend (Long) -> DanmakuPayload,
) {
    private val mutablePayload = MutableStateFlow<DanmakuPayload?>(null)
    val payload = mutablePayload.asStateFlow()
    private var job: Job? = null
    private var enabled = false
    private var closed = false
    private var exhausted = false
    private var generation = 0L

    fun setEnabled(value: Boolean) {
        if (closed || enabled == value) return
        enabled = value
        ++generation
        job?.cancel()
        mutablePayload.value = null
        if (value) start()
    }

    /** A video reload may retry an exhausted request; a successful early load is retained. */
    fun retryAfterReady() {
        if (enabled && !closed && exhausted && mutablePayload.value?.state !in TERMINAL) start()
    }

    fun refresh(onResult: (Result<DanmakuPayload>) -> Unit) = start(refresh, onResult)
    fun choose(id: Long, onResult: (Result<DanmakuPayload>) -> Unit) = start({ choose(id) }, onResult)

    private fun start(action: (suspend () -> DanmakuPayload)? = null, onResult: ((Result<DanmakuPayload>) -> Unit)? = null) {
        if (closed || !enabled) return
        val expected = ++generation
        job?.cancel()
        exhausted = false
        job = scope.launch {
            if (action != null) {
                val result = attempt(action)
                if (!current(expected)) return@launch
                result.onSuccess { mutablePayload.value = it }
                onResult?.invoke(result)
                // A failed manual action must not abandon a pending match/comment download.
                if (result.isSuccess && result.getOrNull()?.state in TERMINAL) return@launch
                if (result.isFailure && mutablePayload.value?.state in TERMINAL) return@launch
            }
            var failures = 0
            repeat(30) { index ->
                val result = attempt(fetch)
                if (!current(expected)) return@launch
                val payload = result.getOrNull()
                if (payload != null) {
                    failures = 0
                    mutablePayload.value = payload
                    if (payload.state in TERMINAL) return@launch
                } else if (++failures >= 6) {
                    exhausted = true
                    return@launch
                }
                delay(if (index < 10) 2_000L else 4_000L)
            }
            exhausted = true
        }
    }

    private suspend fun attempt(action: suspend () -> DanmakuPayload): Result<DanmakuPayload> = try {
        Result.success(action())
    } catch (e: CancellationException) { throw e } catch (e: Throwable) { Result.failure(e) }

    private fun current(expected: Long) = expected == generation && enabled && !closed

    fun close() {
        closed = true
        ++generation
        job?.cancel()
    }

    private companion object { val TERMINAL = setOf("ready", "needs_selection", "unmatched", "disabled") }
}
