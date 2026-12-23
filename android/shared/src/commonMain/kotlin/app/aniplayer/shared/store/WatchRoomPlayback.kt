package app.aniplayer.shared.store

import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.model.WatchRoom
import app.aniplayer.shared.model.WatchRoomState
import app.aniplayer.shared.network.platformEpochMillis
import app.aniplayer.shared.playback.PlaybackViewState
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlin.math.abs

/** Android and iOS share the same connection-scoped playback controls. */
internal fun bindWatchRoomPlayback(
    roomStore: WatchRoomStore, playback: PlaybackStore, scope: CoroutineScope,
) {
    scope.launch {
        val follower = GuestPlaybackFollower()
        var lastTimeline: WatchRoomStore.GuestTimeline? = null
        var lastSource: PlaybackSource? = null
        var retargetedGeneration: Long? = null
        combine(roomStore.guestTimeline, playback.state, playback.foreground, ::Triple)
            .collect { (timeline, player, foreground) ->
                if (timeline == null) {
                    if (lastTimeline != null) {
                        follower.reset()
                        playback.restoreRoomPlaybackRate()
                        lastTimeline = null
                        lastSource = null
                        retargetedGeneration = null
                    }
                    return@collect
                }
                if (roomStore.guestTimeline.value !== timeline) return@collect
                val room = timeline.room
                val ready = player as? PlaybackViewState.Ready
                val request = when (player) {
                    PlaybackViewState.Idle -> null
                    is PlaybackViewState.Loading -> player.request
                    is PlaybackViewState.Error -> player.request
                    is PlaybackViewState.Ready -> player.request
                } ?: return@collect
                val now = platformEpochMillis() / 1000.0
                if (!room.matches(request)) {
                    val next = room.playbackRequest()
                    val initialPosition = timeline.host?.let { WatchRoomSync.expectedPosition(it, now) } ?: 0.0
                    retargetedGeneration = timeline.generation
                    playback.openRoomPlayback(player, next, initialPosition)
                    return@collect
                }
                if (player is PlaybackViewState.Loading) {
                    val host = timeline.host
                    if (host != null && retargetedGeneration != timeline.generation) {
                        val initialPosition = WatchRoomSync.expectedPosition(host, now)
                        if (initialPosition > 5.0) {
                            retargetedGeneration = timeline.generation
                            playback.retargetRoomLoading(player, initialPosition)
                        }
                    }
                    return@collect
                }
                if (ready == null) return@collect
                val host = timeline.host ?: return@collect
                if (lastTimeline === timeline && lastSource === ready.source && !host.buffering) return@collect
                if (!foreground) {
                    if (!host.playing || host.buffering) {
                        playback.applyRoomPlayback(ready, false, null, host.playbackRate.toFloat())
                    }
                    return@collect
                }
                if (lastTimeline?.generation != timeline.generation) follower.reset()
                val command = follower.follow(host, ready, now)
                if (roomStore.guestTimeline.value !== timeline) return@collect
                if (command != null) {
                    if (!playback.applyRoomPlayback(ready, command.playing, command.position, command.rate)) return@collect
                    roomStore.markGuestSynced()
                    lastTimeline = timeline
                    lastSource = ready.source
                } else if (!host.buffering) {
                    lastTimeline = timeline
                    lastSource = ready.source
                }
            }
    }

    scope.launch {
        roomStore.state.map { it.role == "host" && it.phase == WatchRoomPhase.SYNCED }
            .distinctUntilChanged().collectLatest { reporting ->
                if (!reporting) return@collectLatest
                while (isActive) {
                    val ready = playback.state.value as? PlaybackViewState.Ready
                    if (ready != null) {
                        val request = ready.request
                        roomStore.reportHostState(
                            WatchRoomStore.AttachedPlayback(request.bangumiId, request.episode, request.file, episodeKind = request.episodeKind),
                            ready.positionSeconds, ready.durationSeconds, ready.playing,
                            ready.buffering || ready.rebuilding, ready.playbackRate.toDouble(),
                        )
                    }
                    delay(400)
                }
            }
    }
}

private fun WatchRoom.matches(request: PlaybackRequest): Boolean =
    mediaKey == request.mediaKey

internal class GuestPlaybackFollower(
    private val corrector: GuestCorrector = GuestCorrector(driftThresholdSeconds = 3.0),
) {
    data class Command(val playing: Boolean, val position: Double?, val rate: Float)

    private var hostBufferingSince: Double? = null
    private var hostWasPlaying = false
    private var stabilizeUntil = Double.NEGATIVE_INFINITY
    private var lastAnchor: WatchRoomState? = null

    fun reset() {
        corrector.reset()
        hostBufferingSince = null
        hostWasPlaying = false
        stabilizeUntil = Double.NEGATIVE_INFINITY
        lastAnchor = null
    }

    /** Short host stalls can be absorbed by a healthy guest's existing buffer;
     * small playing drifts converge smoothly via playback rate instead of hard seeks. */
    fun follow(host: WatchRoomState, player: PlaybackViewState.Ready, now: Double): Command? {
        val target = WatchRoomSync.expectedPosition(host, now)
        val previous = lastAnchor
        val hostJump = previous != null &&
            abs(host.position - WatchRoomSync.expectedPosition(previous, host.serverTime)) > 4.0
        lastAnchor = host
        if (host.buffering) {
            stabilizeUntil = Double.NEGATIVE_INFINITY
            val since = hostBufferingSince ?: now.also { hostBufferingSince = it }
            if (hostWasPlaying && now - since < 1.2 && player.playing && !player.buffering &&
                player.bufferedSeconds - player.positionSeconds >= 2 && abs(target - player.positionSeconds) <= 2.5
            ) return null
            return Command(false, null, host.playbackRate.toFloat())
        }
        hostBufferingSince = null
        hostWasPlaying = host.playing
        val inStabilizeWindow = now < stabilizeUntil && !hostJump && host.playing
        val position = if (inStabilizeWindow) {
            null
        } else {
            corrector.shouldCorrect(
                host, player.positionSeconds, now, player.playing,
                player.buffering || player.rebuilding, player.bufferedSeconds,
            )
        }
        if (position != null) {
            stabilizeUntil = now + 2.5
        }
        val effectiveRate = if (!host.playing || position != null || player.buffering || player.rebuilding) {
            host.playbackRate.toFloat()
        } else {
            WatchRoomSync.softPlaybackRate(host.playbackRate, target - player.positionSeconds)
        }
        return Command(host.playing, position, effectiveRate)
    }
}
