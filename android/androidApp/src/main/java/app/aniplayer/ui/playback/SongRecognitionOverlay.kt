package app.aniplayer.ui.playback

import android.content.Intent
import android.net.Uri
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.foundation.MarqueeAnimationMode
import androidx.compose.foundation.background
import androidx.compose.foundation.basicMarquee
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.MusicNote
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.AcousticRecognizeRequest
import app.aniplayer.shared.model.AcousticSegment
import kotlinx.coroutines.delay

internal const val SONG_BADGE_AUTO_DISMISS_MS = 6_000L

internal fun activeAcousticSegment(
    segments: List<AcousticSegment>,
    positionSeconds: Double,
): AcousticSegment? {
    if (!positionSeconds.isFinite() || segments.isEmpty()) return null
    return segments.firstOrNull { seg ->
        positionSeconds >= seg.start && positionSeconds <= seg.end && seg.song.title.isNotBlank()
    }
}

internal fun acousticKindLabel(kind: String): String = when (kind.lowercase()) {
    "op" -> "OP"
    "ed" -> "ED"
    else -> "插入曲"
}

@Composable
fun rememberEpisodeAcousticSegments(
    client: AniPlayerClient,
    bangumiId: Int,
    episode: Double,
    file: Int,
    episodeKind: String,
    enabled: Boolean,
): List<AcousticSegment> {
    var segments by remember(bangumiId, episode, file, episodeKind) {
        mutableStateOf<List<AcousticSegment>>(emptyList())
    }
    LaunchedEffect(client, bangumiId, episode, file, episodeKind, enabled) {
        segments = emptyList()
        if (!enabled || bangumiId <= 0) return@LaunchedEffect
        val initial = runCatching {
            client.services.acousticEpisode(bangumiId, episode, file, episodeKind)
        }.getOrNull() ?: return@LaunchedEffect
        segments = initial.segments
        if (!initial.enabled || !initial.songRecognizeEnabled || initial.state == "ready" || initial.state == "unavailable") {
            return@LaunchedEffect
        }
        var state = initial.state
        if (state == "pending" || state == "unrecognized") {
            val triggered = runCatching {
                client.services.recognizeAcousticEpisode(
                    AcousticRecognizeRequest(
                        bangumiId = bangumiId,
                        episode = episode,
                        file = file,
                        episodeKind = episodeKind,
                    ),
                )
            }.getOrNull()
            if (triggered != null) {
                segments = triggered.segments
                state = triggered.state
            }
        }
        var attempt = 0
        while (state == "recognizing" && attempt < 8) {
            delay(2500L)
            attempt++
            val polled = runCatching {
                client.services.acousticEpisode(bangumiId, episode, file, episodeKind)
            }.getOrNull() ?: break
            segments = polled.segments
            state = polled.state
        }
    }
    return segments
}

/**
 * 播放器右上角（弹幕层之上）液态玻璃（Liquid Glass）识曲词条：
 * 高透光学折射渐变 + 顶部镜面反光带 + 锐利高光边框，点击防误触，支持网易云单曲直达。
 */
