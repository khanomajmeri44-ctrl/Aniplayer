package app.aniplayer.shared.playback

/** Reentrant, synchronous ownership boundary. Never hold it across network I/O. */
internal expect class PlaybackCommandGate() {
    fun <T> withLock(action: () -> T): T
}
