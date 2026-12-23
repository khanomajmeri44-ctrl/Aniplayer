package app.aniplayer.ui.screens

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import app.aniplayer.ui.theme.GlassModalBottomSheet as ModalBottomSheet
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.EpisodeDownloadStatusFull
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.RetryDownloadRequest
import app.aniplayer.shared.model.UploadCreateRequest
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.ui.components.ErrorBanner
import app.aniplayer.ui.components.LinearProgressLabeled
import app.aniplayer.ui.components.formatBytes
import app.aniplayer.ui.components.formatTime
import app.aniplayer.ui.theme.liquidGlass
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * 非可播/下载中单集的操作弹层（对应网页 DetailPage 单集弹层）：
 * 下载实时状态轮询、磁力复制、手动重试、云端换源、本地换源（分片流式上传，不整读内存）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun EpisodeActionSheet(
    client: AniPlayerClient,
    bangumiId: Int,
    episode: EpisodeMedia,
    onDismiss: () -> Unit,
    onDone: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val clipboard = LocalClipboardManager.current
    val context = LocalContext.current
    var status by remember { mutableStateOf<EpisodeDownloadStatusFull?>(null) }
    var message by remember { mutableStateOf("") }
    var error by remember { mutableStateOf("") }
    var working by remember { mutableStateOf(false) }
    var mode by remember { mutableStateOf("actions") } // actions | cloud | uploading
    var showAiSubs by remember { mutableStateOf(false) }
    var showHardsub by remember { mutableStateOf(false) }
    // 换源提交后快照可能仍显示 missing; 保持轮询直到 qB 任务出现/完成。
    var followUp by remember { mutableStateOf(false) }

    LaunchedEffect(episode.episode, followUp) {
        // 终态(落盘/未播出/无法下载)不再轮询: 弹窗停留期间每 5s 一次的全量
        // 详情请求只在下载进行中才有意义。换源后的 followUp 阶段用 2s 节奏,
        // 连续失败多次/超过约两分钟仍未见任务才退出, 避免空转。
        var failures = 0
        var followUpPolls = 0
        while (true) {
            runCatching { client.services.episodeDownloadFull(bangumiId, episode.episode, episode.downloadKind) }
                .onSuccess { fetched ->
                    status = fetched
                    failures = 0
                    if (fetched.isPlayable) return@LaunchedEffect
                    if (!fetched.shouldPoll) {
                        if (!followUp || ++followUpPolls > 60) return@LaunchedEffect
                    }
                }
                .onFailure {
                    if (status == null) error = it.userFacingMessage()
                    failures += 1
                    if (failures >= 4) return@LaunchedEffect
                }
            delay(if (followUp) 2000 else 5000)
        }
    }

    val magnet = status?.let { full ->
        full.torrentLinks.firstOrNull { !it.magnet.isNullOrBlank() }?.magnet
            ?: full.primaryQbHash?.let { hash -> "magnet:?xt=urn:btih:$hash" }
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = if (app.aniplayer.ui.theme.ThemeState.liquidGlass) Color.Transparent else MaterialTheme.colorScheme.surfaceContainerLow,
    ) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 24.dp)) {
            Text("${episode.playbackLabel} · ${episode.name}", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(10.dp))

            val live = status
            if (live?.shouldPoll == true) {
                val p = live.progress
                val speed = if (live.showDownloadSpeed) {
                    " · ${formatBytes(p.downloadSpeed)}/s · 剩余 ${p.etaSeconds?.let { formatTime(it) } ?: "未知"}"
                } else ""
                LinearProgressLabeled(
                    p.ratio,
                    label = "${live.displayLabel} · ${p.percent.toInt()}%$speed",
                    color = catalogDownloadColor(),
                )
                Spacer(Modifier.height(8.dp))
            } else if (live != null) {
                Text(
                    live.displayLabel,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(8.dp))
            }

            if (mode == "actions") {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                    OutlinedButton(
                        enabled = !magnet.isNullOrBlank(),
                        onClick = {
                            clipboard.setText(AnnotatedString(magnet ?: ""))
                            message = "磁力链接已复制"
                        },
                        modifier = Modifier.weight(1f),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
                    ) { Text("复制磁力") }
                    val canRetry = live?.canRetryDownload == true
                    Button(
                        enabled = canRetry && !working,
                        onClick = {
                            scope.launch {
                                working = true
                                runCatching {
                                    client.services.retryDownload(
                                        RetryDownloadRequest(
                                            bangumiId = bangumiId,
                                            episode = episode.episode,
                                            torrentId = live?.retryTorrentId,
                                            sourceUrl = live?.retrySourceUrl,
                                            sourceHash = live?.retrySourceHash,
                                        ),
                                    )
                                }.onSuccess { message = "已提交重新下载任务" }
                                    .onFailure { error = it.userFacingMessage() }
                                working = false
                            }
                        },
                        modifier = Modifier.weight(1f),
                    ) { Text("手动重试") }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth().padding(top = 8.dp)) {
                    OutlinedButton(
                        onClick = { mode = "cloud" },
                        modifier = Modifier.weight(1f),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
                    ) { Text("云端换源") }
                    LocalUploadButton(
                        client = client,
                        bangumiId = bangumiId,
                        episode = episode.episode,
                        episodeKind = episode.kind,
                        context = context,
                        enabled = !working,
                        onMode = { mode = it },
                        onError = { error = it },
                        onMessage = { message = it },
                        onDone = { followUp = true; onDone() },
                        modifier = Modifier.weight(1f),
                    )
                }
                if (live?.status in setOf("downloading", "queued")) {
                    OutlinedButton(
                        enabled = !working,
                        onClick = {
                            scope.launch {
                                working = true
                                error = ""
                                runCatching { client.services.prioritizeEpisode(bangumiId, episode.episode) }
                                    .onSuccess { res ->
                                        val count = res.prioritized.size + res.resumed.size
                                        message = if (count > 0) "已将本集置顶为优先下载" else "已提交优先下载请求"
                                        followUp = true
                                    }
                                    .onFailure { error = it.userFacingMessage() }
                                working = false
                            }
                        },
                        modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.primary),
                    ) { Text("置顶优先下载") }
                }
                if (episode.playable || live?.status == "complete") {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth().padding(top = 8.dp)) {
                        OutlinedButton(
                            onClick = { showAiSubs = true },
                            modifier = Modifier.weight(1f),
                            colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.primary),
                        ) { Text("AI 双语字幕") }
                        OutlinedButton(
                            onClick = { showHardsub = true },
                            modifier = Modifier.weight(1f),
                            colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
                        ) { Text("画面文字翻译") }
                    }
                }
            } else if (mode == "cloud") {
                CloudReplacementBody(
                    client = client,
                    bangumiId = bangumiId,
                    episode = episode.episode,
                    displayEpisode = episode.displayNumber,
                    episodeKind = episode.kind,
                    onBack = { mode = "actions" },
                    onDone = {
                        message = "换源已提交，正在启动下载"
                        mode = "actions"
                        followUp = true
                        onDone()
                    },
                    onError = { error = it },
                )
            }

            if (message.isNotBlank()) {
                Text(message, color = MaterialTheme.colorScheme.secondary, style = MaterialTheme.typography.labelMedium, modifier = Modifier.padding(top = 8.dp))
            }
            ErrorBanner(error, Modifier.padding(top = 8.dp))
        }
    }

    if (showAiSubs) {
        AiSubtitleSheet(
            client = client,
            bangumiId = bangumiId,
            episode = episode.episode,
            file = episode.file,
            episodeKind = episode.kind,
            onDismiss = { showAiSubs = false },
        )
    }
    if (showHardsub) {
        HardsubTranslateSheet(
            client = client,
            bangumiId = bangumiId,
            episode = episode.episode,
            file = episode.file,
            episodeKind = episode.kind,
            onDismiss = { showHardsub = false },
        )
    }
}

