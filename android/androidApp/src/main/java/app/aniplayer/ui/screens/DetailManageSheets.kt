package app.aniplayer.ui.screens

import android.provider.OpenableColumns
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Subtitles
import androidx.compose.material.icons.filled.Translate
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.AiSubsStatus
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.HardsubStatus
import app.aniplayer.shared.model.LibraryMetadataPatch
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.ui.components.ErrorBanner
import app.aniplayer.ui.components.LinearProgressLabeled
import app.aniplayer.ui.components.StatusPillBadge
import app.aniplayer.ui.components.TonalActionPill
import app.aniplayer.ui.theme.GlassModalBottomSheet as ModalBottomSheet
import app.aniplayer.ui.theme.StatusDownloading
import app.aniplayer.ui.theme.StatusLanded
import app.aniplayer.ui.theme.StatusMissing
import app.aniplayer.ui.theme.ThemeState
import app.aniplayer.ui.theme.liquidGlass
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * 番剧元数据编辑与封面/重刮削弹层（对应网页 DetailPage 编辑元数据面板）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LibraryMetadataSheet(
    client: AniPlayerClient,
    item: CatalogItem,
    onDismiss: () -> Unit,
    onUpdated: () -> Unit,
) {
    val libraryKey = item.libraryKey ?: return
    val scope = rememberCoroutineScope()
    val context = LocalContext.current

    var title by remember(item.id) { mutableStateOf(item.title) }
    var originalTitle by remember(item.id) {
        mutableStateOf(item.rawTitle ?: item.bangumiTv?.subject?.name.orEmpty())
    }
    var bangumiSubjectId by remember(item.id) {
        mutableStateOf(item.bangumiTv?.subject?.id?.toString().orEmpty())
    }
    var year by remember(item.id) {
        mutableStateOf(item.bangumiTv?.subject?.airDate?.take(4)?.filter(Char::isDigit).orEmpty())
    }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf("") }
    var error by remember { mutableStateOf("") }

    val coverPicker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        scope.launch {
            busy = true
            error = ""
            message = ""
            runCatching {
                val (filename, bytes) = withContext(Dispatchers.IO) {
                    val res = context.contentResolver
                    val name = res.query(uri, null, null, null, null)?.use { cur ->
                        val idx = cur.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                        if (idx >= 0 && cur.moveToFirst()) cur.getString(idx) else null
                    } ?: "cover.jpg"
                    val data = res.openInputStream(uri)?.use { it.readBytes() }
                        ?: throw IllegalStateException("无法读取所选封面图片")
                    name to data
                }
                client.services.uploadLibraryCover(libraryKey, filename, bytes)
            }.onSuccess {
                message = "自定义封面已上传"
                onUpdated()
            }.onFailure {
                error = it.userFacingMessage()
            }
            busy = false
        }
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = if (ThemeState.liquidGlass) Color.Transparent else MaterialTheme.colorScheme.surfaceContainerLow,
    ) {
        Column(
            Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 18.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text("番剧元数据与封面管理", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            Text(
                "修改标题、Bangumi 条目 ID 或自定义封面；需要刷新简介与海报可触发重新刮削。",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )

            OutlinedTextField(
                value = title,
                onValueChange = { title = it },
                label = { Text("展示标题") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(14.dp),
            )
            OutlinedTextField(
                value = originalTitle,
                onValueChange = { originalTitle = it },
                label = { Text("原名 / 日文名") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(14.dp),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxWidth()) {
                OutlinedTextField(
                    value = bangumiSubjectId,
                    onValueChange = { bangumiSubjectId = it.filter(Char::isDigit) },
                    label = { Text("Bangumi ID") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(14.dp),
                )
                OutlinedTextField(
                    value = year,
                    onValueChange = { year = it.filter(Char::isDigit).take(4) },
                    label = { Text("年份") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(14.dp),
                )
            }

            Button(
                enabled = !busy && title.isNotBlank(),
                onClick = {
                    scope.launch {
                        busy = true
                        error = ""
                        message = ""
                        val patch = LibraryMetadataPatch(
                            title = title.trim().takeIf { it.isNotBlank() },
                            originalTitle = originalTitle.trim().takeIf { it.isNotBlank() },
                            bangumiSubjectId = bangumiSubjectId.toIntOrNull(),
                            year = year.toIntOrNull(),
                        )
                        runCatching { client.services.patchLibraryMetadata(libraryKey, patch) }
                            .onSuccess {
                                message = "元数据已保存"
                                onUpdated()
                            }
                            .onFailure { error = it.userFacingMessage() }
                        busy = false
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(14.dp),
            ) {
                Text(if (busy) "处理中…" else "保存元数据")
            }

            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.45f))

            Text("封面与刮削", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                OutlinedButton(
                    enabled = !busy,
                    onClick = { coverPicker.launch("image/*") },
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(14.dp),
                ) {
                    Icon(Icons.Default.Image, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.size(6.dp))
                    Text("上传封面")
                }
                OutlinedButton(
                    enabled = !busy,
                    onClick = {
                        scope.launch {
                            busy = true
                            error = ""
                            message = ""
                            runCatching {
                                client.services.patchLibraryMetadata(libraryKey, LibraryMetadataPatch(clearCover = true))
                            }.onSuccess {
                                message = "已清除自定义封面，恢复默认海报"
                                onUpdated()
                            }.onFailure { error = it.userFacingMessage() }
                            busy = false
                        }
                    },
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(14.dp),
                ) { Text("恢复默认封面") }
            }

            OutlinedButton(
                enabled = !busy,
                onClick = {
                    scope.launch {
                        busy = true
                        error = ""
                        message = ""
                        runCatching { client.services.rescrape(libraryKey) }
                            .onSuccess {
                                message = "已提交重新刮削任务，可在任务页查看进度"
                                onUpdated()
                            }
                            .onFailure { error = it.userFacingMessage() }
                        busy = false
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(14.dp),
                colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
            ) {
                Icon(Icons.Default.Refresh, contentDescription = null, modifier = Modifier.size(16.dp))
                Spacer(Modifier.size(6.dp))
                Text("重新刮削番剧元数据")
            }

            if (message.isNotBlank()) {
                Text(message, style = MaterialTheme.typography.labelMedium, color = StatusDownloading)
            }
            ErrorBanner(error)
        }
    }
}

private fun formatEtaSeconds(seconds: Double): String {
    val total = seconds.toInt().coerceAtLeast(1)
    val mins = total / 60
    val secs = total % 60
    return if (mins > 0) "${mins}分${if (secs > 0) "${secs}秒" else ""}" else "${secs}秒"
}

/**
 * AI 语音识别与双语字幕生成弹层（对应网页 AiSubtitleDialog）。
 */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun AiSubtitleSheet(
    client: AniPlayerClient,
    bangumiId: Int,
    episode: Double,
    file: Int = 0,
    episodeKind: String = "tv",
    onDismiss: () -> Unit,
    onSubtitleReady: ((String) -> Unit)? = null,
) {
    val scope = rememberCoroutineScope()
    var status by remember(bangumiId, episode, file, episodeKind) { mutableStateOf<AiSubsStatus?>(null) }
    var loading by remember(bangumiId, episode, file, episodeKind) { mutableStateOf(true) }
    var submitting by remember(bangumiId, episode, file, episodeKind) { mutableStateOf(false) }
    var selectedTrack by remember(bangumiId, episode, file, episodeKind) { mutableStateOf<Int?>(null) }
    var refreshTick by remember(bangumiId, episode, file, episodeKind) { mutableStateOf(0) }
    var message by remember(bangumiId, episode, file, episodeKind) { mutableStateOf("") }
    var error by remember(bangumiId, episode, file, episodeKind) { mutableStateOf("") }

    LaunchedEffect(bangumiId, episode, file, episodeKind, refreshTick) {
        var failures = 0
        while (true) {
            runCatching { client.services.aiSubsStatus(bangumiId, episode, file, episodeKind) }
                .onSuccess { fetched ->
                    status = fetched
                    error = ""
                    loading = false
                    failures = 0
                    if (selectedTrack == null) {
                        selectedTrack = fetched.defaultTrackIndex ?: fetched.tracks.firstOrNull()?.index
                    }
                    val active = fetched.activeJob
                    val isRunning = active != null && active.status !in subtitleTerminalStates
                    if (!isRunning) return@LaunchedEffect
                }
                .onFailure {
                    loading = false
                    if (status == null) error = it.userFacingMessage()
                    failures += 1
                    if (failures >= 4) return@LaunchedEffect
                }
            delay(3000)
        }
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = if (ThemeState.liquidGlass) Color.Transparent else MaterialTheme.colorScheme.surfaceContainerLow,
    ) {
        Column(
            Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 18.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Icon(Icons.Default.AutoAwesome, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                Text("AI 双语字幕生成 · ${episodeLabel(episodeKind, episode)}", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            }

            val current = status
            if (loading && current == null) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
                    Text("正在检查 AI 字幕服务与音轨信息…", style = MaterialTheme.typography.bodySmall)
                }
            } else if (current != null) {
                if (!current.enabled || !current.configured) {
                    Text(
                        if (!current.enabled) "服务端尚未开启 AI 字幕功能，请先在管理员设置中启用。"
                        else "AI 字幕尚未完成模型/密钥配置，请在服务端设置中补齐配置。",
                        style = MaterialTheme.typography.bodySmall,
                        color = StatusMissing,
                    )
                }

                if (current.tracks.size > 1) {
                    Text("选择识别音轨", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        current.tracks.forEach { track ->
                            val label = track.label?.takeIf { it.isNotBlank() }
                                ?: listOfNotNull(track.language, track.title, track.codec).joinToString(" · ").ifBlank { "音轨 #${track.index}" }
                            FilterChip(
                                selected = selectedTrack == track.index,
                                onClick = { selectedTrack = track.index },
                                label = { Text(label) },
                            )
                        }
                    }
                }

                current.estimate?.let { est ->
                    val minSec = est.minSeconds
                    val maxSec = est.maxSeconds
                    val range = if (minSec != null && maxSec != null) {
                        "预计耗时：${formatEtaSeconds(minSec)} ~ ${formatEtaSeconds(maxSec)}"
                    } else null
                    val desc = listOfNotNull(range, est.note?.takeIf { it.isNotBlank() }).joinToString(" · ")
                    if (desc.isNotBlank()) {
                        Text(desc, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }

                current.activeJob?.let { job ->
                    Surface(
                        shape = RoundedCornerShape(14.dp),
                        color = MaterialTheme.colorScheme.surfaceContainerHigh,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                StatusPillBadge(
                                    label = job.aisubs?.stage?.label ?: job.status,
                                    accentColor = StatusDownloading,
                                )
                                Text("${job.percent.toInt()}%", style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.Bold)
                            }
                            LinearProgressLabeled(
                                ratio = (job.percent / 100.0).coerceIn(0.0, 1.0),
                                label = job.message?.takeIf { it.isNotBlank() } ?: "正在后台处理语音识别与翻译…",
                                color = StatusDownloading,
                            )
                        }
                    }
                } ?: current.recentJob?.let { recent ->
                    if (!recent.error.isNullOrBlank()) {
                        Text("最近一次任务失败：${recent.error}", style = MaterialTheme.typography.bodySmall, color = StatusMissing)
                    } else if (!recent.message.isNullOrBlank()) {
                        Text("最近任务：${recent.message}", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }

                if (current.existing.isNotEmpty()) {
                    Text("已有 AI 字幕", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
                    current.existing.forEach { sub ->
                        Surface(
                            shape = RoundedCornerShape(12.dp),
                            color = MaterialTheme.colorScheme.surfaceContainerHigh,
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Row(
                                Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 10.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Row(Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Icon(Icons.Default.Subtitles, contentDescription = null, tint = StatusDownloading, modifier = Modifier.size(18.dp))
                                    Text(sub.name.ifBlank { sub.id }, style = MaterialTheme.typography.bodySmall)
                                }
                                if (onSubtitleReady != null) {
                                    TonalActionPill(label = "立即选用", onClick = {
                                        onSubtitleReady(sub.id)
                                        onDismiss()
                                    })
                                } else {
                                    StatusPillBadge(label = "已生成", accentColor = StatusDownloading)
                                }
                            }
                        }
                    }
                }

                val activeAiJob = current.activeJob
                val hasRunningJob = activeAiJob != null &&
                    activeAiJob.status !in subtitleTerminalStates
                Button(
                    enabled = current.enabled && current.configured && !hasRunningJob && !submitting,
                    onClick = {
                        scope.launch {
                            submitting = true
                            error = ""
                            message = ""
                            runCatching { client.services.aiSubsSubmit(bangumiId, episode, file, selectedTrack, episodeKind) }
                                .onSuccess {
                                    message = "已提交 AI 字幕生成任务，正在后台处理"
                                    refreshTick += 1
                                }
                                .onFailure { error = it.userFacingMessage() }
                            submitting = false
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(14.dp),
                ) {
                    Text(
                        when {
                            submitting -> "正在提交…"
                            hasRunningJob -> "任务进行中…"
                            current.existing.isNotEmpty() -> "重新生成 AI 双语字幕"
                            else -> "开始生成 AI 双语字幕"
                        },
                    )
                }
            }

            if (message.isNotBlank()) {
                Text(message, style = MaterialTheme.typography.labelMedium, color = StatusDownloading)
            }
            ErrorBanner(error)
        }
    }
}

/**
 * 硬字幕 OCR 画面文字翻译弹层（对应网页 HardsubDialog）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HardsubTranslateSheet(
    client: AniPlayerClient,
    bangumiId: Int,
    episode: Double,
    file: Int = 0,
    episodeKind: String = "tv",
    onDismiss: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var status by remember(bangumiId, episode, file, episodeKind) { mutableStateOf<HardsubStatus?>(null) }
    var loading by remember(bangumiId, episode, file, episodeKind) { mutableStateOf(true) }
    var submitting by remember(bangumiId, episode, file, episodeKind) { mutableStateOf(false) }
    var refreshTick by remember(bangumiId, episode, file, episodeKind) { mutableStateOf(0) }
    var message by remember(bangumiId, episode, file, episodeKind) { mutableStateOf("") }
    var error by remember(bangumiId, episode, file, episodeKind) { mutableStateOf("") }

    LaunchedEffect(bangumiId, episode, file, episodeKind, refreshTick) {
        var failures = 0
        while (true) {
            runCatching { client.services.hardsubStatus(bangumiId, episode, file, episodeKind) }
                .onSuccess { fetched ->
                    status = fetched
                    error = ""
                    loading = false
                    failures = 0
                    val active = fetched.activeJob
                    val isRunning = active != null && active.status !in subtitleTerminalStates
                    if (!isRunning) return@LaunchedEffect
                }
                .onFailure {
                    loading = false
                    if (status == null) error = it.userFacingMessage()
                    failures += 1
                    if (failures >= 4) return@LaunchedEffect
                }
            delay(3000)
        }
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = if (ThemeState.liquidGlass) Color.Transparent else MaterialTheme.colorScheme.surfaceContainerLow,
    ) {
        Column(
            Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 18.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Icon(Icons.Default.Translate, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                Text("画面文字 OCR 翻译 · ${episodeLabel(episodeKind, episode)}", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            }
            Text(
                "识别视频画面中的硬字幕/屏幕注释并翻译为可切换外挂字幕，适合生肉或无软字幕片源。",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )

            val current = status
            if (loading && current == null) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
                    Text("正在检查画面翻译引擎状态…", style = MaterialTheme.typography.bodySmall)
                }
            } else if (current != null) {
                if (!current.enabled || !current.engineAvailable) {
                    Text(
                        if (!current.enabled) "服务端尚未开启画面文字翻译功能。"
                        else "OCR 画面翻译引擎当前不可用，请检查服务端运行环境。",
                        style = MaterialTheme.typography.bodySmall,
                        color = StatusMissing,
                    )
                }

                if (current.existingOutput) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Icon(Icons.Default.CheckCircle, contentDescription = null, tint = StatusDownloading, modifier = Modifier.size(16.dp))
                        Text("本集已有画面文字翻译结果，可在播放器的字幕列表中选用。", style = MaterialTheme.typography.bodySmall, color = StatusDownloading)
                    }
                }

                current.activeJob?.let { job ->
                    Surface(
                        shape = RoundedCornerShape(14.dp),
                        color = MaterialTheme.colorScheme.surfaceContainerHigh,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                StatusPillBadge(
                                    label = job.hardsub?.stage?.label ?: job.status,
                                    accentColor = StatusDownloading,
                                )
                                Text("${job.percent.toInt()}%", style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.Bold)
                                job.hardsub?.eta?.takeIf { it.isNotBlank() }?.let { eta ->
                                    Text("剩余 $eta", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                            }
                            LinearProgressLabeled(
                                ratio = (job.percent / 100.0).coerceIn(0.0, 1.0),
                                label = job.message?.takeIf { it.isNotBlank() } ?: "正在提取并翻译画面文字…",
                                color = StatusDownloading,
                            )
                        }
                    }
                } ?: current.lastJob?.let { last ->
                    val errText = last.error
                    val resMsg = last.resultMessage
                    if (!errText.isNullOrBlank()) {
                        Text("最近一次任务失败：$errText", style = MaterialTheme.typography.bodySmall, color = StatusMissing)
                    } else if (!resMsg.isNullOrBlank()) {
                        Text(resMsg, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }

                val activeAiJob = current.activeJob
                val hasRunningJob = activeAiJob != null &&
                    activeAiJob.status !in subtitleTerminalStates
                Button(
                    enabled = current.enabled && current.engineAvailable && !hasRunningJob && !submitting,
                    onClick = {
                        scope.launch {
                            submitting = true
                            error = ""
                            message = ""
                            val mode = if (current.existingOutput) "regenerate" else "generate"
                            runCatching { client.services.hardsubSubmit(bangumiId, episode, file, mode, episodeKind) }
                                .onSuccess {
                                    message = "已提交画面文字翻译任务，可在任务页跟踪进度"
                                    refreshTick += 1
                                }
                                .onFailure { error = it.userFacingMessage() }
                            submitting = false
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(14.dp),
                ) {
                    Text(
                        when {
                            submitting -> "正在提交…"
                            hasRunningJob -> "任务进行中…"
                            current.existingOutput -> "重新翻译画面文字"
                            else -> "开始画面文字翻译"
                        },
                    )
                }
            }

            if (message.isNotBlank()) {
                Text(message, style = MaterialTheme.typography.labelMedium, color = StatusDownloading)
            }
            ErrorBanner(error)
        }
    }
}

private val subtitleTerminalStates = setOf("succeeded", "failed", "canceled", "cancelled", "completed")
