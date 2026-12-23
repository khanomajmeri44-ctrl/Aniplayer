package app.aniplayer.shared.store

import app.aniplayer.shared.model.CreateWatchRoomRequest
import app.aniplayer.shared.model.MoveWatchRoomRequest
import app.aniplayer.shared.model.PlaybackMediaKey
import app.aniplayer.shared.model.WatchRoom
import app.aniplayer.shared.model.WatchRoomState
import app.aniplayer.shared.network.AniPlayerApi
import app.aniplayer.shared.network.WatchRoomMessages
import app.aniplayer.shared.network.WatchRoomServerMessage
import app.aniplayer.shared.network.platformEpochMillis
import io.ktor.websocket.CloseReason
import io.ktor.websocket.DefaultWebSocketSession
import io.ktor.websocket.Frame
import io.ktor.websocket.readText
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancel
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.SendChannel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.concurrent.Volatile
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

// ---- 纯同步策略（可单测） ----

object WatchRoomSync {
    /** 房间期望的绝对媒体位置：暂停/缓冲时冻结，播放时按 server_time 外推。 */
    fun expectedPosition(state: WatchRoomState, nowSeconds: Double): Double {
        val raw = if (!state.playing || state.buffering) {
            state.position
        } else {
            state.position + max(0.0, nowSeconds - state.serverTime) * state.playbackRate
        }
        return raw.coerceAtLeast(0.0)
    }

    /** 平滑倍速追赶：小漂移（0.15s–3.5s）用微调倍速无感收敛，避免反复硬 seek 卡顿。 */
    fun softPlaybackRate(hostRate: Double, driftSeconds: Double): Float {
        val safeHost = if (hostRate.isFinite() && hostRate > 0.0) hostRate else 1.0
        if (!driftSeconds.isFinite() || abs(driftSeconds) < 0.15 || abs(driftSeconds) > 3.5) {
            return safeHost.toFloat()
        }
        val factor = (1.0 + driftSeconds * 0.05).coerceIn(0.92, 1.10)
        return (safeHost * factor).toFloat()
    }
}

/**
 * 宾客端漂移修正决策：漂移超过阈值才打断播放；小漂移受重试间隔抑制；
 * 房主心跳间位置突变（真跳进度）或重连后的首帧直通修正。
 *
 * 追赶优先无感化（对齐网页端 planGuestTranscodeCorrection/deferGuestCorrection）：
 * 普通漂移先看缓冲——目标落在已缓冲段内（留安全余量）或缓冲前沿可达时，
 * seek 落在已缓冲内容上不触发重新缓冲；缓冲不足就继续播放攒缓冲，
 * 缓冲中的普通漂移一律不追（修正落位期间房主继续推进是常态，再 seek 只会
 * 重启缓冲形成追逐循环）。
 */
