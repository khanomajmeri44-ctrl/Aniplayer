package app.aniplayer.ui.screens.player

import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.model.WatchRoom
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PlayerModelsTest {
    @Test fun mediaTitleSurvivesRoomExitAndSubsequentPlayback() {
        val room = WatchRoom(name = "Old room", title = "Host label", bangumiId = 8, episode = 1.5, episodeKind = "sp")
        val request = room.playbackRequest()
        assertEquals(room.mediaKey, request.mediaKey)
        assertEquals("", request.title)
        assertEquals("", room.copy(title = "").playbackRequest().title)
        val meta = VideoMeta(bangumiId = 8, episode = 1.5, title = "Series")
        assertEquals("Series", playerHeading(request, null, meta))
        assertEquals("Next", playerHeading(request.copy(episode = 2.0), null, meta.copy(episode = 2.0, title = "Next")))
        assertEquals("播放中", playerHeading(request, null, null))
        assertEquals("播放中", playerHeading(request, null, meta.copy(bangumiId = 5)))
        assertEquals("User title", playerHeading(request.copy(title = "User title"), null, meta))
    }

    @Test fun roomHeadingUsesCurrentMediaInsteadOfTheEntryLabel() {
        val request = PlaybackRequest(9, 2.0, 0, "Old room label", episodeKind = "sp")
        val room = WatchRoom(name = "Weekend", bangumiId = 9, episode = 2.0, episodeKind = "sp")
        val meta = VideoMeta(bangumiId = 9, episode = 2.0, title = "Current series")
        assertEquals("Current series", playerHeading(request, room, meta))
        assertEquals("Weekend", playerHeading(request, room, null))
        assertEquals("Weekend", playerHeading(request, room, meta.copy(bangumiId = 15)))
        assertEquals("Weekend", playerHeading(request, room, meta.copy(episode = 1.0)))
        assertEquals("Weekend", playerHeading(request, room, meta.copy(title = " ")))
        assertEquals("Old room label", playerHeading(request, null, meta))
        for (stale in listOf(room.copy(episodeKind = "tv"), room.copy(file = 4), room.copy(bangumiId = 10))) {
            assertEquals(request.title, playerHeading(request, stale, meta))
        }
    }

    @Test
    fun aspectModesCycleInExpectedOrder() {
        val modes = VideoAspectMode.entries
        assertEquals(listOf("适应", "铺满", "16:9", "4:3"), modes.map { it.label })
        val next = modes[(VideoAspectMode.FIT.ordinal + 1) % modes.size]
        assertEquals(VideoAspectMode.FILL, next)
        val wrapped = modes[(VideoAspectMode.RATIO_4_3.ordinal + 1) % modes.size]
        assertEquals(VideoAspectMode.FIT, wrapped)
    }

    @Test
    fun sheetPanelsIncludeDirectQualityAndSpeedShortcuts() {
        val names = SheetPanel.entries.map { it.name }.toSet()
        assertTrue(names.containsAll(setOf("NONE", "EPISODES", "QUICK_SETTINGS", "DANMAKU", "WATCH_PARTY", "QUALITY", "SPEED")))
    }

    @Test
    fun speedsCoverStandardToThreeX() {
        assertTrue(1.0f in SPEEDS)
        assertEquals(0.5f, SPEEDS.first())
        assertEquals(3.0f, SPEEDS.last())
    }

    @Test
    fun portraitContainerFollowsActualVideoAspect() {
        // 4:3 老番容器变高（画面更大），宽银幕跟随源比例，不再固定 16:9 留黑边。
        assertEquals(4f / 3f, portraitContainerAspect(VideoAspectMode.FIT, 1440, 1080))
        assertEquals(2.35f, portraitContainerAspect(VideoAspectMode.FIT, 1920, 817), 0.01f)
        assertEquals(16f / 9f, portraitContainerAspect(VideoAspectMode.FIT, 1920, 1080))
    }

    @Test
    fun portraitContainerClampsExtremeAspectsAndFallsBack() {
        assertEquals(2.4f, portraitContainerAspect(VideoAspectMode.FIT, 3840, 800))
        assertEquals(1f, portraitContainerAspect(VideoAspectMode.FIT, 600, 1200))
        assertEquals(16f / 9f, portraitContainerAspect(VideoAspectMode.FIT, null, null))
        assertEquals(16f / 9f, portraitContainerAspect(VideoAspectMode.FIT, 0, 1080))
    }

    @Test
    fun portraitContainerRespectsExplicitAspectModes() {
        assertEquals(4f / 3f, portraitContainerAspect(VideoAspectMode.RATIO_4_3, 1920, 1080))
        assertEquals(16f / 9f, portraitContainerAspect(VideoAspectMode.RATIO_16_9, 1440, 1080))
        assertEquals(16f / 9f, portraitContainerAspect(VideoAspectMode.FILL, 1440, 1080))
    }
}
