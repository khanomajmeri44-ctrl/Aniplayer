package app.aniplayer.playback

internal class LocalTranscodePace {
    private var slowOutputs = 0

    fun reset() { slowOutputs = 0 }

    fun observe(mediaMs: Long, workMs: Long, bufferedMs: Long, rate: Float): Boolean {
        if (mediaMs <= 0 || workMs <= 0 || rate <= 0f) return false
        slowOutputs = if (workMs > mediaMs / rate * 1.15) slowOutputs + 1 else 0
        return slowOutputs >= 2 && bufferedMs / rate < workMs + 750
    }
}
