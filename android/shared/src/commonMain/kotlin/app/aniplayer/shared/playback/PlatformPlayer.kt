package app.aniplayer.shared.playback

import app.aniplayer.shared.model.PlaybackSource

sealed interface PlatformPlayerEvent {
    data class Position(val positionSeconds: Double, val durationSeconds: Double) : PlatformPlayerEvent
    data class Playing(val playing: Boolean) : PlatformPlayerEvent
    data class Buffering(val buffering: Boolean) : PlatformPlayerEvent
    /** 平台带宽估计（成功传输样本驱动；ExoPlayer BandwidthMeter 提供）。 */
    data class Bandwidth(val bytesPerSecond: Double) : PlatformPlayerEvent
    /** 当前播放位置的连续前向缓冲秒数（与 Position 周期一起上报）。 */
    data class BufferedAhead(val seconds: Double) : PlatformPlayerEvent

    data class Failed(val message: String, val compatibilityFailure: Boolean = false) : PlatformPlayerEvent
    data object SourceChanged : PlatformPlayerEvent
    data object Unauthorized : PlatformPlayerEvent
    data object Ended : PlatformPlayerEvent
}

interface PlatformPlayer {
    fun setEventListener(listener: ((PlatformPlayerEvent) -> Unit)?)
    suspend fun prepare(source: PlaybackSource, resumePositionSeconds: Double)
    fun play()
    fun pause()
    fun seekTo(positionSeconds: Double)
    fun seekInteractively(positionSeconds: Double) = seekTo(positionSeconds)
    fun setVolume(volume: Float)
    fun setMuted(muted: Boolean)
    /** 倍速播放；默认实现为空以便测试替身与未支持的平台上保持兼容。 */
    fun setPlaybackRate(rate: Float) {}
    fun release()
}

interface DelayProvider {
    suspend fun delayMillis(milliseconds: Long)
}

object CoroutineDelayProvider : DelayProvider {
    override suspend fun delayMillis(milliseconds: Long) = kotlinx.coroutines.delay(milliseconds)
}
