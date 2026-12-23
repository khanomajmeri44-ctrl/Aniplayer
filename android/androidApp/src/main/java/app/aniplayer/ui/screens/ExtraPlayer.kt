package app.aniplayer.ui.screens

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.media3.common.AudioAttributes
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.ui.PlayerView
import app.aniplayer.shared.model.EpisodeExtra
import app.aniplayer.shared.platform.AndroidSecureCookieStore
import okhttp3.OkHttpClient

/** Independent preview, never bound to episode progress, next episode or watch rooms. */
@androidx.annotation.OptIn(UnstableApi::class)
@Composable
internal fun ExtraPlayer(row: EpisodeExtra, url: String, close: () -> Unit) {
    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var failed by remember(url) { mutableStateOf(false) }
    var playing by remember(url) { mutableStateOf(false) }
    var ready by remember(url) { mutableStateOf(false) }
    val player = remember(url) {
        val http = OkHttpClient.Builder().cookieJar(AndroidSecureCookieStore(context))
            .followRedirects(false).build()
        val source = ProgressiveMediaSource.Factory(OkHttpDataSource.Factory(http))
            .createMediaSource(MediaItem.fromUri(url))
        ExoPlayer.Builder(context).build().apply {
            setAudioAttributes(AudioAttributes.DEFAULT, true)
            setMediaSource(source)
        }
    }
    DisposableEffect(player, lifecycle) {
        val listener = object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) { playing = isPlaying }
            override fun onPlayerError(error: PlaybackException) { failed = true }
            override fun onPlaybackStateChanged(state: Int) { ready = state == Player.STATE_READY || state == Player.STATE_ENDED }
        }
        val observer = LifecycleEventObserver { _, event -> if (event == Lifecycle.Event.ON_PAUSE) player.pause() }
        lifecycle.addObserver(observer)
        player.addListener(listener)
        player.prepare()
        player.playWhenReady = true
        onDispose {
            lifecycle.removeObserver(observer)
            player.removeListener(listener)
            player.release()
        }
    }
    Dialog(onDismissRequest = close, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(Modifier.fillMaxWidth(.94f).widthIn(max = 840.dp), shape = RoundedCornerShape(20.dp)) {
            Column(Modifier.padding(14.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(row.group, style = MaterialTheme.typography.titleMedium, modifier = Modifier.weight(1f))
                    TextButton(onClick = close) { Text("关闭") }
                }
                Box(Modifier.weight(1f, fill = false).semantics {
                    stateDescription = when { playing -> "播放中"; failed -> "播放失败"; ready -> "已暂停"; else -> "加载中" }
                }, contentAlignment = Alignment.Center) {
                    AndroidView(factory = { ctx -> PlayerView(ctx).apply {
                        this.player = player
                        setShowNextButton(false)
                        setShowPreviousButton(false)
                        controllerShowTimeoutMs = if (row.audio) 0 else 3500
                    } }, modifier = Modifier.fillMaxWidth().then(if (row.audio) Modifier.height(148.dp) else Modifier.aspectRatio(16f / 9f)))
                    if (!ready && !failed) CircularProgressIndicator(Modifier.size(30.dp))
                }
                Text(row.name, Modifier.padding(top = 10.dp), maxLines = 3, overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.bodyMedium)
                if (failed) {
                    Text("无法播放，请检查网络或媒体格式", color = MaterialTheme.colorScheme.error)
                    TextButton(onClick = { failed = false; player.prepare(); player.play() }) { Text("重试") }
                }
            }
        }
    }
}
