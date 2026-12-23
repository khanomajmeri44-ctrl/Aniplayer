package app.aniplayer.ui.screens

import androidx.compose.foundation.background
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
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.ErrorOutline
import androidx.compose.material.icons.filled.HourglassTop
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.ActiveDownloadRow
import app.aniplayer.shared.model.AgentJobTracePayload
import app.aniplayer.shared.model.Job
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.ui.components.ErrorBanner
import app.aniplayer.ui.components.LinearProgressLabeled
import app.aniplayer.ui.components.SoftIconBadge
import app.aniplayer.ui.components.StatusPillBadge
import app.aniplayer.ui.components.formatBytes
import app.aniplayer.ui.components.formatTime
import app.aniplayer.ui.theme.GlassCard
import app.aniplayer.ui.theme.GlassModalBottomSheet as ModalBottomSheet
import app.aniplayer.ui.theme.StatusDownloading
import app.aniplayer.ui.theme.StatusLanded
import app.aniplayer.ui.theme.StatusMissing
import app.aniplayer.ui.theme.ThemeState
import app.aniplayer.ui.theme.liquidGlass
import kotlinx.coroutines.delay

/** 活跃 qBittorrent 下载总览卡片（对应网页 TasksPage 顶部正在下载总览）。 */
@Composable
internal fun ActiveDownloadsCard(rows: List<ActiveDownloadRow>) {
    val totalSpeed = rows.sumOf { it.progress.downloadSpeed }
    GlassCard(Modifier.fillMaxWidth().testTag("active-downloads")) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                SoftIconBadge(
                    icon = Icons.Default.Download,
                    size = 36.dp,
                    iconSize = 18.dp,
                    cornerRadius = 11.dp,
                )
                Column(Modifier.weight(1f)) {
                    Text("正在下载", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    if (totalSpeed > 0) {
                        Text(
                            "总速度 ${formatBytes(totalSpeed)}/s",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.secondary,
                        )
                    }
                }
                Text(
                    "${rows.size} 项",
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.secondary,
                    modifier = Modifier
                        .clip(RoundedCornerShape(50))
                        .background(MaterialTheme.colorScheme.secondaryContainer)
                        .padding(horizontal = 8.dp, vertical = 3.dp),
                )
            }
            rows.forEach { row ->
                val epLabel = (row.displayEpisode ?: row.episode)?.let { "第 ${it.compact} 集" }
                val headline = listOfNotNull(row.title.takeIf { it.isNotBlank() }, epLabel).joinToString(" · ")
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            headline.ifBlank { "番剧 #${row.bangumiId}" },
                            Modifier.weight(1f),
                            style = MaterialTheme.typography.bodySmall,
                            fontWeight = FontWeight.Medium,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        if (row.waiting) {
                            StatusPillBadge(label = "排队中", accentColor = MaterialTheme.colorScheme.secondary)
                        } else {
                            Text(
                                "${row.progress.percent.toInt()}%",
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = FontWeight.Bold,
                                color = StatusDownloading,
                            )
                        }
                    }
                    LinearProgressLabeled(
                        ratio = row.progress.ratio.coerceIn(0.0, 1.0),
                        label = "下载进度",
                        color = StatusDownloading,
                    )
                    val meta = buildList {
                        if (row.progress.downloadSpeed > 0) add("${formatBytes(row.progress.downloadSpeed)}/s")
                        row.progress.etaSeconds?.takeIf { it > 0 }?.let { add("剩余 ${formatTime(it)}") }
                        if (row.waiting) add("等待下载槽位")
                    }.joinToString(" · ")
                    if (meta.isNotBlank()) {
                        Text(meta, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }
    }
}