/** 本地换源入口：系统文件选择器 → 按服务端声明的分片大小流式上传，不整读内存。 */
@Composable
private fun LocalUploadButton(
    client: AniPlayerClient,
    bangumiId: Int,
    episode: Double,
    episodeKind: String = "tv",
    context: Context,
    enabled: Boolean,
    onMode: (String) -> Unit,
    onError: (String) -> Unit,
    onMessage: (String) -> Unit,
    onDone: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val scope = rememberCoroutineScope()
    val picker = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.OpenDocument(),
    ) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        onMode("uploading")
        scope.launch {
            val uploaded = withContext(Dispatchers.IO) {
                try {
                    val resolver = context.contentResolver
                    val size = resolver.openAssetFileDescriptor(uri, "r")?.use { it.length } ?: -1L
                    if (size <= 0) throw IllegalStateException("无法读取所选文件大小")
                    val name = resolver.query(uri, null, null, null, null)?.use { cursor ->
                        val idx = cursor.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME)
                        (if (idx >= 0 && cursor.moveToFirst()) cursor.getString(idx) else null)
                    } ?: "episode-${episode.compact}.mkv"
                    // 预检：大小差异/目标存在 → 服务端返回冲突标记，直接报给用户决定
                    val preflight = runCatching {
                        client.services.uploadPreflight(bangumiId, episode, name, size, episodeKind = episodeKind)
                    }.getOrElse { throw it }
                    if (preflight.sizeMismatch) {
                        throw IllegalStateException("所选文件大小与现有资源差异较大，请核对剧集。")
                    }

                    val created = client.services.uploadCreate(
                        UploadCreateRequest(
                            filename = name,
                            size = size,
                            bangumiId = bangumiId,
                            episode = episode,
                            file = 0,
                            targetVersion = preflight.targetVersion,
                            episodeKind = episodeKind,
                        ),
                    )
                    if (!created.ok) {
                        throw IllegalStateException(
                            when {
                                created.sizeMismatch -> "文件大小与现有资源差异较大，已中止。请确认剧集无误后重试。"
                                created.targetExists -> "目标位置已存在文件。"
                                else -> created.error ?: "上传会话创建失败"
                            },
                        )
                    }
                    resolver.openInputStream(uri)?.use { input ->
                        val stream = java.io.DataInputStream(input)
                        val chunkSize = created.chunkSize
                        require(chunkSize in 1L..(8L * 1024 * 1024) && created.uploadId.isNotBlank()) { "上传会话响应无效" }
                        val buffer = ByteArray(minOf(chunkSize, size).toInt())
                        var offset = 0L
                        var index = 0
                        while (offset < size) {
                            val length = minOf(chunkSize, size - offset).toInt()
                            stream.readFully(buffer, 0, length)
                            val chunk = if (length == buffer.size) buffer else buffer.copyOf(length)
                            check(client.services.uploadChunk(created.uploadId, index, chunk).ok) { "分片上传失败" }
                            offset += length
                            index += 1
                        }
                        check(stream.read() == -1) { "所选文件在上传期间发生变化" }
                        check(client.services.uploadComplete(created.uploadId).ok) { "文件落盘失败" }
                    } ?: throw IllegalStateException("无法打开所选文件")
                    true
                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                    // 取消必须原样传播: 包装成失败文案会把用户离开页面的正常取消
                    // 当作上传错误展示
                    throw cancelled
                } catch (throwable: Throwable) {
                    onError(throwable.message ?: "上传失败")
                    false
                }
            }
            if (!uploaded) return@launch
            onMessage("上传完成")
            onDone()
        }
    }
    OutlinedButton(
        onClick = { picker.launch(arrayOf("video/*", "application/ogg", "application/mxf", "application/vnd.rn-realmedia", "application/vnd.rn-realmedia-vbr")) },
        enabled = enabled,
        modifier = modifier,
        colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
    ) { Text("本地换源") }
}
