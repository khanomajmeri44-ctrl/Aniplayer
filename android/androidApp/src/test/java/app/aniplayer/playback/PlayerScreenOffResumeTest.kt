package app.aniplayer.playback

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PlayerScreenOffResumeTest {
    @Test
    fun unlockedVisiblePipConsumesScreenOffPauseOnce() {
        val resume = PlayerScreenOffResume()

        assertFalse(resume.takeResume(isUnlocked = true, isVisiblePip = true, isActivityResumed = false))
        resume.recordScreenOff()

        assertFalse(resume.takeResume(isUnlocked = false, isVisiblePip = true, isActivityResumed = false))
        assertTrue(resume.takeResume(isUnlocked = true, isVisiblePip = true, isActivityResumed = false))
        assertFalse(resume.takeResume(isUnlocked = true, isVisiblePip = true, isActivityResumed = false))
    }

    @Test
    fun unlockingInAnotherAppWaitsUntilPlayerReturns() {
        val resume = PlayerScreenOffResume()
        resume.recordScreenOff()

        assertFalse(resume.takeResume(isUnlocked = true, isVisiblePip = false, isActivityResumed = false))
        assertTrue(resume.takeResume(isUnlocked = true, isVisiblePip = false, isActivityResumed = true))
    }
}