/** AI 找番 / 下载 / 订阅任务执行过程追踪弹层（对应网页 AgentJobTraceModal）。 */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
internal fun AgentJobTraceSheet(
    client: AniPlayerClient,
    job: Job,
    onDismiss: () -> Unit,
) {
    var trace by remember(job.id) { mutableStateOf<AgentJobTracePayload?>(null) }
    var loading by remember(job.id) { mutableStateOf(true) }
    var error by remember(job.id) { mutableStateOf("") }

    LaunchedEffect(job.id) {
        var failures = 0
        while (true) {
            runCatching { client.services.agentJobTrace(job.id) }
                .onSuccess { fetched ->
                    trace = fetched
                    loading = false
                    failures = 0
                    val status = fetched.run?.status?.ifBlank { fetched.job.status } ?: fetched.job.status
                    if (status !in setOf("queued", "running", "canceling")) return@LaunchedEffect
                }
                .onFailure {
                    loading = false
                    if (trace == null) error = it.userFacingMessage()
                    failures += 1
                    if (failures >= 4) return@LaunchedEffect
                }
            delay(2500)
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
                Text(
                    job.title.ifBlank { "AI 任务执行过程" },
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }

            if (loading && trace == null) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
                    Text("正在读取 AI 执行轨迹…", style = MaterialTheme.typography.bodySmall)
                }
            } else if (error.isNotBlank()) {
                ErrorBanner(error)
            } else {
                val data = trace
                val run = data?.run
                val proposal = data?.proposal

                run?.query?.takeIf { it.isNotBlank() }?.let { query ->
                    Surface(
                        shape = RoundedCornerShape(12.dp),
                        color = MaterialTheme.colorScheme.surfaceContainerHigh,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text("请求内容", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            Text(query, style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }

                run?.retrievalStats?.toolCalls?.takeIf { it.isNotEmpty() }?.let { calls ->
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        calls.entries.forEach { (tool, count) ->
                            StatusPillBadge(label = "$tool × $count", accentColor = MaterialTheme.colorScheme.secondary)
                        }
                    }
                }

                run?.steps?.takeIf { it.isNotEmpty() }?.let { steps ->
                    Text("执行步骤", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    steps.forEach { step ->
                        val icon = when (step.status) {
                            "done", "succeeded" -> Icons.Default.CheckCircle
                            "failed", "error" -> Icons.Default.ErrorOutline
                            else -> Icons.Default.HourglassTop
                        }
                        val tint = when (step.status) {
                            "done", "succeeded" -> StatusDownloading
                            "failed", "error" -> StatusMissing
                            else -> StatusDownloading
                        }
                        Row(verticalAlignment = Alignment.Top, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Icon(icon, contentDescription = null, tint = tint, modifier = Modifier.padding(top = 2.dp).size(16.dp))
                            Column(Modifier.weight(1f)) {
                                Text(step.title.ifBlank { step.id }, style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.SemiBold)
                                if (step.detail.isNotBlank()) {
                                    Text(step.detail, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                            }
                        }
                    }
                }

                proposal?.sourceAudit?.takeIf { it.isNotEmpty() }?.let { audits ->
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.45f))
                    Text("片源核验记录", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    audits.forEach { audit ->
                        Surface(
                            shape = RoundedCornerShape(10.dp),
                            color = MaterialTheme.colorScheme.surfaceContainerHigh,
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Text(audit.source, style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                                    StatusPillBadge(
                                        label = buildString {
                                            append(audit.status.ifBlank { "已查" })
                                            audit.candidates?.let { append(" · $it 项") }
                                        },
                                        accentColor = MaterialTheme.colorScheme.secondary,
                                    )
                                }
                                if (audit.detail.isNotBlank()) {
                                    Text(audit.detail, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                            }
                        }
                    }
                }

                run?.answer?.takeIf { it.isNotBlank() }?.let { answer ->
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.45f))
                    Text("结论回复", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    Text(answer, style = MaterialTheme.typography.bodySmall)
                }

                val errMsg = run?.error?.takeIf { it.isNotBlank() } ?: data?.job?.error?.takeIf { it.isNotBlank() }
                if (!errMsg.isNullOrBlank()) {
                    Text("错误：$errMsg", style = MaterialTheme.typography.bodySmall, color = StatusMissing)
                }

                run?.log?.takeIf { it.isNotEmpty() }?.let { logs ->
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.45f))
                    Text("检索与思考日志（${logs.size}）", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    logs.takeLast(40).forEach { line ->
                        val prefix = if (line.kind.isNotBlank()) "[${line.kind}] " else ""
                        Text(
                            "$prefix${line.text}",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            Spacer(Modifier.height(4.dp))
        }
    }
}
