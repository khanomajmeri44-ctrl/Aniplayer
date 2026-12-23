package app.aniplayer.playback

/** Records the screen-off pause until playback is visible on an unlocked screen again. */
internal class PlayerScreenOffResume {
    var pending = false
        private set

    fun recordScreenOff() {
        pending = true
    }

    fun takeResume(isUnlocked: Boolean, isVisiblePip: Boolean, isActivityResumed: Boolean): Boolean {
        if (!pending || !isUnlocked || !(isVisiblePip || isActivityResumed)) return false
        pending = false
        return true
    }
}
