package app.aniplayer

import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.ui.screens.installmentResumeTarget
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** 详情页「继续播放」目标选择：看完自动跳下一可播集。 */
class EpisodeResumeTargetTest {

    private fun media(episode: Double, file: Int = 0, playable: Boolean = true) = EpisodeMedia(
        episode = episode,
        file = file,
        playable = playable,
    )

    private fun progress(
        episode: Double,
        file: Int = 0,
        position: Double = 100.0,
        duration: Double = 1_200.0,
        completed: Boolean = false,
        updatedAt: Double = 0.0,
    ) = WatchProgress(
        bangumiId = 1,
        episode = episode,
        file = file,
        position = position,
        duration = duration,
        completed = completed,
        updatedAt = updatedAt,
    )

    private val season = listOf(
        media(1.0),
        media(2.0),
        media(3.0),
        media(4.5, playable = false),
    )

    @Test
    fun latestUnfinishedEpisodeContinuesInPlace() {
        val target = installmentResumeTarget(season, listOf(progress(2.0, updatedAt = 10.0)))
        assertEquals(2.0, target?.episode)
    }

    @Test
    fun latestFinishedEpisodeJumpsToNextPlayable() {
        val target = installmentResumeTarget(season, listOf(progress(2.0, completed = true, updatedAt = 10.0)))
        assertEquals(3.0, target?.episode)
    }

    @Test
    fun nearEndUnfinishedAlsoJumpsAhead() {
        // 60s 片播放到 59s: 未标 completed 但已到接近结尾余量（与协调器同规则）, 跳下一集
        val target = installmentResumeTarget(
            season,
            listOf(progress(1.0, position = 59.0, duration = 60.0, completed = false, updatedAt = 5.0)),
        )
        assertEquals(2.0, target?.episode)
    }

    @Test
    fun lastEpisodeFinishedStaysForRewatch() {
        val target = installmentResumeTarget(season, listOf(progress(3.0, completed = true, updatedAt = 10.0)))
        assertEquals(3.0, target?.episode)
    }

    @Test
    fun noProgressFallsBackToFirstPlayable() {
        val target = installmentResumeTarget(season, emptyList())
        assertEquals(1.0, target?.episode)
    }

    @Test
    fun unplayableLatestProgressIsSkipped() {
        // 最新进度是非可播集(如 4.5 特典无资源)时回退到更早的可播进度, 而不是丢失目标
        val target = installmentResumeTarget(
            season,
            listOf(
                progress(2.0, completed = true, updatedAt = 20.0),
                progress(1.0, updatedAt = 10.0),
            ),
        )
        assertEquals(3.0, target?.episode)
    }

    @Test
    fun fileMatchPreferredOverEpisodeMatch() {
        // 同集多源: 精确 file 匹配优先
        val season2 = listOf(media(1.0, file = 0), media(1.0, file = 1))
        val target = installmentResumeTarget(
            season2,
            listOf(progress(1.0, file = 1, updatedAt = 10.0)),
        )
        assertEquals(1.0, target?.episode)
        assertEquals(1, target?.file)
    }

    @Test
    fun noPlayableEpisodeReturnsNull() {
        assertNull(installmentResumeTarget(listOf(media(1.0, playable = false)), listOf(progress(1.0))))
    }
}
