package app.aniplayer.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.ReplacementDownloadRequest
import app.aniplayer.shared.model.ReplacementOptionsPayload
import app.aniplayer.shared.model.ReplacementPreviewPayload
import app.aniplayer.shared.model.replacementTorrentChoices
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.ui.components.formatBytes
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun CloudReplacementBody(
    client: AniPlayerClient,
    bangumiId: Int,
    episode: Double,
    displayEpisode: Double,
    episodeKind: String,
    onBack: () -> Unit,
    onDone: () -> Unit,
    onError: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var options by remember { mutableStateOf<ReplacementOptionsPayload?>(null) }
    var groupId by remember { mutableStateOf<Long?>(null) }
    var inspection by remember { mutableIntStateOf(0) }
    var preview by remember(groupId, inspection) { mutableStateOf<ReplacementPreviewPayload?>(null) }
    var inspectionFailed by remember(groupId, inspection) { mutableStateOf(false) }
    var paths by remember(groupId, inspection) { mutableStateOf<Map<String, String>>(emptyMap()) }
    var allowUnavailable by remember(groupId, inspection) { mutableStateOf(false) }
    var submitting by remember { mutableStateOf(false) }

    LaunchedEffect(bangumiId, episode, episodeKind) {
        try {
            options = client.services.replacementOptions(bangumiId, listOf(episode)).also { payload ->
                groupId = payload.groups.firstOrNull { !it.current && !it.alreadySubscribed }?.id
                    ?: payload.groups.firstOrNull()?.id
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            onError(error.userFacingMessage())
        }
    }

    val request = ReplacementDownloadRequest(
        bangumiId = bangumiId, subgroupId = groupId, episodes = listOf(episode),
        filters = options?.defaultFilters.orEmpty(), episodeKind = episodeKind,
    )
    LaunchedEffect(request, inspection) {
        if (request.subgroupId == null) return@LaunchedEffect
        try {
            preview = client.services.replacementDownload(request.copy(dryRun = true, inspectFiles = true))
                .also { check(it.ok) { it.message ?: "无法读取资源预览" } }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            inspectionFailed = true
            onError(error.userFacingMessage())
        }
    }

    val choices = preview?.let { replacementTorrentChoices(it.torrentFiles, paths, allowUnavailable) }
    val episodeLabel = if (episodeKind == "sp") "SP ${displayEpisode.compact}" else "第 ${displayEpisode.compact} 集"
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text("云端换源 · $episodeLabel", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        if (options == null) Text("正在读取可用字幕组…", style = MaterialTheme.typography.labelMedium)
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            options?.groups.orEmpty().forEach { group ->
                FilterChip(
                    selected = groupId == group.id,
                    onClick = { onError(""); groupId = group.id },
                    enabled = !group.current && !group.alreadySubscribed && !submitting,
                    label = { Text(if (group.current) "${group.name}（当前）" else group.name) },
                    modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
                )
            }
        }
        if (groupId != null && preview == null) {
            if (inspectionFailed) {
                OutlinedButton(onClick = { onError(""); inspection += 1 }) { Text("重读资源预览") }
            } else {
                Text("正在读取种子文件…", style = MaterialTheme.typography.labelMedium)
            }
        }
        preview?.let { result ->
            result.submitted.forEach { source ->
                Text(
                    "预览：#${source.episode.compact} ${source.groupName.orEmpty()} ${source.title.orEmpty()}",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            result.message?.let { Text(it, style = MaterialTheme.typography.labelSmall) }
            result.torrentFiles.filter { !it.unavailable && it.files.size > 1 }.forEach { manifest ->
                Column(Modifier.selectableGroup()) {
                    Text("请选择要下载的视频", fontWeight = FontWeight.SemiBold)
                    manifest.files.forEach { file ->
                        val selected = paths[manifest.token] == file.path
                        Row(
                            Modifier.fillMaxWidth().selectable(
                                selected = selected, enabled = !submitting, role = Role.RadioButton,
                                onClick = { paths = paths + (manifest.token to file.path) },
                            ).sizeIn(minHeight = 48.dp).padding(vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            RadioButton(selected = selected, enabled = !submitting, onClick = null)
                            Column(Modifier.weight(1f)) {
                                Text(file.path, style = MaterialTheme.typography.bodyMedium)
                                Text(formatBytes(file.size.toDouble()), style = MaterialTheme.typography.labelSmall)
                            }
                        }
                    }
                }
            }
            if (result.torrentFiles.any { it.unavailable }) {
                Text("暂时无法读取种子文件列表。继续后会按种子默认设置下载，可能下载多个视频。")
                Row(
                    Modifier.fillMaxWidth().toggleable(
                        value = allowUnavailable, enabled = !submitting, role = Role.Checkbox,
                        onValueChange = { allowUnavailable = it },
                    ).sizeIn(minHeight = 48.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Checkbox(
                        checked = allowUnavailable,
                        onCheckedChange = null,
                        enabled = !submitting,
                    )
                    Text("仍使用种子默认下载设置")
                }
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
            OutlinedButton(onClick = onBack, enabled = !submitting, modifier = Modifier.weight(1f)) { Text("返回") }
            Button(
                enabled = groupId != null && !submitting && preview?.submitted?.isNotEmpty() == true && choices != null,
                onClick = {
                    val confirmedChoices = choices ?: return@Button
                    submitting = true
                    onError("")
                    scope.launch {
                        try {
                            val result = client.services.replacementDownload(
                                request.copy(fastReturn = true, torrentChoices = confirmedChoices),
                            )
                            check(result.ok) { result.message ?: "换源提交失败" }
                            onDone()
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (error: Exception) {
                            preview = null
                            inspectionFailed = true
                            onError(error.userFacingMessage())
                        } finally {
                            submitting = false
                        }
                    }
                },
                modifier = Modifier.weight(1f),
            ) { Text(if (submitting) "提交中…" else "提交换源") }
        }
    }
}
