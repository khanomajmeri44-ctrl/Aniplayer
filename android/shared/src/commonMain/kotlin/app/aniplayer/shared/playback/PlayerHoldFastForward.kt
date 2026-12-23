package app.aniplayer.shared.playback

import app.aniplayer.shared.store.PlaybackStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/** 长按快进的倍速保持值：与 Web 端 PLAYER_HOLD_RATE 同值（键盘/触屏长按统一）。 */
const val PLAYER_HOLD_RATE = 2.5f

/** 跳秒 tick 周期：与 Web 端 PLAYER_HOLD_TICK_MS 同值。 */
const val PLAYER_HOLD_TICK_MS = 500L

/** 跳秒步长：与 Web 端 PLAYER_HOLD_SKIP_SECONDS 同值。 */
const val PLAYER_HOLD_SKIP_SECONDS = 1.25

/**
 * 长按快进模式判定：HLS 转码源沿用倍速保持；直连（非 HLS）源用周期跳秒。
 * playbackRate N 倍会把出网需求抬到 N× 码率，缓冲排空后必然进入「正在缓冲」
 * （生产截图 2026-11-02，Web 端 sync47 同款修复）；跳秒每 tick 前跳固定秒数、
 * 丢弃尾部请求，带宽需求回到 ~1×。
 */
fun isRateHoldSource(isHlsSource: Boolean): Boolean = isHlsSource

/** 单次跳秒目标：与 Web 端 shortcutSeekTarget 同语义，截到 [0, duration]。 */
fun holdSkipTarget(currentSeconds: Double, durationSeconds: Double): Double {
    val safeDuration = if (durationSeconds > 0) durationSeconds else Double.POSITIVE_INFINITY
    return (currentSeconds + PLAYER_HOLD_SKIP_SECONDS).coerceIn(0.0, safeDuration)
}

/**
 * 播放器长按快进控制器：手势层（onDragStart / onDragEnd / onDragCancel）调用
 * [start] / [stop]，内部按源类型选择倍速保持或跳秒循环。所有命令都经
 * [PlaybackStore]（内部命令门串行化）；协程运行在调用方调度器（UI 主线程）。
 *
 * 跳秒模式不改变倍速、也不强制播放：暂停时长按同样逐 tick 前跳（画面预览
 * 跟随、松手保持暂停），与 Web 端 wasPaused 语义一致。
 */
class PlayerHoldFastForwardController(
    private val store: PlaybackStore,
    private val scope: CoroutineScope,
) {
    /** 本次长按是否走了跳秒模式（HUD 文案与调试用）。 */
    var skipMode: Boolean = false
        private set

    private var tickJob: Job? = null
    private var rateHoldActive = false
    private var baseRate = 1f

    fun start(ready: PlaybackViewState.Ready) {
        if (tickJob != null || rateHoldActive) return
        baseRate = ready.playbackRate
        skipMode = !isRateHoldSource(ready.source.isHls)
        // 两种模式都屏蔽长按期间的卡顿降档/看门狗重开：跳秒缓冲是用户意图，
        // 倍速模式的短暂缓冲也不应在按住中途触发重建（可见的定格+转圈卡顿）。
        store.setHoldFastForwardActive(true)
        if (!skipMode) {
            rateHoldActive = true
            store.setPlaybackRate(PLAYER_HOLD_RATE)
            return
        }
        tickJob = scope.launch {
            try {
                while (isActive) {
                    val current = store.state.value as? PlaybackViewState.Ready ?: break
                    val target = holdSkipTarget(current.positionSeconds, current.durationSeconds)
                    // 与 Web 端 shortcutSeekTarget 语义一致：最后一跳也落到截断目标
                    // （跳到片尾触发 Ended→连播，与网页端长按快进到结尾同款）。
                    store.seek(target)
                    if (current.durationSeconds > 0 && target >= current.durationSeconds - 0.01) break
                    delay(PLAYER_HOLD_TICK_MS)
                }
            } finally {
                // 只有仍是当前活跃循环时才清标志：stop() 后立刻再次 start() 时，
                // 旧协程的收尾不得清掉新长按已置位的屏蔽标志。
                if (tickJob === kotlin.coroutines.coroutineContext[Job]) {
                    store.setHoldFastForwardActive(false)
                }
            }
        }
    }

    fun stop() {
        tickJob?.cancel()
        tickJob = null
        store.setHoldFastForwardActive(false)
        if (rateHoldActive) {
            rateHoldActive = false
            store.setPlaybackRate(baseRate)
        }
        skipMode = false
    }
}
