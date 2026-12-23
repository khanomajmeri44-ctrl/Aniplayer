package app.aniplayer.shared.network

import kotlinx.coroutines.*
import kotlinx.coroutines.test.*
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class PlaybackRequestCacheTest {
    @Test fun sameResourceSharesFetchWhileOtherResourcesProceed() = runTest {
        var calls = 0
        val cache = PlaybackRequestCache<String>(100, { currentTime })
        val gate = CompletableDeferred<Unit>()
        val first = async { cache.get("a") { calls++; gate.await(); "a" } }
        runCurrent()
        val duplicate = async { cache.get("a") { calls++; "duplicate" } }
        assertEquals("b", cache.get("b") { "b" })
        gate.complete(Unit)
        assertEquals("a", first.await()); assertEquals("a", duplicate.await()); assertEquals(1, calls)
    }
    @Test fun expiryAndBackwardsClockRefetchAndIdleCapacityIsBounded() = runTest {
        var time = 0L; var calls = 0
        val cache = PlaybackRequestCache<Int>(100, { time }, capacity = 2)
        suspend fun get(key: String) = cache.get(key) { ++calls }
        assertEquals(1, get("a")); time = 100; assertEquals(1, get("a"))
        time = 101; assertEquals(2, get("a")); time = 0; assertEquals(3, get("a"))
        get("b"); get("c"); assertEquals(6, get("a"))
    }
    @Test fun cancelledOwnerDoesNotLeaveDetachedWorkAndWaiterCanRetry() = runTest {
        val cache = PlaybackRequestCache<Int>(100, { currentTime }); var cancelled = false
        val first = async { cache.get("a") { try { awaitCancellation() } finally { cancelled = true } } }
        runCurrent()
        val next = async { cache.get("a") { 2 } }
        first.cancelAndJoin(); assertTrue(cancelled); assertEquals(2, next.await())
        assertFailsWith<IllegalStateException> { cache.get("b") { error("network") } }
        assertEquals(3, cache.get("b") { 3 })
    }
    @Test fun clearingSessionRejectsOldInflightValueAndWaiters() = runTest {
        val cache = PlaybackRequestCache<String>(100, { currentTime })
        val gate = CompletableDeferred<Unit>()
        val old = async { cache.get("a") { gate.await(); "old user" } }
        runCurrent()
        val waiter = async { cache.get("a") { "must not run" } }; runCurrent()
        cache.clear()
        assertEquals("new user", cache.get("a") { "new user" })
        gate.complete(Unit)
        assertFailsWith<CancellationException> { old.await() }
        assertFailsWith<CancellationException> { waiter.await() }
        assertEquals("new user", cache.get("a") { "stale" })
    }
}
