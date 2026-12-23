package app.aniplayer.shared.playback

/**
 * 弱网播放策略（与 Web 端 playbackPolicy.ts 同参数、同语义）：
 * 有界码率档位 + 吞吐/缓冲驱动的保守降档。纯逻辑，无平台依赖。
 */

enum class PlaybackMode { AUTO, DATA_SAVER, ORIGINAL, MANUAL }

data class PlaybackProfileTier(
    val id: String,
    val height: Int,
    val videoKbps: Int,
    val audioKbps: Int,
) {
    val totalKbps: Int get() = videoKbps + audioKbps
}

object PlaybackPolicy {
    val LADDER: List<PlaybackProfileTier> = listOf(
        PlaybackProfileTier("p360", 360, videoKbps = 450, audioKbps = 64),
        PlaybackProfileTier("p480", 480, videoKbps = 800, audioKbps = 96),
        PlaybackProfileTier("p720", 720, videoKbps = 1500, audioKbps = 96),
        PlaybackProfileTier("p1080", 1080, videoKbps = 3000, audioKbps = 128),
    )

    /** 目标码率×倍速占估计吞吐的比例上限（保守端）。 */
    const val THROUGHPUT_RATIO = 0.65

    /** 剩余缓冲低于该秒数才考虑降档。 */
    const val LOW_BUFFER_SECONDS = 6.0

    /** 窗口内有效卡顿次数阈值。 */
    const val STALL_COUNT = 2

    const val STALL_WINDOW_MS = 30_000L

    /** 降档冷却：单档切换有重新缓冲成本，避免来回跳档。 */
    const val DOWNGRADE_COOLDOWN_MS = 30_000L

    /** 升档要求的前向缓冲秒数（与 Web 端释放降档的 12s 门槛同值）。 */
    const val UPGRADE_BUFFER_SECONDS = 12.0
    const val UPGRADE_BANDWIDTH_MAX_AGE_MS = 12_000L

    /** 升档切换冷却：与降档共用「距上次档位切换」计时，避免来回跳档。 */
    const val UPGRADE_SWITCH_COOLDOWN_MS = 15_000L

    fun ladderForSource(sourceHeight: Int?): List<PlaybackProfileTier> {
        val height = sourceHeight ?: 0
        if (height <= 0) return LADDER
        return LADDER.filter { it.height <= height }
    }

    fun profileById(id: String?): PlaybackProfileTier? =
        LADDER.firstOrNull { it.id == id }

    /** 降档目标：逐级且不越过最低档；已在最低档返回 null。 */
    fun downgradeTarget(ladder: List<PlaybackProfileTier>, currentId: String?): PlaybackProfileTier? {
        if (ladder.isEmpty()) return null
        if (currentId == null) return ladder.first()
        val index = ladder.indexOfFirst { it.id == currentId }
        return when {
            index == 0 -> null
            index < 0 -> ladder.first()
            else -> ladder[index - 1]
        }
    }

    /**
     * 起播档位：自动模式从最高可用档起步（家庭 LAN/宽带下直出高画质；
     * 弱网由 StallWindow 驱动的逐级降档兜底，起步高不会卡死在高档），
     * 省流量从最低档起步；原画/手动不走转码档位。
     * 此前自动模式固定 p480 起步且无升档机制，1080p 源在移动端永远 480p。
     */
    fun initialProfileId(mode: PlaybackMode, ladder: List<PlaybackProfileTier>): String? {
        if (ladder.isEmpty()) return null
        return when (mode) {
            PlaybackMode.DATA_SAVER -> ladder.first().id
            PlaybackMode.AUTO -> ladder.last().id
            PlaybackMode.ORIGINAL, PlaybackMode.MANUAL -> null
        }
    }
}

data class DowngradeDecision(val targetId: String?, val reason: String?)

data class DowngradeInput(
    val currentProfileId: String?,
    val ladder: List<PlaybackProfileTier>,
    /** 平滑吞吐（kbit/s），未知为 null。 */
    val throughputKbps: Double?,
    /** currentTime 所在连续区间的可播秒数。 */
    val bufferedAheadSeconds: Double,
    /** 最近分片下载秒数 / 媒体秒数；下载慢于播放时下载更大。 */
    val fragDownloadSeconds: Double?,
    val fragMediaSeconds: Double?,
    val recentStalls: Int,
    val playbackRate: Double,
    val cooldownActive: Boolean,
)

