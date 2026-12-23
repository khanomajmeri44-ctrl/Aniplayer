package app.aniplayer.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Download
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.AniPlayerException
import app.aniplayer.shared.model.PikPakFailure
import app.aniplayer.shared.model.PikPakRescuePayload
import app.aniplayer.shared.model.PikPakRescueTask
import app.aniplayer.ui.components.LinearProgressLabeled
import app.aniplayer.ui.components.SoftIconBadge
import app.aniplayer.ui.components.TonalActionPill
import app.aniplayer.ui.components.formatBytes
import app.aniplayer.ui.components.formatTime
import app.aniplayer.ui.theme.GlassCard
import kotlinx.coroutines.CancellationException

internal data class PikPakView(val payload: PikPakRescuePayload? = null, val stale: Boolean = false) {
    val hasSummary: Boolean get() = payload?.hasCleanupSummary == true

    suspend fun refresh(client: AniPlayerClient): PikPakView = try {
        val result = client.services.pikPakRescueTasks()
        if (result.ok) PikPakView(result) else copy(stale = true)
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (error: AniPlayerException.Http) {
        // Never keep file names visible after access was revoked.
        if (error.status == 401 || error.status == 403) PikPakView() else copy(stale = true)
    } catch (_: Exception) {
        copy(stale = true)
    }
}

private fun PikPakFailure.stageLabel(): String = when (stage) {
    "submit" -> "提交任务"
    "poll" -> "查询进度"
    "cloud" -> "云端下载"
    "retrieve" -> "取回本地"
    "cleanup" -> "云端清理"
    else -> "需关注"
}

private fun PikPakFailure.retryLabel(): String = when (retry) {
    "cycle" -> "下一轮自动重试"
    "recovery" -> "网络恢复后再试一次"
    "conditional" -> "冷却结束后，仅当本地下载仍停滞时重试"
    "manual" -> "已达重试上限，请检查后再试"
    "tomorrow" -> "明天额度重置后自动重试"
    "paused" -> "自动救种已关闭"
    else -> "请检查任务状态"
}

private fun transferMeta(row: PikPakRescueTask): String = buildList {
    add("${row.progress.toInt().coerceIn(0, 100)}%")
    if (row.queuePosition > 0) add("排队第 ${row.queuePosition} 位")
    if (row.downloadSpeed > 0) add("${formatBytes(row.downloadSpeed)}/s")
    if (row.etaSeconds > 0) add("剩余 ${formatTime(row.etaSeconds.toDouble())}")
    if (row.size > 0) add("${formatBytes(row.completedSize.toDouble())} / ${formatBytes(row.size.toDouble())}")
}.joinToString(" · ")

@Composable
private fun PikPakRow(row: PikPakRescueTask) {
    val colors = MaterialTheme.colorScheme
    val type = MaterialTheme.typography
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(row.name, style = type.bodyMedium, fontWeight = FontWeight.SemiBold,
            maxLines = 3, overflow = TextOverflow.Ellipsis)
        if (row.needsAttention) {
            val failure = row.failure
            val reason = failure?.message?.takeIf(String::isNotBlank)
                ?: row.phaseLabel.ifBlank { "PikPak 未能完成操作" }
            Text(listOfNotNull(failure?.stageLabel(), reason).joinToString(" · "),
                color = colors.error, style = type.bodySmall, fontWeight = FontWeight.SemiBold)
            if (failure != null) {
                val kept = when {
                    failure.stage == "cleanup" -> "本地视频已保留"
                    failure.stage == "retrieve" && failure.code != "missing_source" -> "云端原件已保留"
                    else -> null
                }
                Text(listOfNotNull(failure.retryLabel(), kept).joinToString(" · "),
                    style = type.labelSmall, color = colors.onSurfaceVariant)
            }
        } else {
            Text(row.phaseLabel, style = type.labelMedium, color = colors.secondary)
            LinearProgressLabeled((row.progress / 100.0).coerceIn(0.0, 1.0), label = transferMeta(row),
                modifier = Modifier.testTag("pikpak-progress"))
        }
    }
}

@Composable
private fun PikPakGroup(rows: List<PikPakRescueTask>, label: String) {
    if (rows.isEmpty()) return
    var limit by rememberSaveable(label) { mutableIntStateOf(5) }
    Text("$label · ${rows.size}", style = MaterialTheme.typography.labelMedium,
        fontWeight = FontWeight.SemiBold, color = MaterialTheme.colorScheme.onSurfaceVariant)
    rows.take(limit).forEachIndexed { index, row ->
        if (index > 0) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = .5f))
        PikPakRow(row)
    }
    if (rows.size > 5) {
        TonalActionPill(
            label = if (limit >= rows.size) "收起" else "再显示 ${minOf(5, rows.size - limit)} 项",
            onClick = { limit = if (limit >= rows.size) 5 else limit + 5 },
            modifier = Modifier.heightIn(min = 48.dp),
        )
    }
}

@Composable
internal fun PikPakRescueCard(
    view: PikPakView,
    rows: List<PikPakRescueTask>,
    showSummary: Boolean,
    refreshing: Boolean,
    reload: () -> Unit,
) {
    val data = view.payload
    val colors = MaterialTheme.colorScheme
    val type = MaterialTheme.typography
    val (issues, active) = rows.partition { it.needsAttention }
    GlassCard(Modifier.fillMaxWidth().testTag("pikpak-rescue")) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                SoftIconBadge(icon = Icons.Default.Download, size = 36.dp, iconSize = 18.dp, cornerRadius = 11.dp)
                Column(Modifier.weight(1f)) {
                    Text("PikPak 救种", style = type.titleMedium, fontWeight = FontWeight.Bold)
                    if (data?.rollingEnabled != null) {
                        val mode = when {
                            !data.enabled -> "自动救种已关闭"
                            data.rollingEnabled == true -> "自动滚动下载"
                            else -> "保留云端视频"
                        }
                        Text(mode, style = type.labelMedium, color = colors.secondary)
                    }
                }
            }
            if (view.stale) {
                Text(if (data == null) "暂时无法读取 PikPak 任务" else "刷新失败，暂时显示上次读取的进度",
                    style = type.bodySmall, color = colors.error)
                TonalActionPill(label = "重新加载 PikPak", onClick = reload, enabled = !refreshing,
                    modifier = Modifier.heightIn(min = 48.dp))
            }
            if (issues.any { it.failure?.code == "storage_full" }) {
                Text("PikPak 云存储空间不足。请检查云盘和回收站，移入回收站仍会占用空间。",
                    style = type.bodySmall, color = colors.onErrorContainer,
                    modifier = Modifier.fillMaxWidth().background(colors.errorContainer, RoundedCornerShape(14.dp))
                        .padding(12.dp))
            }
            PikPakGroup(issues, "需关注")
            PikPakGroup(active, "进行中")
            if (data != null) {
                if (data.enabled && data.rollingEnabled == true) {
                    Text("只处理开启后新建的任务。完整下载并校验后，永久删除对应云端视频，继续下一批。",
                        style = type.bodySmall, color = colors.onSurfaceVariant)
                }
                if (showSummary && data.hasCleanupSummary) {
                    Text(buildList {
                        if (data.cleanupPending > 0) add("待核对 ${data.cleanupPending} 项")
                        if (data.releasedVideos > 0) add("已清理 ${data.releasedVideos} 个云端视频")
                    }.joinToString(" · "), style = type.labelMedium, color = colors.secondary)
                }
            }
        }
    }
}
