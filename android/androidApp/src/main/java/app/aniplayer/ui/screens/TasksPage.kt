package app.aniplayer.ui.screens

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.ui.graphics.luminance
import app.aniplayer.ui.components.HeaderCircleButton
import app.aniplayer.ui.components.SoftIconBadge
import app.aniplayer.ui.components.StatusPillBadge
import app.aniplayer.ui.components.TonalActionPill
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.ErrorOutline
import androidx.compose.material.icons.filled.Refresh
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
import app.aniplayer.shared.model.ActiveDownloadRow
import app.aniplayer.shared.model.Job
import app.aniplayer.shared.model.JobsPayload
import app.aniplayer.ui.components.EmptyState
import app.aniplayer.ui.components.ErrorBanner
import app.aniplayer.ui.components.LinearProgressLabeled
import app.aniplayer.ui.theme.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle

/** Task categories share the existing web status semantics. */
private enum class TaskFilter(val label: String) {
    ALL("全部"), ACTIVE("进行中"), ATTENTION("需关注"), FINISHED("已结束");
    fun matches(status: String): Boolean = when (this) {
        ALL -> true
        ACTIVE -> status in listOf("queued", "running", "canceling")
        ATTENTION -> status in listOf("failed", "waiting_input")
        FINISHED -> status in listOf("succeeded", "canceled")
    }
}

