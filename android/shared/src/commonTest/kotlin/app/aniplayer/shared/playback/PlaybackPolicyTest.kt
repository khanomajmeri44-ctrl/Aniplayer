package app.aniplayer.shared.playback

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

class PlaybackPolicyTest {

    private val ladder1080 = PlaybackPolicy.ladderForSource(1080)
    private val ladder480 = PlaybackPolicy.ladderForSource(480)

    @Test
    fun ladderNeverUpscalesAndDeclaresBudgets() {
        assertEquals(listOf("p360", "p480", "p720", "p1080"), ladder1080.map { it.id })
        assertEquals(listOf("p360", "p480"), ladder480.map { it.id })
        assertTrue(ladder1080.all { it.totalKbps == it.videoKbps + it.audioKbps })
        assertTrue(PlaybackPolicy.ladderForSource(240).isEmpty())
    }

    @Test
    fun autoStartsHighestDataSaverStartsLowest() {
        // 自动模式起步最高可用档（与 Web 端一致；弱网由逐级降档兜底），
        // 省流量固定最低档，原画/手动不走转码档位。
        assertEquals("p1080", PlaybackPolicy.initialProfileId(PlaybackMode.AUTO, ladder1080))
        assertEquals("p360", PlaybackPolicy.initialProfileId(PlaybackMode.DATA_SAVER, ladder1080))
        assertNull(PlaybackPolicy.initialProfileId(PlaybackMode.ORIGINAL, ladder1080))
        assertNull(PlaybackPolicy.initialProfileId(PlaybackMode.MANUAL, ladder1080))
    }

    @Test
    fun downgradeIsStepwiseAndStopsAtLowest() {
        assertEquals("p480", PlaybackPolicy.downgradeTarget(ladder1080, "p720")?.id)
        assertNull(PlaybackPolicy.downgradeTarget(ladder1080, "p360"))
        assertEquals("p360", PlaybackPolicy.downgradeTarget(ladder480, "p480")?.id)
        assertNull(PlaybackPolicy.downgradeTarget(ladder480, "p360"))
    }

    @Test
    fun downgradeOnThroughputShortfallWithLowBuffer() {
        val decision = decideDowngrade(
            DowngradeInput(
                currentProfileId = "p720",
                ladder = ladder1080,
                throughputKbps = 1_200.0,
                bufferedAheadSeconds = 2.0,
                fragDownloadSeconds = null,
                fragMediaSeconds = null,
                recentStalls = 0,
                playbackRate = 1.0,
                cooldownActive = false,
            ),
        )
        assertEquals("p480", decision.targetId)
    }

    @Test
    fun noDowngradeWhenBufferHealthyOrCoolingDown() {
        val healthy = DowngradeInput(
            currentProfileId = "p720",
            ladder = ladder1080,
            throughputKbps = 600.0,
            bufferedAheadSeconds = 40.0,
            fragDownloadSeconds = null,
            fragMediaSeconds = null,
            recentStalls = 3,
            playbackRate = 1.0,
            cooldownActive = false,
        )
        assertNull(decideDowngrade(healthy).targetId)
        assertNull(
            decideDowngrade(
                healthy.copy(bufferedAheadSeconds = 1.0, cooldownActive = true),
            ).targetId,
        )
    }

    @Test
    fun playbackRateMultipliesBudget() {
        val base = {
            DowngradeInput(
                currentProfileId = "p720",
                ladder = ladder1080,
                throughputKbps = 3_000.0,
                bufferedAheadSeconds = 2.0,
                fragDownloadSeconds = null,
                fragMediaSeconds = null,
                recentStalls = 0,
                playbackRate = 1.0,
                cooldownActive = false,
            )
        }
        assertNull(decideDowngrade(base()).targetId)
        assertEquals("p480", decideDowngrade(base().copy(playbackRate = 2.0)).targetId)
    }

    @Test
    fun throughputEstimatorSmoothsAndIgnoresOutliers() {
        val estimator = ThroughputEstimator(alpha = 0.5)
        estimator.sample(bytes = 250_000, durationMillis = 1_000)
        assertEquals(2_000.0, estimator.kbps()!!, absoluteTolerance = 0.5)
        estimator.sample(bytes = 125_000, durationMillis = 1_000)
        assertEquals(1_500.0, estimator.kbps()!!, absoluteTolerance = 0.5)
        // 缓存命中（<250ms）与超长样本不参与估计。
        estimator.sample(bytes = 1_000_000, durationMillis = 5)
        estimator.sample(bytes = 10_000_000, durationMillis = 60_000)
        assertEquals(1_500.0, estimator.kbps()!!, absoluteTolerance = 0.5)
        estimator.reset()
        assertNull(estimator.kbps())
    }

    @Test
    fun stallWindowRollsBy30Seconds() {
        var now = 1_000L
        val window = StallWindow { now }
        window.record()
        now += 5_000
        window.record()
        now += 5_000
        assertEquals(3, window.record())
        now += 40_000
        assertEquals(0, window.count())
    }

    @Test
    fun upgradeRecoversOneTierWhenBufferThroughputAndStallFree() {
        // p720(1596kbps) ≤ 3000×0.65 → 吞吐支撑；缓冲 20s ≥ 12s；零卡顿 → 逐级回升。
        val decision = decideUpgrade(
            UpgradeInput(
                currentProfileId = "p480",
                ladder = ladder1080,
                throughputKbps = 3_000.0,
                bufferedAheadSeconds = 20.0,
                recentStalls = 0,
                playbackRate = 1.0,
                cooldownActive = false,
            ),
        )
        assertEquals("p720", decision.targetId)
    }

    @Test
    fun upgradeRequiresBufferStallFreeThroughputCooldownAndHeadroom() {
        val base = {
            UpgradeInput(
                currentProfileId = "p480",
                ladder = ladder1080,
                throughputKbps = 3_000.0,
                bufferedAheadSeconds = 20.0,
                recentStalls = 0,
                playbackRate = 1.0,
                cooldownActive = false,
            )
        }
        // 缓冲不足 12s：不升。
        assertNull(decideUpgrade(base().copy(bufferedAheadSeconds = 11.9)).targetId)
        // 滚动窗口内出现过卡顿：不升。
        assertNull(decideUpgrade(base().copy(recentStalls = 1)).targetId)
        // 吞吐不足以支撑目标档（0.65 占比）：不升。
        assertNull(decideUpgrade(base().copy(throughputKbps = 2_400.0)).targetId)
        // 距上次档位切换未过冷却：不升。
        assertNull(decideUpgrade(base().copy(cooldownActive = true)).targetId)
        // 已在最高档 / 无当前档位 / 吞吐未知：不升。
        assertNull(decideUpgrade(base().copy(currentProfileId = "p1080")).targetId)
        assertNull(decideUpgrade(base().copy(currentProfileId = null)).targetId)
        assertNull(decideUpgrade(base().copy(throughputKbps = null)).targetId)
    }

    @Test
    fun upgradeBudgetScalesWithPlaybackRate() {
        // 2x 倍速下目标档需求翻倍：p720(1596)×2 = 3192 > 3000×0.65 → 不升。
        assertNull(
            decideUpgrade(
                UpgradeInput(
                    currentProfileId = "p480",
                    ladder = ladder1080,
                    throughputKbps = 3_000.0,
                    bufferedAheadSeconds = 20.0,
                    recentStalls = 0,
                    playbackRate = 2.0,
                    cooldownActive = false,
                ),
            ).targetId,
        )
    }
}
