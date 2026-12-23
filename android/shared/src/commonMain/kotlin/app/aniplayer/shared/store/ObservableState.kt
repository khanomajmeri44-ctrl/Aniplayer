package app.aniplayer.shared.store

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

class StateSubscription internal constructor(private val job: Job) {
    fun cancel() = job.cancel()
}

class StateFlowObserver<T>(private val state: StateFlow<T>) : AutoCloseable {
    private val scope = MainScope()

    fun current(): T = state.value

    fun subscribe(observer: (T) -> Unit): StateSubscription =
        StateSubscription(scope.launch { state.collect(observer) })

    override fun close() = scope.cancel()
}

fun <T> StateFlow<T>.observe(scope: CoroutineScope, observer: (T) -> Unit): StateSubscription =
    StateSubscription(scope.launch { collect(observer) })