class GuestCorrector(
    private val driftThresholdSeconds: Double = 1.2,
    private val jumpThresholdSeconds: Double = 4.0,
    private val retryIntervalSeconds: Double = 2.5,
    /** 无感追赶时缓冲前沿保留的安全余量（秒）。 */
    private val bufferedReserveSeconds: Double = 3.0,
    /** 普通追赶超过该时长仍未收敛，放弃无感策略强制落位（网页端 15s 预算同款）。 */
    private val forceIntervalSeconds: Double = 15.0,
) {
    private var lastCorrectionAt = Double.NEGATIVE_INFINITY
    private var driftSince = Double.NaN
    private var previousState: WatchRoomState? = null

    /**
     * 返回需要 seek 到的绝对位置；null 表示漂移可接受或不宜打断，不打断播放。
     * @param playerPlaying 播放器是否在播（暂停时无缓冲增长，走直接落位）
     * @param playerBuffering 播放器是否正在缓冲（缓冲中的普通漂移不追）
     * @param bufferedEndSeconds 前向缓冲终点（绝对媒体秒，与 localAbsolute 同坐标系）；未知传 NaN
     */
    fun shouldCorrect(
        state: WatchRoomState,
        localAbsolute: Double,
        nowSeconds: Double,
        playerPlaying: Boolean = true,
        playerBuffering: Boolean = false,
        bufferedEndSeconds: Double = Double.NaN,
    ): Double? {
        val expected = WatchRoomSync.expectedPosition(state, nowSeconds)
        // Heartbeat gaps also advance a playing timeline. Only a discontinuity
        // from the prior anchor is a reason to interrupt a local buffer.
        val previous = previousState
        val hostJump = previous == null ||
            abs(state.position - WatchRoomSync.expectedPosition(previous, state.serverTime)) > jumpThresholdSeconds
        previousState = state
        if (state.buffering || abs(expected - localAbsolute) <= driftThresholdSeconds) {
            driftSince = Double.NaN
            return null
        }
        if (driftSince.isNaN()) driftSince = nowSeconds
        if (hostJump) {
            // 真跳进度/首帧：直通落位，接受一次重新缓冲。
            return record(expected, nowSeconds)
        }
        if (nowSeconds - lastCorrectionAt < retryIntervalSeconds) return null
        if (playerBuffering) return null
        if (nowSeconds - driftSince >= forceIntervalSeconds) {
            // 长时间未收敛：无感路径失效，强制落位一次。
            return record(expected, nowSeconds)
        }
        if (expected < localAbsolute) {
            // 宾客超前（房主回跳）：直接落位。
            return record(expected, nowSeconds)
        }
        if (!bufferedEndSeconds.isNaN() && playerPlaying) {
            if (expected <= bufferedEndSeconds - bufferedReserveSeconds) {
                // 目标已在缓冲段内：原地 seek 不触发重新缓冲。
                return record(expected, nowSeconds)
            }
            val edge = bufferedEndSeconds - bufferedReserveSeconds
            if (edge > localAbsolute + 1.5) {
                // 先跳到缓冲前沿（已缓冲内容，无感），攒够余量后下一次直达。
                return record(edge, nowSeconds)
            }
            // 缓冲还没长出来：不打断，继续播放攒缓冲。
            return null
        }
        return record(expected, nowSeconds)
    }

    private fun record(target: Double, nowSeconds: Double): Double {
        lastCorrectionAt = nowSeconds
        driftSince = nowSeconds
        return target
    }

    /** 断线重连/换集后调用：下一帧状态按首帧处理（必修正）。 */
    fun reset() {
        lastCorrectionAt = Double.NEGATIVE_INFINITY
        driftSince = Double.NaN
        previousState = null
    }
}

/** 房主状态上报节流：服务端丢弃间隔小于 40ms 的状态帧。 */
class HostStateThrottle(
    private val minIntervalMillis: Long = 40,
    private val nowMillis: () -> Long = { platformEpochMillis() },
) {
    private var lastAt = 0L

    fun shouldSend(): Boolean {
        val now = nowMillis()
        if (now - lastAt >= minIntervalMillis) {
            lastAt = now
            return true
        }
        return false
    }
}

// ---- 房间会话状态机 ----

enum class WatchRoomPhase { IDLE, CONNECTING, SYNCED, RECONNECTING, CLOSED }

data class WatchRoomViewState(
    val phase: WatchRoomPhase = WatchRoomPhase.IDLE,
    val roomId: String? = null,
    val role: String? = null,
    val room: WatchRoom? = null,
    val members: Int = 0,
    /** 宾客等待同步 / 重连中的提示文案；空串表示无等待。 */
    val waiting: String = "",
    /** 常驻提示（创建失败、房间错误等）。 */
    val notice: String = "",
    /** 房主暂离播放页去片库选新番时保留的托管房间信息，选番后自动续接并切全员。 */
    val suspendedHostRoom: WatchRoom? = null,
)

sealed interface WatchRoomEvent {
    data class RoomClosed(val reason: String) : WatchRoomEvent

