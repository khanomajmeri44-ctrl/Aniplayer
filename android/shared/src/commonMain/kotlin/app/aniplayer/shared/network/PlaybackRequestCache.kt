package app.aniplayer.shared.network

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

/** Single-flight per resource: a previous episode cannot delay the current one.
 * Fetches stay owned by their callers; cancellation never leaves a detached job.
 * Only idle entries are evicted, so concurrent waiters keep the same key lock.
 */
internal class PlaybackRequestCache<T : Any>(
    private val ttlMillis: Long,
    private val clock: () -> Long,
    private val capacity: Int = 8,
) {
    private class Entry<T>(val generation: Long) {
        val mutex = Mutex()
        var invalidated = false
        var users = 0
        var at = 0L
        var value: T? = null
    }
    private val index = Mutex()
    private val entries = linkedMapOf<String, Entry<T>>()
    private var generation = 0L

    suspend fun get(key: String, fetch: suspend () -> T): T {
        val entry = index.withLock {
            (entries.remove(key) ?: Entry<T>(generation)).also {
                entries[key] = it
                it.users++
            }
        }
        try {
            return entry.mutex.withLock {
                val cached = index.withLock {
                    checkCurrent(entry)
                    entry.value?.takeIf { clock() - entry.at in 0..ttlMillis }
                }
                cached ?: fetch().also { value ->
                    index.withLock {
                        checkCurrent(entry)
                        entry.value = value
                        entry.at = clock()
                    }
                }
            }
        } finally {
            withContext(NonCancellable) {
                index.withLock {
                    entry.users--
                    while (entries.size > capacity) {
                        val idle = entries.entries.firstOrNull { it.value.users == 0 } ?: break
                        entries.remove(idle.key)
                    }
                }
            }
        }
    }

    suspend fun invalidate(key: String) = index.withLock {
        entries.remove(key)?.invalidated = true
    }

    suspend fun clear() = index.withLock {
        generation++
        entries.clear()
    }

    private fun checkCurrent(entry: Entry<T>) {
        if (entry.invalidated || entry.generation != generation) throw CancellationException("Playback cache session changed")
    }
}
