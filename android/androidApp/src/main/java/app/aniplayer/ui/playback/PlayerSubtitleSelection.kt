package app.aniplayer.ui.playback

import android.content.Context
import androidx.compose.runtime.*
import app.aniplayer.platform.PlaybackDisplayPrefs
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.SubtitlesPayload
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.shared.playback.defaultSoftSubtitle
import app.aniplayer.shared.playback.episodeRequest
import app.aniplayer.shared.playback.isVttConvertibleSubtitle
import app.aniplayer.subtitle.*
import kotlin.math.abs
import kotlin.math.roundToInt

/** One episode's selection, default reconciliation, high-fidelity toggle and display calibration. */
class PlayerSubtitleSelection internal constructor(
    private val client: AniPlayerClient,
    private val context: Context,
    private val identity: PlaybackRequest?,
) {
    var selectedId by mutableStateOf<String?>(null); private set
    var offset by mutableFloatStateOf(PlaybackDisplayPrefs.subtitleOffset(context)); private set
    var line by mutableFloatStateOf(PlaybackDisplayPrefs.subtitleLine(context)); private set
    var size by mutableFloatStateOf(PlaybackDisplayPrefs.subtitleSize(context)); private set
    var preferHighFidelity by mutableStateOf(PlaybackDisplayPrefs.subtitlePreferHighFidelity(context)); private set
    private var initialized = false
    private var manuallySelected = false
    private var reconciledId: String? = null
    private var desiredId: String? = null

    internal fun reconcile(payload: SubtitlesPayload?, ready: PlaybackViewState.Ready?) {
        payload ?: return
        if (!initialized) {
            initialized = true
            desiredId = defaultSoftSubtitle(payload.subtitles, loadSubtitlePref(context))?.id
            if (!manuallySelected) selectedId = identity?.subtitleId ?: desiredId
        }
        if (manuallySelected || ready == null || ready.request.subtitleId != null || ready.request.subtitleUrl != null) return
        val id = desiredId ?: return
        if (reconciledId == id) return
        reconciledId = id
        val item = payload.subtitles.firstOrNull { it.id == id }
        val useBurn = item?.isAniPlayerAiSubtitle != true && preferHighFidelity && item?.renderMode == "burn"
        apply(id, payload, asVtt = !useBurn)
    }

    fun select(id: String?, payload: SubtitlesPayload?, forceHighFidelity: Boolean? = null) {
        manuallySelected = true
        selectedId = id
        val item = payload?.subtitles?.firstOrNull { it.id == id }
        saveSubtitlePref(context, subtitlePrefValue(item))
        PlaybackDisplayPrefs.saveSubtitleDisplay(context, offset, line, size)
        // 本项目 AI 生成字幕始终走本地 1:1 动态样式渲染；非 AI 高保真 ASS 遵循偏好烧录。
        val highFidelity = if (item?.isAniPlayerAiSubtitle == true) false else (forceHighFidelity ?: preferHighFidelity)
        val asVtt = !highFidelity
        apply(id, payload, asVtt = asVtt)
    }

    fun updatePreferHighFidelity(prefer: Boolean, payload: SubtitlesPayload?) {
        preferHighFidelity = prefer
        PlaybackDisplayPrefs.saveSubtitlePreferHighFidelity(context, prefer)
        val currentId = selectedId ?: return
        val item = payload?.subtitles?.firstOrNull { it.id == currentId } ?: return
        if (!item.isAniPlayerAiSubtitle && item.renderMode == "burn" && isVttConvertibleSubtitle(item)) {
            apply(currentId, payload, asVtt = !prefer)
        }
    }

    /**
     * 字幕校准：垂直位置 (line) 与字号比例 (size) 直接通过 SubtitleView 本地实时生效，
     * 不再触发播放器 reopen 重缓冲；仅时间同步偏移 (offset) 变化时重拉 VTT 时间轴。
     */
    fun adjust(offset: Float, line: Float, size: Float, payload: SubtitlesPayload?) {
        val offsetChanged = abs(this.offset - offset) > 0.01f
        this.offset = offset
        this.line = line
        this.size = size
        PlaybackDisplayPrefs.saveSubtitleDisplay(context, offset, line, size)
        if (offsetChanged) {
            val ready = client.playbackStore.state.value as? PlaybackViewState.Ready
            val isSoftMode = ready?.request?.subtitleUrl != null
            apply(selectedId, payload, asVtt = isSoftMode)
        }
    }

    private fun apply(id: String?, payload: SubtitlesPayload?, asVtt: Boolean = false) {
        val current = (client.playbackStore.state.value as? PlaybackViewState.Ready)?.request ?: return
        if (!sameEpisode(current, identity)) return
        val item = payload?.subtitles?.firstOrNull { it.id == id }
        val preferVtt = item?.isAniPlayerAiSubtitle == true || (asVtt && item?.let(::isVttConvertibleSubtitle) == true)
        client.playbackStore.reopen {
            when {
                item == null -> it.copy(subtitleId = null, subtitleUrl = null)
                item.renderMode == "burn" && !preferVtt -> it.copy(subtitleId = item.id, subtitleUrl = null)
                else -> it.copy(
                    subtitleId = null,
                    subtitleUrl = client.services.subtitleVttUrl(
                        current.bangumiId, current.episode, current.file, item.id,
                        offset.toDouble(), 0.0, line.roundToInt(), size.roundToInt(), current.episodeKind,
                    ),
                )
            }
        }
    }
}

private fun sameEpisode(a: PlaybackRequest?, b: PlaybackRequest?) = a != null && b != null &&
    a.mediaKey == b.mediaKey

@Composable
fun rememberPlayerSubtitleSelection(
    client: AniPlayerClient, context: Context, state: PlaybackViewState, payload: SubtitlesPayload?,
): PlayerSubtitleSelection {
    val request = episodeRequest(state)
    val selection = remember(client, context, request?.mediaKey) {
        PlayerSubtitleSelection(client, context, request)
    }
    val ready = state as? PlaybackViewState.Ready
    LaunchedEffect(selection, payload, ready != null, ready?.request?.subtitleId, ready?.request?.subtitleUrl) {
        selection.reconcile(payload, ready)
    }
    return selection
}
