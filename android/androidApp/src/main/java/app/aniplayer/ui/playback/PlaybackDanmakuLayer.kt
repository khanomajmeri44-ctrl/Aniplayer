package app.aniplayer.ui.playback

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.text.font.FontFamily
import app.aniplayer.playback.AndroidPlaybackTrace
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.DanmakuComment
import app.aniplayer.shared.model.DanmakuSettings
import app.aniplayer.ui.DanmakuOverlay

@Composable
fun PlaybackDanmakuLayer(
    client: AniPlayerClient,
    comments: List<DanmakuComment>,
    playing: Boolean,
    playbackRate: Float,
    enabled: Boolean,
    settings: DanmakuSettings,
    fontFamily: FontFamily?,
    whiteStroke: Boolean,
    modifier: Modifier = Modifier,
) {
    val state by rememberPlayerScreenState(client.playbackStore.state)
    val req = app.aniplayer.shared.playback.episodeRequest(state)
    val session = req?.let { AndroidPlaybackTrace.recorder.matching(it.bangumiId, it.episode, it.file) }
    val source = session?.currentSource
    val measuredModifier = modifier.drawWithContent {
        drawContent()
        if (enabled && comments.isNotEmpty() && (settings.fontId.isBlank() || fontFamily != null)) {
            source?.once("danmaku_draw_ready", mapOf("comment_count" to comments.size))
        }
    }
    val position by rememberPlaybackPosition(client.playbackStore.state)
    DanmakuOverlay(
        comments = comments,
        positionSeconds = position ?: return,
        playing = playing,
        playbackRate = playbackRate,
        enabled = enabled,
        settings = settings,
        fontFamily = fontFamily,
        whiteStroke = whiteStroke,
        modifier = measuredModifier,
        onCommentDrawn = { source?.once("danmaku_text_draw") },
    )
}