fun decideDowngrade(input: DowngradeInput): DowngradeDecision {
    if (input.cooldownActive) return DowngradeDecision(null, null)
    val target = PlaybackPolicy.downgradeTarget(input.ladder, input.currentProfileId)
        ?: return DowngradeDecision(null, null)
    val rate = if (input.playbackRate > 0) input.playbackRate else 1.0
    val lowBuffer = input.bufferedAheadSeconds < PlaybackPolicy.LOW_BUFFER_SECONDS
    val current = input.ladder.firstOrNull { it.id == input.currentProfileId }
    if (current != null && input.throughputKbps != null &&
        current.totalKbps * rate > input.throughputKbps * PlaybackPolicy.THROUGHPUT_RATIO && lowBuffer
    ) {
        return DowngradeDecision(target.id, "吞吐不足以支撑当前档位")
    }
    val fallingBehind = input.fragDownloadSeconds != null && input.fragMediaSeconds != null &&
        input.fragMediaSeconds > 0 && input.fragDownloadSeconds > input.fragMediaSeconds
    if (fallingBehind && lowBuffer) {
        return DowngradeDecision(target.id, "分片下载慢于播放速度")
    }
    if (input.recentStalls >= PlaybackPolicy.STALL_COUNT && lowBuffer) {
        return DowngradeDecision(target.id, "短时间内多次卡顿")
    }
    return DowngradeDecision(null, null)
}

data class UpgradeDecision(val targetId: String?, val reason: String?)

data class UpgradeInput(
    val currentProfileId: String?,
    val ladder: List<PlaybackProfileTier>,
    /** 平滑吞吐（kbit/s），未知为 null。 */
    val throughputKbps: Double?,
    /** currentTime 所在连续区间的可播秒数。 */
    val bufferedAheadSeconds: Double,
    /** 30 秒滚动窗口内的卡顿次数。 */
    val recentStalls: Int,
    val playbackRate: Double,
    val cooldownActive: Boolean,
)

/**
 * 升档恢复：弱网降档后网络回稳时逐级回升（与 Web 端释放降档语义对齐）。
 * 要求缓冲充分（[PlaybackPolicy.UPGRADE_BUFFER_SECONDS]）、滚动窗口内零卡顿、
 * 吞吐足以支撑目标档位（同 0.65 保守占比，按倍速放大），且距上次档位切换
 * 已过冷却期。任一条件不满足都不升——升档重建本身有可见的重开成本，
 * 宁可少升也不回摆。
 */
fun decideUpgrade(input: UpgradeInput): UpgradeDecision {
    if (input.cooldownActive || input.currentProfileId == null) return UpgradeDecision(null, null)
    if (input.bufferedAheadSeconds < PlaybackPolicy.UPGRADE_BUFFER_SECONDS) return UpgradeDecision(null, null)
    if (input.recentStalls > 0) return UpgradeDecision(null, null)
    val throughput = input.throughputKbps ?: return UpgradeDecision(null, null)
    val index = input.ladder.indexOfFirst { it.id == input.currentProfileId }
    if (index < 0 || index >= input.ladder.lastIndex) return UpgradeDecision(null, null)
    val target = input.ladder[index + 1]
    val rate = if (input.playbackRate > 0) input.playbackRate else 1.0
    if (target.totalKbps * rate > throughput * PlaybackPolicy.THROUGHPUT_RATIO) {
        return UpgradeDecision(null, null)
    }
    return UpgradeDecision(target.id, "缓冲与吞吐健康，回升一档")
}

/** 平滑吞吐估计：EWMA；异常样本（缓存命中/超长）忽略。 */
class ThroughputEstimator(private val alpha: Double = 0.3) {
    private var smoothed: Double? = null

    fun sample(bytes: Long, durationMillis: Long) {
        if (bytes <= 0 || durationMillis !in 250..20_000) return
        val kbps = bytes * 8.0 / durationMillis
        smoothed = smoothed?.let { it * (1 - alpha) + kbps * alpha } ?: kbps
    }

    /** 平台带宽表直接给速率（字节/秒）：EWMA 平滑。 */
    fun sampleBytesPerSecond(bytesPerSecond: Double) {
        if (bytesPerSecond <= 0) return
        val kbps = bytesPerSecond * 8.0 / 1000.0
        smoothed = smoothed?.let { it * (1 - alpha) + kbps * alpha } ?: kbps
    }

    fun kbps(): Double? = smoothed?.let { kotlin.math.round(it) }

    fun reset() {
        smoothed = null
    }
}

/** 30 秒滚动卡顿窗口。 */
class StallWindow(private val nowMillis: () -> Long) {
    private val times = ArrayDeque<Long>()

    fun record(): Int {
        val now = nowMillis()
        while (times.isNotEmpty() && now - times.first() > PlaybackPolicy.STALL_WINDOW_MS) times.removeFirst()
        times.addLast(now)
        return times.size
    }

    fun count(): Int {
        val now = nowMillis()
        while (times.isNotEmpty() && now - times.first() > PlaybackPolicy.STALL_WINDOW_MS) times.removeFirst()
        return times.size
    }

    fun reset() = times.clear()
}