@Composable
fun SongRecognitionLiquidBadge(
    segments: List<AcousticSegment>,
    positionSeconds: Double,
    enabled: Boolean,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    var dismissedKey by remember { mutableStateOf("") }
    val active = remember(segments, positionSeconds, enabled) {
        if (enabled) activeAcousticSegment(segments, positionSeconds) else null
    }
    val segKey = active?.let { "${it.kind}:${it.song.songId}:${it.start.toInt()}" }.orEmpty()
    LaunchedEffect(active) {
        if (active == null && dismissedKey.isNotEmpty()) {
            dismissedKey = ""
        }
    }
    LaunchedEffect(segKey) {
        if (segKey.isNotEmpty() && dismissedKey != segKey) {
            delay(SONG_BADGE_AUTO_DISMISS_MS)
            dismissedKey = segKey
        }
    }
    val visible = active != null && dismissedKey != segKey

    AnimatedVisibility(
        visible = visible,
        enter = fadeIn() + slideInHorizontally { it / 3 },
        exit = fadeOut() + slideOutHorizontally { it / 3 },
        modifier = modifier,
    ) {
        val seg = active ?: return@AnimatedVisibility
        val kindBrush = when (seg.kind.lowercase()) {
            "op" -> Brush.linearGradient(listOf(Color(0x9940A8FF), Color(0x662072D6)))
            "ed" -> Brush.linearGradient(listOf(Color(0x99D476C6), Color(0x66843E98)))
            else -> Brush.linearGradient(listOf(Color(0x993AD6A8), Color(0x661C8A76)))
        }
        val pillShape = RoundedCornerShape(999.dp)
        val glassFill = Brush.linearGradient(
            listOf(
                Color(0x45FFFFFF),
                Color(0x18FFFFFF),
                Color(0x2E9AD6FF),
            ),
        )
        val specularBorder = Brush.linearGradient(
            listOf(
                Color(0xB8FFFFFF),
                Color(0x42FFFFFF),
                Color(0x78A8DCFF),
            ),
        )

        Box(
            modifier = Modifier
                .widthIn(max = 310.dp)
                .shadow(elevation = 10.dp, shape = pillShape, ambientColor = Color(0x55040C1C), spotColor = Color(0x66040C1C))
                .clip(pillShape)
                .background(Color(0x420B1526))
                .background(glassFill)
                .border(width = 1.dp, brush = specularBorder, shape = pillShape)
                // 吞掉点击事件，防止误触底层的 PlayerGestureLayer 暂停/拖动
                .clickable(
                    interactionSource = remember { MutableInteractionSource() },
                    indication = null,
                    onClick = {},
                ),
        ) {
            // 顶部液态镜面折射高光带
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(16.dp)
                    .align(Alignment.TopCenter)
                    .background(
                        Brush.verticalGradient(
                            listOf(Color(0x58FFFFFF), Color.Transparent),
                        ),
                    ),
            )

            Row(
                modifier = Modifier.padding(start = 6.dp, end = 6.dp, top = 5.dp, bottom = 5.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Row(
                    modifier = Modifier
                        .clip(pillShape)
                        .background(kindBrush)
                        .border(0.75.dp, Color(0x70FFFFFF), pillShape)
                        .padding(horizontal = 7.dp, vertical = 2.5.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(3.dp),
                ) {
                    Icon(
                        imageVector = Icons.Filled.MusicNote,
                        contentDescription = null,
                        tint = Color.White,
                        modifier = Modifier.size(11.dp),
                    )
                    Text(
                        text = acousticKindLabel(seg.kind),
                        color = Color.White,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.ExtraBold,
                    )
                }

                Text(
                    text = if (seg.song.artists.isNotBlank()) "${seg.song.title} · ${seg.song.artists}" else seg.song.title,
                    color = Color.White,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    softWrap = false,
                    overflow = TextOverflow.Clip,
                    modifier = Modifier
                        .widthIn(min = 64.dp, max = 160.dp)
                        .weight(1f, fill = false)
                        .basicMarquee(
                            iterations = Int.MAX_VALUE,
                            animationMode = MarqueeAnimationMode.Immediately,
                            initialDelayMillis = 350,
                            repeatDelayMillis = 1200,
                            velocity = 38.dp,
                        ),
                )

                if (seg.song.neteaseUrl.isNotBlank()) {
                    Text(
                        text = "网易云 ↗",
                        color = Color.White,
                        fontSize = 10.5.sp,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier
                            .clip(pillShape)
                            .background(Color(0x3DFFFFFF))
                            .border(0.75.dp, Color(0x78FFFFFF), pillShape)
                            .clickable {
                                runCatching {
                                    val intent = Intent(Intent.ACTION_VIEW, Uri.parse(seg.song.neteaseUrl))
                                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                                    context.startActivity(intent)
                                }
                            }
                            .padding(horizontal = 7.dp, vertical = 2.5.dp),
                    )
                }

                Box(
                    modifier = Modifier
                        .size(20.dp)
                        .clip(CircleShape)
                        .background(Color(0x28FFFFFF))
                        .clickable { dismissedKey = segKey },
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        imageVector = Icons.Filled.Close,
                        contentDescription = "关闭本次曲目提示",
                        tint = Color.White.copy(alpha = 0.88f),
                        modifier = Modifier.size(12.dp),
                    )
                }
            }
        }
    }
}
