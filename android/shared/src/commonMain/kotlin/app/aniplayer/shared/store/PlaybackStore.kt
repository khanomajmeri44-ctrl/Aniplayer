package app.aniplayer.shared.store

import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.VideoFileSummary
import app.aniplayer.shared.playback.PlaybackAudioOptions
import app.aniplayer.shared.playback.PlaybackCoordinator
import app.aniplayer.shared.playback.PlaybackViewState

class PlaybackStore(private val coordinator: PlaybackCoordinator) {
    val state = coordinator.state
    internal val foreground = coordinator.foreground

    /** 单集自然结束回调（连播）。 */
    var onEpisodeEnded: (() -> Unit)?
        get() = coordinator.onEpisodeEnded
        set(value) { coordinator.onEpisodeEnded = value }
    fun open(request: PlaybackRequest, autoplay: Boolean = true) = coordinator.open(request, autoplay)
    fun retry() = coordinator.retry()
    fun play() = coordinator.play()
    fun pause() = coordinator.pause()
    fun seek(positionSeconds: Double) = coordinator.seek(positionSeconds)
    internal fun openRoomPlayback(
        expected: PlaybackViewState,
        request: PlaybackRequest,
        initialPosition: Double? = null,
    ) = coordinator.openRoomPlayback(expected, request, initialPosition)

    internal fun retargetRoomLoading(expected: PlaybackViewState.Loading, positionSeconds: Double) =
        coordinator.retargetRoomLoading(expected, positionSeconds)

    internal fun restoreRoomPlaybackRate() = coordinator.restoreRoomPlaybackRate()

    internal fun applyRoomPlayback(
        expected: PlaybackViewState.Ready, playing: Boolean, position: Double?, rate: Float,
    ) = coordinator.applyRoomPlayback(expected, playing, position, rate)

    fun setVolume(volume: Float) = coordinator.setVolume(volume)
    fun setMuted(muted: Boolean) = coordinator.setMuted(muted)
    fun setPlaybackRate(rate: Float) = coordinator.setPlaybackRate(rate)
    /** 长按跳秒快进期间屏蔽卡顿降档与看门狗重开（跳秒缓冲是用户意图，不是网络卡顿）。 */
    fun setHoldFastForwardActive(active: Boolean) = coordinator.setHoldFastForwardActive(active)
    /** 清晰度 / 字幕烧录 / 播放来源切换：以当前进度重开。 */
    fun reopen(transform: (PlaybackRequest) -> PlaybackRequest) = coordinator.reopen(transform)
    fun selectSource(file: VideoFileSummary) = coordinator.selectSource(file)
    fun selectAudioTrack(options: PlaybackAudioOptions, streamIndex: Int?) = coordinator.selectAudioTrack(options, streamIndex)
    fun recoverStalledPlayback() = coordinator.recoverStalledPlayback()
    fun close() = coordinator.close()
    fun onBackground() = coordinator.onBackground()
    fun onForeground() = coordinator.onForeground()
}
