package app.aniplayer.shared.playback

internal actual class PlaybackCommandGate {
    private val monitor = Any()
    actual fun <T> withLock(action: () -> T): T = synchronized(monitor, action)
}