    data class Failure(val message: String) : WatchRoomEvent
}

/**
 * 一起看房间实时同步：WS 会话生命周期（指数退避重连 + ping 保活）、
 * 房主状态上报（节流）、带剧集身份的最新宾客时间线。
 */
class WatchRoomStore(
    private val api: AniPlayerApi,
    private val scope: CoroutineScope,
    private val nowMillis: () -> Long = { platformEpochMillis() },
) {
    data class AttachedPlayback(
        val bangumiId: Int,
        val episode: Double,
        val file: Int,
        val title: String? = null,
        val episodeKind: String = "tv",
    ) {
        val mediaKey get() = PlaybackMediaKey(bangumiId, episode, file, episodeKind)
    }

    private val mutableState = MutableStateFlow(WatchRoomViewState())
    val state: StateFlow<WatchRoomViewState> = mutableState.asStateFlow()

    private val mutableEvents = MutableSharedFlow<WatchRoomEvent>(extraBufferCapacity = 32)
    val events: SharedFlow<WatchRoomEvent> = mutableEvents.asSharedFlow()

    internal data class GuestTimeline(val room: WatchRoom, val generation: Long, val host: WatchRoomState?)

    private val mutableGuestTimeline = MutableStateFlow<GuestTimeline?>(null)
    internal val guestTimeline = mutableGuestTimeline.asStateFlow()
    private var guestGeneration = 0L

    private val sessionMutex = Mutex()
    private val moveMutex = Mutex()

    @Volatile private var connectAttempts = 0
    private var sessionJob: Job? = null

    @Volatile private var joinedRoomId: String? = null

    @Volatile private var suppressReconnect = false

    @Volatile private var outbound: SendChannel<String>? = null

    @Volatile private var attachedPlayback: AttachedPlayback? = null

    private val throttle = HostStateThrottle(nowMillis = nowMillis)

    // ---- 对 UI 的操作入口 ----

    /** 房主当前绑定的剧集变化（换番/切集/换源）时调用；已在房间则同步 move 房间。 */
    fun attachPlayback(bangumiId: Int, episode: Double, file: Int, title: String? = null, episodeKind: String = "tv") {
        val target = AttachedPlayback(bangumiId, episode, file, title, episodeKind)
        attachedPlayback = target
        val room = mutableState.value.room
        if (room != null && mutableState.value.role == "host" &&
            (room.mediaKey != target.mediaKey ||
                (!title.isNullOrBlank() && room.title != title))
        ) {
            scope.launch { moveRoom(target) }
        }
    }

    /** 房主暂离播放页浏览片库选其他番剧：断开 WS（服务端 24 分钟保留并冻结宾客）
     * 同时记住托管房间；宾客则走正常退出。重复调用幂等，不会抹除已保留的托管房间。 */
    fun suspendForBrowse() {
        val current = mutableState.value
        if (current.role != "host") {
            if (current.suspendedHostRoom == null) leave()
            return
        }
        val hostRoom = current.room ?: return
        val expectedRoomId = joinedRoomId
        scope.launch {
            sessionMutex.withLock {
                if (expectedRoomId != null && joinedRoomId != expectedRoomId) return@withLock
                leaveLocked(preserveHostedRoom = hostRoom)
            }
        }
    }

    /** 房主从片库/详情页点选任意新番剧集时，自动重连托管房间并把全员切换至新番。 */
    fun resumeHostedRoomIfNeeded(
        bangumiId: Int,
        episode: Double,
        file: Int,
        title: String? = null,
        episodeKind: String = "tv",
    ): Boolean {
        val suspended = mutableState.value.suspendedHostRoom ?: return false
        join(suspended.id, AttachedPlayback(bangumiId, episode, file, title, episodeKind))
        return true
    }

    /** 在详情页/片库横幅直接解散暂离中的房主房间。 */
    suspend fun closeSuspendedHostRoom() {
        val suspended = mutableState.value.suspendedHostRoom ?: return
        runCatching { api.closeWatchRoom(suspended.id) }
        sessionMutex.withLock {
            if (mutableState.value.suspendedHostRoom?.id == suspended.id) {
                mutableState.update { it.copy(suspendedHostRoom = null) }
            }
        }
    }

    /** 加入房间（发现页大厅加入 / 房主重进自己的房间）。已在房间则先断开。 */
    fun join(roomId: String, playback: AttachedPlayback? = null) {
        scope.launch {
            sessionMutex.withLock {
                if (joinedRoomId == roomId && sessionJob?.isActive == true) return@withLock
                leaveLocked()
                attachedPlayback = playback
                joinedRoomId = roomId
                suppressReconnect = false
                connectAttempts = 0
                mutableState.value = WatchRoomViewState(
                    phase = WatchRoomPhase.CONNECTING,
                    roomId = roomId,
                    waiting = "正在连接一起看房间...",
                )
                sessionJob = launchSession(roomId)
            }
        }
    }

    /** 房主创建房间并立即加入。失败抛 AniPlayerException（UI 展示 message）。 */
    suspend fun createRoom(
        name: String,
        title: String,
        bangumiId: Int,
        episode: Double,
        file: Int,
        episodeKind: String = "tv",
    ): WatchRoom {
        val payload = api.createWatchRoom(CreateWatchRoomRequest(name, title, bangumiId, episode, file, episodeKind))
        join(payload.room.id, AttachedPlayback(bangumiId, episode, file, episodeKind = episodeKind))
        return payload.room
    }

    /** Serialize changes, and skip requests superseded before they start. The socket
     * publishes the authoritative media, so a late REST response cannot roll it back. */
    private suspend fun moveRoom(target: AttachedPlayback) {
        val roomId = joinedRoomId ?: return
        moveMutex.withLock {
            fun stillSelected() = joinedRoomId == roomId && attachedPlayback == target && mutableState.value.role == "host"
            repeat(3) { attempt ->
                if (!stillSelected()) return
                try {
                    val payload = api.moveWatchRoom(roomId, MoveWatchRoomRequest(
                        target.bangumiId, target.episode, target.file, target.title, target.episodeKind,
                    ))
                    if (stillSelected()) {
                        mutableState.update { state ->
                            if (state.room?.id == roomId) state.copy(room = payload.room) else state
                        }
                    }
                    return
                } catch (error: CancellationException) {
                    throw error
                } catch (_: Exception) {
                    if (attempt < 2) delay(500L shl attempt)
                }
            }
            if (stillSelected()) {
                val reason = "同步当前剧集失败，请重新加入房间"
                mutableState.update { it.copy(notice = reason) }
                mutableEvents.tryEmit(WatchRoomEvent.Failure(reason))
            }
        }
    }

    /** 房主结束房间：REST DELETE（服务端广播 room_closed），并断开本地会话。 */
    suspend fun closeRoom() {
        val roomId = joinedRoomId
        if (roomId != null) {
            runCatching { api.closeWatchRoom(roomId) }
        }
        // DELETE 期间可能已 join 了新房间：只清理“当时那个”房间的会话。
        leaveRoom(roomId)
    }

    /** 离开房间（宾客退出 / 房主暂时离开：房间在服务端保留）。 */
    fun leave() = leaveRoom(joinedRoomId)

    /**
     * 只清理调用时确认的房间：scope 跑在后台调度器上，leave 与 join 的排队顺序
     * 不保证——迟到的 leave 不能拆掉刚建立的新会话，也不能因 join 尚未执行就漏掉清理。
     */
    private fun leaveRoom(expectedRoomId: String?) {
        scope.launch {
            sessionMutex.withLock {
                if (expectedRoomId != null && joinedRoomId != expectedRoomId) return@withLock
                leaveLocked()
            }
        }
    }

    /** 会话过期等场景静默断开。 */
    fun handleUnauthorized() = leave()

    /** 房主状态上报（内部节流 + 角色校验，非房主调用是空操作）。 */
    internal fun reportHostState(
        media: AttachedPlayback,
        position: Double,
        duration: Double,
        playing: Boolean,
        buffering: Boolean,
        playbackRate: Double,
    ) {
        val current = mutableState.value
        val attached = attachedPlayback
        if (current.role != "host" || current.phase != WatchRoomPhase.SYNCED ||
            current.room?.let { roomMismatch(it, media) } != false ||
            (attached != null && attached.mediaKey != media.mediaKey)
        ) return
        if (!throttle.shouldSend()) return
        outbound?.trySend(WatchRoomMessages.encodeHostState(position, duration, playing, buffering, playbackRate, current.room))
    }

    /** 宾客端：首帧状态已应用到播放器，清除等待提示。 */
    internal fun markGuestSynced() {
        mutableState.update { if (it.role == "guest" && it.phase == WatchRoomPhase.SYNCED && it.waiting.isNotEmpty()) it.copy(waiting = "") else it }
    }

    // ---- 会话循环 ----

    private suspend fun leaveLocked(preserveHostedRoom: WatchRoom? = null) {
        suppressReconnect = true
        sessionJob?.cancelAndJoin()
        sessionJob = null
        joinedRoomId = null
        outbound = null
        attachedPlayback = null
        mutableGuestTimeline.value = null
        mutableState.value = WatchRoomViewState(suspendedHostRoom = preserveHostedRoom)
    }

    // Only the socket loop calls this. leaveLocked joins that loop before
    // starting a replacement. Do not lock sessionMutex from its child.
    private fun finishSession(roomId: String, event: WatchRoomEvent) {
        if (joinedRoomId != roomId || suppressReconnect) return
        suppressReconnect = true
        joinedRoomId = null
        attachedPlayback = null
        mutableGuestTimeline.value = null
        val notice = when (event) {
            is WatchRoomEvent.RoomClosed -> event.reason
            is WatchRoomEvent.Failure -> event.message
        }
        mutableState.value = WatchRoomViewState(phase = WatchRoomPhase.CLOSED, notice = notice)
        mutableEvents.tryEmit(event)
    }

    private fun launchSession(roomId: String): Job = scope.launch {
        while (isActive && joinedRoomId == roomId && !suppressReconnect) {
            try {
                connectOnce(roomId)
                // 正常返回 = 服务端主动关闭（room_closed / 拒绝），不再重连。
                return@launch
            } catch (error: CancellationException) {
                throw error
            } catch (_: Throwable) {
                // 升级失败或网络中断 → 走退避重连。
            }
            if (suppressReconnect || joinedRoomId != roomId) return@launch
            mutableGuestTimeline.value = null
            connectAttempts += 1
            if (connectAttempts > MAX_CONNECT_ATTEMPTS) {
                val reason = "无法连接房间，请稍后重试"
                finishSession(roomId, WatchRoomEvent.Failure(reason))
                return@launch
            }
            mutableState.update { it.copy(phase = WatchRoomPhase.RECONNECTING, waiting = "连接中断，正在重新加入房间...") }
            delay(backoffMillis(connectAttempts))
        }
    }

    private fun backoffMillis(attempt: Int): Long =
        min(MAX_BACKOFF_MILLIS, BASE_BACKOFF_MILLIS * (1L shl min(attempt, 4)))

    /** Only the active session owns its sender and heartbeat. A silent transport
     * is retired even when the engine never reports a close frame. */
    private suspend fun connectOnce(roomId: String) = coroutineScope {
        val session = withTimeoutOrNull(RESPONSE_TIMEOUT_MILLIS) { api.watchRoomSession(roomId) }
            ?: error("watch room upgrade timed out")
        val outboundChannel = Channel<String>(capacity = Channel.CONFLATED)
        val pongs = Channel<Unit>(capacity = Channel.CONFLATED)
        outbound = outboundChannel
        val sender = launch {
            for (text in outboundChannel) session.send(Frame.Text(text))
        }
        val heartbeat = launch {
            while (isActive) {
                delay(PING_INTERVAL_MILLIS)
                withTimeoutOrNull(RESPONSE_TIMEOUT_MILLIS) {
                    session.send(Frame.Text(WatchRoomMessages.encodePing()))
                    pongs.receive()
                }
                    ?: error("watch room heartbeat timed out")
            }
        }
        try {
            for (frame in session.incoming) {
                val text = (frame as? Frame.Text)?.readText() ?: continue
                val message = WatchRoomMessages.parse(text) ?: continue
                if (message == WatchRoomServerMessage.Pong) pongs.trySend(Unit)
                if (handleServerMessage(roomId, message)) return@coroutineScope
            }
            val closeReason = withTimeoutOrNull(RESPONSE_TIMEOUT_MILLIS) {
                (session as? DefaultWebSocketSession)?.closeReason?.await()
            }
            if (closeReason?.code == CloseReason.Codes.VIOLATED_POLICY.code) {
                val reason = mutableState.value.notice.ifBlank { "无法加入房间" }
                finishSession(roomId, WatchRoomEvent.Failure(reason))
                return@coroutineScope
            }
            error("watch room socket closed")
        } finally {
            heartbeat.cancel()
            sender.cancel()
            pongs.close()
            outboundChannel.close()
            if (outbound === outboundChannel) outbound = null
            session.cancel()
        }
    }

    /** 返回 true 表示会话应终止（房间已结束/被拒绝）。 */
    private suspend fun handleServerMessage(roomId: String, message: WatchRoomServerMessage): Boolean {
        when (message) {
            is WatchRoomServerMessage.Room -> {
                connectAttempts = 0
                mutableState.update {
                    it.copy(
                        phase = WatchRoomPhase.SYNCED,
                        role = message.role,
                        room = message.room,
                        members = message.room.members,
                        notice = "",
                        waiting = if (message.role == "guest") "正在同步房主进度..." else "",
                    )
                }
                if (message.role == "host") {
                    mutableGuestTimeline.value = null
                    val attached = attachedPlayback
                    if (attached != null && (roomMismatch(message.room, attached) ||
                        (!attached.title.isNullOrBlank() && message.room.title != attached.title))
                    ) {
                        // A REST move must not block socket receive or heartbeat.
                        scope.launch { moveRoom(attached) }
                    }
                } else {
                    val host = message.state?.copy(serverTime = nowMillis() / 1000.0)
                    mutableGuestTimeline.value = GuestTimeline(message.room, ++guestGeneration, host)
                }
                return false
            }
            is WatchRoomServerMessage.Members -> {
                mutableState.update { it.copy(members = message.count) }
            }
            is WatchRoomServerMessage.PlaybackState -> {
                if (mutableState.value.role == "guest" && joinedRoomId == roomId) {
                    mutableGuestTimeline.update { timeline ->
                        timeline?.copy(host = message.state.copy(serverTime = nowMillis() / 1000.0))
                    }
                }
            }
            is WatchRoomServerMessage.Closed -> {
                finishSession(roomId, WatchRoomEvent.RoomClosed(message.reason))
                return true
            }
            is WatchRoomServerMessage.Failure -> {
                mutableState.update { it.copy(notice = message.message) }
            }
            WatchRoomServerMessage.Pong -> Unit
        }
        return false
    }

    private fun roomMismatch(room: WatchRoom, playback: AttachedPlayback): Boolean =
        room.mediaKey != playback.mediaKey

    companion object {
        private const val BASE_BACKOFF_MILLIS = 350L
        private const val MAX_BACKOFF_MILLIS = 5_000L
        private const val MAX_CONNECT_ATTEMPTS = 30
        private const val PING_INTERVAL_MILLIS = 4_000L
        private const val RESPONSE_TIMEOUT_MILLIS = 12_000L
    }
}