@Composable
fun TasksScreen(
    client: AniPlayerClient,
    canViewRescue: Boolean = false,
    onAttentionCountChanged: (Int) -> Unit = {},
) {
    val scope = rememberCoroutineScope()
    val adaptive = LocalAdaptiveLayout.current
    val pagePadding = adaptive.pageHorizontalPadding
    var jobs by remember(client) { mutableStateOf<List<Job>>(emptyList()) }
    var activeDownloads by remember(client) { mutableStateOf<List<ActiveDownloadRow>>(emptyList()) }
    var rescue by remember(client, canViewRescue) { mutableStateOf(PikPakView()) }
    val rescueTasks = remember(rescue.payload) { rescue.payload?.rows.orEmpty() }
    var loaded by remember(client) { mutableStateOf(false) }
    var hasSnapshot by remember(client) { mutableStateOf(false) }
    var refreshing by remember(client) { mutableStateOf(false) }
    var refreshError by remember(client) { mutableStateOf<String?>(null) }
    var actionError by remember { mutableStateOf<String?>(null) }
    var message by remember { mutableStateOf("") }
    var pendingActions by remember { mutableStateOf<Set<String>>(emptySet()) }
    var taskFilter by rememberSaveable { mutableStateOf(TaskFilter.ALL) }
    var reviewItemId by remember { mutableStateOf<Long?>(null) }
    var traceJob by remember { mutableStateOf<Job?>(null) }
    val notifyAttention by rememberUpdatedState(onAttentionCountChanged)
    fun count(filter: TaskFilter): Int =
        jobs.count { filter.matches(it.status) } + rescueTasks.count { filter.matches(it.filterStatus) }
    val attentionCount = count(TaskFilter.ATTENTION)
    LaunchedEffect(attentionCount) { notifyAttention(attentionCount) }

    suspend fun reload() {
        if (refreshing) return
        refreshing = true
        try {
            coroutineScope {
                if (canViewRescue) launch { rescue = rescue.refresh(client) }
                launch {
                    try {
                        activeDownloads = client.services.activeDownloads().items
                    } catch (cancelled: CancellationException) {
                        throw cancelled
                    } catch (_: Exception) {
                        // Keep the task and cloud queries independent from qB availability.
                    }
                }
                try {
                    val result = client.services.jobs()
                    jobs = result.jobs
                    hasSnapshot = true
                    refreshError = null
                    withContext(Dispatchers.IO) { client.cache.put("jobs:v1", result) }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (failure: Exception) {
                    refreshError = failure.message ?: "网络暂时不可用，请稍后重试"
                }
            }
        } finally {
            loaded = true
            refreshing = false
        }
    }

    // Hydrate before the first refresh; errors never discard already displayed jobs.
    // 5s 轮询用 STARTED 门控（repeatOnLifecycle）：退后台停止打点，回前台立即刷新。
    val jobsPollOwner = LocalLifecycleOwner.current
    LaunchedEffect(client, canViewRescue, jobsPollOwner) {
        // 缓存水合同样走 IO：LazyColumn 出首帧前读盘 + 解析 JSON 不能阻塞主线程。
        withContext(Dispatchers.IO) {
            client.cache.get("jobs:v1", JobsPayload.serializer())
        }?.let { cached ->
            jobs = cached.value.jobs
            hasSnapshot = true
            loaded = true
        }
        jobsPollOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (isActive) {
                reload()
                delay(5_000)
            }
        }
    }

    fun runAction(job: Job, successMessage: String, operation: suspend () -> Unit) {
        if (job.id in pendingActions) return
        pendingActions = pendingActions + job.id
        actionError = null
        message = ""
        scope.launch {
            try {
                operation()
                message = successMessage
                reload()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                actionError = "操作失败：${failure.message ?: "请稍后重试"}"
            } finally {
                pendingActions = pendingActions - job.id
            }
        }
    }

    GlassPage(header = {
        Column(Modifier.statusBarsPadding().padding(horizontal = pagePadding)) {
            Row(Modifier.fillMaxWidth().padding(top = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("后台任务", style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Bold)
                    Text(
                        "离开页面也会继续处理",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(top = 2.dp),
                    )
                }
                HeaderCircleButton(
                    icon = Icons.Default.Refresh,
                    contentDescription = "刷新任务",
                    onClick = { scope.launch { reload() } },
                    enabled = !refreshing,
                    tint = MaterialTheme.colorScheme.secondary,
                )
            }
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState())
                .padding(top = 8.dp, bottom = 8.dp).testTag("task-filters"),
                horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                TaskFilter.entries.forEach { filter ->
                    GlassFilterChip(selected = taskFilter == filter, onClick = { taskFilter = filter },
                        modifier = Modifier.heightIn(min = 44.dp),
                        label = { Text("${filter.label} ${count(filter)}", fontWeight = if (taskFilter == filter) FontWeight.SemiBold else FontWeight.Normal) })
                }
            }
        }
    }) {
        if (!loaded) {
            EmptyState("正在读取任务…", modifier = Modifier.fillMaxSize().padding(top = LocalGlassTop.current))
            return@GlassPage
        }
        if (!hasSnapshot && refreshError != null && rescueTasks.isEmpty() && !rescue.hasSummary) {
            Column(Modifier.fillMaxSize().padding(top = LocalGlassTop.current)) {
                ErrorBanner(refreshError.orEmpty(), Modifier.padding(horizontal = pagePadding))
                EmptyState("暂时无法读取任务", "重新加载", { scope.launch { reload() } },
                    Modifier.fillMaxSize(), illustrationRes = app.aniplayer.R.drawable.tasks_empty)
            }
            return@GlassPage
        }
        val visibleJobs = jobs.filter { taskFilter.matches(it.status) }
        val cloud = rescueTasks.filter { taskFilter.matches(it.filterStatus) }
        val showRescue = cloud.isNotEmpty() || (taskFilter == TaskFilter.ALL && rescue.hasSummary) ||
            (taskFilter != TaskFilter.FINISHED && rescue.stale)
        LazyVerticalGrid(
            columns = GridCells.Fixed(if (adaptive.twoPaneTasks) 2 else 1),
            modifier = Modifier.fillMaxSize().testTag("task-list"),
            horizontalArrangement = Arrangement.spacedBy(adaptive.cardSpacing),
            verticalArrangement = Arrangement.spacedBy(12.dp),
            contentPadding = PaddingValues(
                start = pagePadding,
                end = pagePadding,
                top = LocalGlassTop.current + 12.dp,
                bottom = LocalDockBottom.current + 12.dp,
            ),
        ) {
            if (refreshError != null) {
                item("refresh-error", span = { GridItemSpan(maxLineSpan) }) { ErrorBanner("刷新任务失败：${refreshError.orEmpty()}") }
            }
            if (actionError != null) {
                item("action-error", span = { GridItemSpan(maxLineSpan) }) { ErrorBanner(actionError.orEmpty()) }
            }
            if (message.isNotBlank()) {
                item("action-message", span = { GridItemSpan(maxLineSpan) }) {
                    Text(message, color = MaterialTheme.colorScheme.secondary, style = MaterialTheme.typography.labelMedium)
                }
            }
            if (activeDownloads.isNotEmpty()) {
                item("active-downloads", span = { GridItemSpan(maxLineSpan) }) { ActiveDownloadsCard(activeDownloads) }
            }
            if (showRescue) {
                item("pikpak-rescue", span = { GridItemSpan(maxLineSpan) }) {
                    PikPakRescueCard(
                        view = rescue,
                        rows = cloud,
                        showSummary = taskFilter == TaskFilter.ALL,
                        refreshing = refreshing,
                        reload = { scope.launch { reload() } },
                    )
                }
            }
            item("count", span = { GridItemSpan(maxLineSpan) }) {
                Text("${visibleJobs.size + cloud.size} 个任务", style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            if (visibleJobs.isEmpty() && !showRescue) {
                item("empty", span = { GridItemSpan(maxLineSpan) }) {
                    EmptyState(if (taskFilter == TaskFilter.ALL) "暂时没有后台任务" else "当前分类没有任务",
                        "刷新", { scope.launch { reload() } }, Modifier.fillMaxWidth().heightIn(min = 300.dp),
                        illustrationRes = app.aniplayer.R.drawable.tasks_empty)
                }
            }
            items(visibleJobs, key = { "job-${it.id}" }) { job ->
                val active = job.status in listOf("queued", "running", "canceling")
                val waitingInput = job.status == "waiting_input"
                val pending = job.id in pendingActions
                val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
                val statusLabel = when (job.status) {
                    "queued" -> "等待中"
                    "running" -> "执行中"
                    "waiting_input" -> "等待确认"
                    "succeeded" -> "已完成"
                    "failed" -> "失败"
                    "canceling" -> "取消中"
                    else -> "已取消"
                }
                val statusAccent = when (job.status) {
                    "failed", "waiting_input" -> StatusMissing
                    "succeeded" -> StatusDownloading
                    "running", "queued" -> StatusLanded
                    else -> StatusUpcoming
                }
                val statusText = when (job.status) {
                    "failed", "waiting_input" -> if (dark) androidx.compose.ui.graphics.Color(0xFFF2A5BB) else androidx.compose.ui.graphics.Color(0xFFAE4262)
                    "succeeded" -> if (dark) androidx.compose.ui.graphics.Color(0xFF8BDFB7) else androidx.compose.ui.graphics.Color(0xFF1E7E5F)
                    "running", "queued" -> MaterialTheme.colorScheme.secondary
                    else -> MaterialTheme.colorScheme.onSurfaceVariant
                }
                GlassCard(Modifier.fillMaxWidth().testTag("task-${job.id}")) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                            SoftIconBadge(
                                icon = when (job.status) {
                                    "succeeded" -> Icons.Default.CheckCircle
                                    "failed", "waiting_input" -> Icons.Default.ErrorOutline
                                    else -> Icons.Default.Download
                                },
                                tint = statusText,
                                containerColor = statusAccent.copy(alpha = if (dark) 0.18f else 0.12f),
                                size = 42.dp,
                                iconSize = 21.dp,
                                cornerRadius = 13.dp,
                            )
                            Column(Modifier.weight(1f)) {
                                Text(job.title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold,
                                    maxLines = 2, overflow = TextOverflow.Ellipsis)
                                job.seriesPair?.let { pair ->
                                    val pairTitle = listOf(pair.left, pair.right).filter { it.isNotBlank() }.joinToString(" · ")
                                    if (pairTitle.isNotBlank()) {
                                        Text(pairTitle, style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 2.dp))
                                    }
                                }
                            }
                            StatusPillBadge(
                                label = statusLabel,
                                accentColor = statusAccent,
                                textColor = statusText,
                            )
                        }
                        job.message?.takeIf { it.isNotBlank() }?.let {
                            Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        job.error?.takeIf { it.isNotBlank() && it != job.message }?.let {
                            Text(it, style = MaterialTheme.typography.bodySmall, color = statusText)
                        }
                        if (job.status != "failed" && job.status != "canceled") LinearProgressLabeled(
                            job.percent / 100.0,
                            label = "任务进度 · ${job.percent.toInt()}%",
                            color = if (job.status == "succeeded") StatusDownloading else MaterialTheme.colorScheme.primary,
                        )
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            if (waitingInput && job.type == "series_review" && job.seriesPair != null) {
                                TonalActionPill(
                                    label = "同一系列",
                                    enabled = !pending,
                                    emphasized = true,
                                    modifier = Modifier.heightIn(min = 48.dp),
                                    onClick = {
                                        runAction(job, "已确认为同一系列：${job.title}") {
                                            client.services.resolveSeriesReview(job.seriesPair!!.key, true)
                                        }
                                    },
                                )
                                TonalActionPill(
                                    label = "不是同一系列",
                                    enabled = !pending,
                                    modifier = Modifier.heightIn(min = 48.dp),
                                    onClick = {
                                        runAction(job, "已确认为不同系列：${job.title}") {
                                            client.services.resolveSeriesReview(job.seriesPair!!.key, false)
                                        }
                                    },
                                )
                            } else if (waitingInput && job.mediaItemId != null) {
                                TonalActionPill(
                                    label = "处理刮削确认",
                                    emphasized = true,
                                    modifier = Modifier.heightIn(min = 48.dp),
                                    onClick = { reviewItemId = job.mediaItemId },
                                )
                            } else if (active && job.cancelable) {
                                TonalActionPill(
                                    label = if (pending) "处理中…" else "取消",
                                    enabled = !pending,
                                    modifier = Modifier.heightIn(min = 48.dp),
                                    onClick = {
                                        runAction(job, "已请求取消：${job.title}") { client.services.jobAction(job.id, "cancel") }
                                    },
                                )
                            } else if (active) {
                                Text("安全处理中", style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(vertical = 12.dp))
                            } else {
                                TonalActionPill(
                                    label = if (pending) "处理中…" else "删除",
                                    enabled = !pending,
                                    modifier = Modifier.heightIn(min = 48.dp),
                                    onClick = {
                                        runAction(job, "已删除任务记录：${job.title}") { client.services.jobAction(job.id, "delete") }
                                    },
                                )
                            }
                            if (job.status == "failed" && (job.type == "aisubs" || job.type == "hardsub")) {
                                TonalActionPill(
                                    label = "重试",
                                    enabled = !pending,
                                    emphasized = true,
                                    modifier = Modifier.heightIn(min = 48.dp),
                                    onClick = {
                                        runAction(job, "已提交重试任务：${job.title}") {
                                            if (job.type == "aisubs") client.services.aiSubsRetry(job.id)
                                            else client.services.hardsubRetry(job.id)
                                        }
                                    },
                                )
                            }
                            if (job.type.startsWith("agent_") || job.type == "ai_subscribe") {
                                TonalActionPill(
                                    label = "查看 AI 过程",
                                    modifier = Modifier.heightIn(min = 48.dp),
                                    onClick = { traceJob = job },
                                )
                            }
                        }
                    }
                }
            }
            item("navigation-space", span = { GridItemSpan(maxLineSpan) }) { Spacer(Modifier.navigationBarsPadding().height(4.dp)) }
        }
    }
    reviewItemId?.let { itemId ->
        ScrapeReviewSheet(client = client, itemId = itemId, onDismiss = { reviewItemId = null }, onDone = {
            message = "刮削确认已处理"
            scope.launch { reload() }
        })
    }
    traceJob?.let { target ->
        AgentJobTraceSheet(client = client, job = target, onDismiss = { traceJob = null })
    }
}
