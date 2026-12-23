package app.aniplayer.ui.components.agentui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.DeleteOutline
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Psychology
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.R
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.AddAgentUserMemoryRequest
import app.aniplayer.shared.model.AgentLogLine
import app.aniplayer.shared.model.AgentRun
import app.aniplayer.shared.model.AgentStage
import app.aniplayer.shared.model.AgentTokenUsage
import app.aniplayer.shared.model.AgentUserMemoryEntry
import app.aniplayer.ui.components.cardHairlineBorder
import app.aniplayer.ui.screens.AgentMarkdownText
import app.aniplayer.ui.theme.GlassSurface
import app.aniplayer.ui.theme.LightBlue
import app.aniplayer.ui.theme.ThemeState
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.max

/**
 * 格式化运行耗时（与 Web 端 formatElapsed 对齐）。
 */
internal fun formatAgentElapsed(seconds: Long): String {
    if (seconds <= 0L) return ""
    val mins = seconds / 60L
    val rem = seconds % 60L
    return if (mins > 0L) "${mins} 分 ${rem.toString().padStart(2, '0')} 秒" else "${rem} 秒"
}

/** 将本轮 Token 消耗格式化为紧凑标签（含 GLM 缓存与推理明细）。 */
internal fun formatAgentTokenUsage(usage: AgentTokenUsage?): String {
    if (usage == null || usage.totalTokens <= 0) return ""
    fun fmt(n: Int): String = String.format(Locale.US, "%,d", n.coerceAtLeast(0))
    val extras = buildList {
        usage.cachedTokens?.takeIf { it > 0 }?.let { add("缓存 ${fmt(it)}") }
        usage.reasoningTokens?.takeIf { it > 0 }?.let { add("推理 ${fmt(it)}") }
    }
    val base = "Token ${fmt(usage.totalTokens)}（入 ${fmt(usage.promptTokens)} / 出 ${fmt(usage.completionTokens)}）"
    return if (extras.isEmpty()) base else "$base · ${extras.joinToString(" · ")}"
}

/**
 * 解析 render_ui `navigate(path)` 内部路由：
 * - `/library/<id>` 或 `/watch/<id>` -> 本地详情页
 * - `/library`, `/discover`, `/tasks`, `/account` -> 切换对应主 Tab
 */
internal sealed class AgentInternalRoute {
    data class LibraryDetail(val bangumiId: Int) : AgentInternalRoute()
    data class Tab(val name: String) : AgentInternalRoute()
    data object Unknown : AgentInternalRoute()
}

private val LIBRARY_ID_REGEX = Regex("^/(?:library|watch)/(\\d+)(?:[/?#].*)?$")

internal fun parseAgentInternalRoute(path: String): AgentInternalRoute {
    val clean = path.trim()
    LIBRARY_ID_REGEX.matchEntire(clean)?.groupValues?.getOrNull(1)?.toIntOrNull()?.let { id ->
        if (id > 0) return AgentInternalRoute.LibraryDetail(id)
    }
    val head = clean.substringBefore('?').substringBefore('#').trimEnd('/')
    return when (head) {
        "", "/library" -> AgentInternalRoute.Tab("library")
        "/discover" -> AgentInternalRoute.Tab("discover")
        "/tasks", "/jobs" -> AgentInternalRoute.Tab("tasks")
        "/account", "/settings", "/me" -> AgentInternalRoute.Tab("account")
        else -> AgentInternalRoute.Unknown
    }
}

/**
 * 运行中的小寻直播面板：
 * - 实时状态文案 + 耗时计时器
 * - 阶段结论时间线 (`kind == "stage"`)
 * - 流式 Markdown 回答预览 (`stream_answer`)
 * - 流式 & 已落盘可视化卡片 (`ui` + `ui_stream`)
 * - 可折叠实时检索日志 (`log`)
 */
@Composable
fun AgentLiveRunPanel(
    run: AgentRun?,
    submitting: Boolean,
    handlers: AgentUiActionHandlers,
    modifier: Modifier = Modifier,
) {
    val scheme = MaterialTheme.colorScheme
    val result = run?.result
    val visibleLog = remember(result?.log) {
        result?.log.orEmpty().filter { it.kind != "think" && it.text.isNotBlank() }
    }
    val liveStages = remember(visibleLog) { visibleLog.filter { it.kind == "stage" || it.kind == "steering" } }
    val lastLive = visibleLog.lastOrNull()
    val streamAnswer = if (submitting) "" else result?.streamAnswer.orEmpty()
    val liveDocs = if (submitting) emptyList() else result?.ui.orEmpty()
    val liveStream = if (submitting) null else result?.uiStream

    var nowEpochSec by remember(run?.id) { mutableLongStateOf(System.currentTimeMillis() / 1000L) }
    LaunchedEffect(run?.id, submitting) {
        while (true) {
            nowEpochSec = System.currentTimeMillis() / 1000L
            delay(1_000)
        }
    }
    val elapsedSec = run?.createdAt?.takeIf { it > 0.0 }?.let { created ->
        max(0L, nowEpochSec - created.toLong())
    } ?: 0L
    val elapsedLabel = formatAgentElapsed(elapsedSec)

    val statusText = when {
        submitting -> "正在提交…"
        run?.status == "composing" -> "正在整理回答…"
        lastLive != null -> lastLive.text
        run?.status == "planning" -> "正在规划检索…"
        else -> "正在检索与核验…"
    }

    var logExpanded by remember(run?.id) { mutableStateOf(false) }

    Row(modifier = modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
        Image(
            painter = painterResource(R.drawable.ai_mascot),
            contentDescription = null,
            contentScale = ContentScale.Crop,
            modifier = Modifier.size(30.dp).clip(CircleShape),
        )
        Column(
            modifier = Modifier
                .weight(1f)
                .padding(start = 8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            // 实时状态胶囊
            GlassSurface(
                cornerRadius = 18.dp,
                shape = RoundedCornerShape(6.dp, 18.dp, 18.dp, 18.dp),
                fallbackColor = scheme.surface,
                fallbackBorder = cardHairlineBorder(0.65f),
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier.padding(horizontal = 13.dp, vertical = 10.dp),
                ) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(14.dp),
                        strokeWidth = 2.dp,
                        color = scheme.secondary,
                    )
                    Text(
                        statusText,
                        style = MaterialTheme.typography.bodySmall,
                        color = scheme.onSurfaceVariant,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false),
                    )
                    val liveUsage = run?.result?.usage
                    if (liveUsage != null && liveUsage.totalTokens > 0) {
                        Text(
                            "Token ${String.format(Locale.US, "%,d", liveUsage.totalTokens)}",
                            style = MaterialTheme.typography.labelSmall,
                            color = scheme.onSurfaceVariant.copy(alpha = 0.78f),
                        )
                    }
                    if (elapsedLabel.isNotEmpty()) {
                        Text(
                            elapsedLabel,
                            style = MaterialTheme.typography.labelSmall,
                            color = scheme.secondary,
                        )
                    }
                }
            }

            // 阶段结论实时时间线
            if (liveStages.isNotEmpty()) {
                Surface(
                    shape = RoundedCornerShape(14.dp),
                    color = scheme.surfaceContainerLow.copy(alpha = 0.72f),
                    border = BorderStroke(0.75.dp, scheme.outlineVariant.copy(alpha = 0.5f)),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(
                        modifier = Modifier.padding(horizontal = 11.dp, vertical = 8.dp),
                        verticalArrangement = Arrangement.spacedBy(5.dp),
                    ) {
                        liveStages.forEachIndexed { idx, line ->
                            val isLatest = idx == liveStages.lastIndex
                            val isSteering = line.kind == "steering"
                            Row(
                                verticalAlignment = Alignment.Top,
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                Icon(
                                    Icons.Default.Check,
                                    contentDescription = null,
                                    tint = if (isSteering || isLatest) scheme.secondary else scheme.onSurfaceVariant.copy(alpha = 0.7f),
                                    modifier = Modifier.padding(top = 2.dp).size(13.dp),
                                )
                                Text(
                                    line.text,
                                    style = MaterialTheme.typography.labelSmall,
                                    fontWeight = if (isSteering || isLatest) FontWeight.SemiBold else FontWeight.Normal,
                                    color = if (isSteering) scheme.secondary else if (isLatest) scheme.onSurface else scheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                }
            }

            // 流式回答正文预览
            if (streamAnswer.isNotBlank()) {
                val pulse = rememberInfiniteTransition(label = "streamCursor").animateFloat(
                    initialValue = 0.2f,
                    targetValue = 1f,
                    animationSpec = infiniteRepeatable(tween(650), RepeatMode.Reverse),
                    label = "cursorAlpha",
                )
                GlassSurface(
                    cornerRadius = 18.dp,
                    shape = RoundedCornerShape(14.dp),
                    fallbackColor = scheme.surface,
                    fallbackBorder = BorderStroke(0.75.dp, LightBlue.copy(alpha = 0.4f)),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(modifier = Modifier.padding(horizontal = 13.dp, vertical = 10.dp)) {
                        AgentMarkdownText(streamAnswer)
                        Spacer(Modifier.height(4.dp))
                        Box(
                            Modifier
                                .width(8.dp)
                                .height(12.dp)
                                .alpha(pulse.value)
                                .clip(RoundedCornerShape(2.dp))
                                .background(LightBlue),
                        )
                    }
                }
            }

            // 流式 + 已生成可视化卡片
            if (liveDocs.isNotEmpty() || !liveStream?.arguments.isNullOrBlank()) {
                AgentUiArtifactList(
                    documents = liveDocs,
                    stream = liveStream,
                    runId = run?.id,
                    handlers = handlers,
                )
            }

            // 可折叠实时检索过程
            if (visibleLog.isNotEmpty()) {
                AgentCollapsibleLog(
                    title = if (elapsedLabel.isNotEmpty()) "当前进展 · 已进行 $elapsedLabel" else "当前进展 · ${visibleLog.size} 步",
                    log = visibleLog,
                    expanded = logExpanded,
                    onToggle = { logExpanded = !logExpanded },
                )
            }
        }
    }
}

/**
 * 从助手回复文本中通用提取可一键复制的资源链接（磁力 / .torrent / ed2k / 夸克分享链接）。
 */
internal data class CopyableResource(
    val kind: String,
    val value: String,
    val label: String,
    val detail: String? = null,
)

private val RESOURCE_LINK_REGEX = Regex(
    "(magnet:\\?xt=urn:[^\\s`\"'<>()\\[\\]]+|ed2k://\\|file\\|[^\\s`\"'<>()\\[\\]]+|https?://[^\\s`\"'<>()\\[\\]]+\\.torrent(?:\\?[^\\s`\"'<>()\\[\\]]*)?|https?://pan\\.quark\\.cn/s/[A-Za-z0-9_-]+(?:\\?[^\\s`\"'<>()\\[\\]]*)?)",
    RegexOption.IGNORE_CASE,
)
private val BTIH_REGEX = Regex("btih:([0-9a-zA-Z]{32,40})", RegexOption.IGNORE_CASE)
private val DN_REGEX = Regex("[?&]dn=([^&]+)", RegexOption.IGNORE_CASE)

internal fun extractCopyableResources(content: String, limit: Int = 8): List<CopyableResource> {
    if (content.isBlank()) return emptyList()
    val seen = LinkedHashSet<String>()
    val raw = mutableListOf<Triple<String, String, String?>>()
    for (match in RESOURCE_LINK_REGEX.findAll(content)) {
        val cleaned = match.groupValues[1].trimEnd('.', ',', ';', '!', '?', '。', '，', '；', '！', '？', '、')
        if (cleaned.isEmpty()) continue
        val low = cleaned.lowercase()
        val dedupKey = if (low.startsWith("magnet:")) {
            BTIH_REGEX.find(cleaned)?.groupValues?.getOrNull(1)?.lowercase() ?: low
        } else {
            cleaned
        }
        if (!seen.add(dedupKey)) continue
        val kind = when {
            low.startsWith("magnet:") -> "magnet"
            low.startsWith("ed2k:") -> "ed2k"
            low.contains("pan.quark.cn/s/") -> "quark"
            else -> "torrent"
        }
        val detail = if (kind == "magnet") {
            DN_REGEX.find(cleaned)?.groupValues?.getOrNull(1)?.let { encoded ->
                runCatching { java.net.URLDecoder.decode(encoded, "UTF-8").trim() }
                    .getOrNull()
                    ?.takeIf { it.isNotEmpty() }
                    ?.let { if (it.length > 30) it.take(29) + "…" else it }
            }
        } else null
        raw.add(Triple(kind, cleaned, detail))
        if (raw.size >= limit) break
    }
    val totals = raw.groupingBy { it.first }.eachCount()
    val counters = mutableMapOf<String, Int>()
    return raw.map { (kind, value, detail) ->
        val idx = (counters[kind] ?: 0) + 1
        counters[kind] = idx
        val base = when (kind) {
            "magnet" -> "复制磁力链接"
            "torrent" -> "复制种子链接"
            "ed2k" -> "复制电驴链接"
            else -> "复制夸克链接"
        }
        val label = if ((totals[kind] ?: 1) > 1) "$base #$idx" else base
        CopyableResource(kind = kind, value = value, label = label, detail = detail)
    }
}

/**
 * 已完成助手消息下方的 harness 详情区：资源快捷复制 + 单行紧凑元数据胶囊（复制 / 阶段结论 / 检索过程 / 模型）。
 * 折叠态保持极低视觉占比，不抢最终回答的焦点；点击任意胶囊后在下方展开明细。
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun AgentMessageDetailsSection(
    content: String,
    stages: List<AgentStage>,
    log: List<AgentLogLine>,
    modelUsed: String?,
    modelMode: String?,
    usage: AgentTokenUsage? = null,
    onCopyMessage: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val scheme = MaterialTheme.colorScheme
    val visibleLog = remember(log) { log.filter { it.kind != "think" && it.text.isNotBlank() } }
    val validStages = remember(stages) { stages.filter { it.text.isNotBlank() } }
    val copyableResources = remember(content) { extractCopyableResources(content) }
    var stagesOpen by remember { mutableStateOf(false) }
    var logOpen by remember { mutableStateOf(false) }
    var copied by remember { mutableStateOf(false) }
    var copiedResourceKey by remember { mutableStateOf("") }

    LaunchedEffect(copied) {
        if (copied) {
            delay(1_800)
            copied = false
        }
    }
    LaunchedEffect(copiedResourceKey) {
        if (copiedResourceKey.isNotEmpty()) {
            delay(1_800)
            copiedResourceKey = ""
        }
    }

    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        if (copyableResources.isNotEmpty()) {
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                copyableResources.forEachIndexed { idx, res ->
                    val key = "$idx:${res.value}"
                    val isCopied = copiedResourceKey == key
                    Surface(
                        onClick = {
                            onCopyMessage(res.value)
                            copiedResourceKey = key
                        },
                        shape = RoundedCornerShape(10.dp),
                        color = if (isCopied) {
                            Color(0xFF2E9B6E).copy(alpha = 0.14f)
                        } else {
                            scheme.primaryContainer.copy(alpha = 0.42f)
                        },
                        border = BorderStroke(
                            0.75.dp,
                            if (isCopied) Color(0xFF2E9B6E).copy(alpha = 0.45f) else scheme.primary.copy(alpha = 0.38f),
                        ),
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 9.dp, vertical = 5.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(5.dp),
                        ) {
                            Icon(
                                if (isCopied) Icons.Default.Check else Icons.Default.ContentCopy,
                                contentDescription = res.label,
                                tint = if (isCopied) Color(0xFF1F7A54) else scheme.secondary,
                                modifier = Modifier.size(13.dp),
                            )
                            Text(
                                if (isCopied) "已复制" else res.label,
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = FontWeight.SemiBold,
                                color = if (isCopied) Color(0xFF1F7A54) else scheme.onSurface,
                                maxLines = 1,
                            )
                            if (!isCopied && !res.detail.isNullOrBlank()) {
                                Text(
                                    res.detail,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = scheme.onSurfaceVariant,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                        }
                    }
                }
            }
        }

        // 单行极简元数据胶囊栏：复制 / 阶段结论 / 检索过程 / 模型，折叠态不占整行卡片空间。
        FlowRow(
            modifier = Modifier.fillMaxWidth().padding(top = 1.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            if (content.isNotBlank()) {
                Surface(
                    onClick = {
                        onCopyMessage(content)
                        copied = true
                    },
                    shape = RoundedCornerShape(8.dp),
                    color = Color.Transparent,
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 3.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(3.dp),
                    ) {
                        Icon(
                            if (copied) Icons.Default.Check else Icons.Default.ContentCopy,
                            contentDescription = "复制回答",
                            tint = if (copied) scheme.secondary else scheme.onSurfaceVariant.copy(alpha = 0.78f),
                            modifier = Modifier.size(12.dp),
                        )
                        Text(
                            if (copied) "已复制" else "复制",
                            style = MaterialTheme.typography.labelSmall,
                            color = if (copied) scheme.secondary else scheme.onSurfaceVariant.copy(alpha = 0.78f),
                        )
                    }
                }
            }
            if (validStages.isNotEmpty()) {
                Surface(
                    onClick = { stagesOpen = !stagesOpen },
                    shape = RoundedCornerShape(8.dp),
                    color = if (stagesOpen) scheme.surfaceContainerHigh.copy(alpha = 0.65f) else Color.Transparent,
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 3.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        Text(
                            "阶段结论 · ${validStages.size}",
                            style = MaterialTheme.typography.labelSmall,
                            color = scheme.onSurfaceVariant.copy(alpha = if (stagesOpen) 1f else 0.76f),
                        )
                        Icon(
                            if (stagesOpen) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                            contentDescription = null,
                            tint = scheme.onSurfaceVariant.copy(alpha = 0.76f),
                            modifier = Modifier.size(13.dp),
                        )
                    }
                }
            }
            if (visibleLog.isNotEmpty()) {
                Surface(
                    onClick = { logOpen = !logOpen },
                    shape = RoundedCornerShape(8.dp),
                    color = if (logOpen) scheme.surfaceContainerHigh.copy(alpha = 0.65f) else Color.Transparent,
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 3.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        Text(
                            "检索过程 · ${visibleLog.size}",
                            style = MaterialTheme.typography.labelSmall,
                            color = scheme.onSurfaceVariant.copy(alpha = if (logOpen) 1f else 0.76f),
                        )
                        Icon(
                            if (logOpen) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                            contentDescription = null,
                            tint = scheme.onSurfaceVariant.copy(alpha = 0.76f),
                            modifier = Modifier.size(13.dp),
                        )
                    }
                }
            }
            if (!modelUsed.isNullOrBlank()) {
                Text(
                    buildString {
                        append(modelUsed)
                        if (!modelMode.isNullOrBlank()) {
                            append(" · ")
                            append(modelMode)
                        }
                    },
                    style = MaterialTheme.typography.labelSmall,
                    color = scheme.onSurfaceVariant.copy(alpha = 0.62f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(horizontal = 4.dp, vertical = 3.dp),
                )
            }
            val usageLabel = remember(usage) { formatAgentTokenUsage(usage) }
            if (usageLabel.isNotEmpty()) {
                Text(
                    usageLabel,
                    style = MaterialTheme.typography.labelSmall,
                    color = scheme.onSurfaceVariant.copy(alpha = 0.72f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(horizontal = 4.dp, vertical = 3.dp),
                )
            }
        }

        AnimatedVisibility(visible = stagesOpen && validStages.isNotEmpty()) {
            Surface(
                shape = RoundedCornerShape(10.dp),
                color = scheme.surfaceContainerLow.copy(alpha = 0.68f),
                border = BorderStroke(0.75.dp, scheme.outlineVariant.copy(alpha = 0.45f)),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp),
                    verticalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    validStages.forEach { stage ->
                        Row(
                            verticalAlignment = Alignment.Top,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            Icon(
                                Icons.Default.Check,
                                contentDescription = null,
                                tint = scheme.secondary,
                                modifier = Modifier.padding(top = 2.dp).size(13.dp),
                            )
                            Text(
                                stage.text,
                                style = MaterialTheme.typography.labelSmall,
                                color = scheme.onSurface,
                            )
                        }
                    }
                }
            }
        }

        AnimatedVisibility(visible = logOpen && visibleLog.isNotEmpty()) {
            AgentCollapsibleLog(
                title = "检索过程 · ${visibleLog.size} 步",
                log = visibleLog,
                expanded = true,
                onToggle = { logOpen = false },
            )
        }
    }
}

@Composable
private fun AgentCollapsibleLog(
    title: String,
    log: List<AgentLogLine>,
    expanded: Boolean,
    onToggle: () -> Unit,
) {
    val scheme = MaterialTheme.colorScheme
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = scheme.surfaceContainerLow.copy(alpha = 0.68f),
        border = BorderStroke(0.75.dp, scheme.outlineVariant.copy(alpha = 0.45f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.fillMaxWidth()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable(onClick = onToggle)
                    .padding(horizontal = 10.dp, vertical = 7.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    title,
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = scheme.onSurfaceVariant,
                )
                Icon(
                    if (expanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                    contentDescription = null,
                    tint = scheme.onSurfaceVariant,
                    modifier = Modifier.size(16.dp),
                )
            }
            AnimatedVisibility(visible = expanded) {
                Column(
                    modifier = Modifier.padding(start = 10.dp, end = 10.dp, bottom = 8.dp),
                    verticalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    log.forEach { line ->
                        val icon = when (line.kind) {
                            "stage" -> Icons.Default.Check
                            "warn", "warning", "error" -> Icons.Default.Warning
                            "search", "tool" -> Icons.Default.Search
                            else -> Icons.Default.Info
                        }
                        val tint = when (line.kind) {
                            "stage" -> scheme.secondary
                            "warn", "warning", "error" -> scheme.error
                            else -> scheme.onSurfaceVariant.copy(alpha = 0.75f)
                        }
                        Row(
                            verticalAlignment = Alignment.Top,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            Icon(
                                icon,
                                contentDescription = null,
                                tint = tint,
                                modifier = Modifier.padding(top = 2.dp).size(12.dp),
                            )
                            Text(
                                line.text,
                                style = MaterialTheme.typography.labelSmall,
                                color = scheme.onSurfaceVariant,
                            )
                        }
                    }
                }
            }
        }
    }
}

private val DEFAULT_MEMORY_CATEGORIES = listOf(
    "preference" to "偏好",
    "taste" to "口味",
    "goal" to "追番计划",
    "fact" to "个人约定",
    "context" to "跨会话结论",
)

private fun formatMemoryDate(timestamp: Double): String {
    if (timestamp <= 0.0) return ""
    return runCatching {
        SimpleDateFormat("MM-dd", Locale.CHINA).format(Date((timestamp * 1000.0).toLong()))
    }.getOrDefault("")
}

/**
 * 个人跨会话记忆底部弹层（与网页端「我的记忆」完整对齐）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AgentMemorySheet(
    client: AniPlayerClient,
    onDismiss: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val scheme = MaterialTheme.colorScheme
    var loading by remember { mutableStateOf(true) }
    var busy by remember { mutableStateOf(false) }
    var entries by remember { mutableStateOf<List<AgentUserMemoryEntry>>(emptyList()) }
    var limit by remember { mutableStateOf(40) }
    var maxChars by remember { mutableStateOf(180) }
    var categoryLabels by remember { mutableStateOf(DEFAULT_MEMORY_CATEGORIES.toMap()) }
    var draft by remember { mutableStateOf("") }
    var selectedCategory by remember { mutableStateOf("preference") }
    var confirmClear by remember { mutableStateOf(false) }
    var errorText by remember { mutableStateOf("") }

    fun applyPayload(payload: app.aniplayer.shared.model.AgentUserMemoryPayload) {
        entries = payload.entries
        if (payload.limit > 0) limit = payload.limit
        if (payload.maxContentChars > 0) maxChars = payload.maxContentChars
        if (payload.categories.isNotEmpty()) categoryLabels = payload.categories
        errorText = ""
    }

    LaunchedEffect(client) {
        loading = true
        runCatching { client.services.agentUserMemory() }
            .onSuccess { applyPayload(it) }
            .onFailure { errorText = it.message ?: "读取记忆失败" }
        loading = false
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = if (ThemeState.liquidGlass) Color.Transparent else scheme.surfaceContainerLow,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp)
                .padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(Icons.Default.Psychology, contentDescription = null, tint = scheme.secondary, modifier = Modifier.size(22.dp))
                Text("我的跨会话记忆", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                Surface(
                    shape = RoundedCornerShape(50),
                    color = scheme.primaryContainer.copy(alpha = 0.65f),
                ) {
                    Text(
                        "${entries.size} / $limit",
                        style = MaterialTheme.typography.labelSmall,
                        color = scheme.onPrimaryContainer,
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                    )
                }
                Spacer(Modifier.weight(1f))
                if (entries.isNotEmpty()) {
                    if (confirmClear) {
                        TextButton(
                            enabled = !busy,
                            onClick = {
                                scope.launch {
                                    busy = true
                                    runCatching { client.services.clearAgentUserMemory() }
                                        .onSuccess { applyPayload(it); confirmClear = false }
                                        .onFailure { errorText = it.message ?: "清空失败" }
                                    busy = false
                                }
                            },
                        ) {
                            Text("确认清空", color = scheme.error, style = MaterialTheme.typography.labelMedium)
                        }
                    } else {
                        TextButton(enabled = !busy, onClick = { confirmClear = true }) {
                            Text("清空全部", color = scheme.onSurfaceVariant, style = MaterialTheme.typography.labelMedium)
                        }
                    }
                }
            }

            Text(
                "仅归属于你当前账号。开启新对话时小寻会自动参考这里的内容；你也可以直接在对话里让小寻记住或忘掉偏好。",
                style = MaterialTheme.typography.bodySmall,
                color = scheme.onSurfaceVariant,
            )

            // 分类选择条
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                DEFAULT_MEMORY_CATEGORIES.forEach { (key, fallbackLabel) ->
                    val label = categoryLabels[key] ?: fallbackLabel
                    val selected = selectedCategory == key
                    Surface(
                        onClick = { selectedCategory = key },
                        shape = RoundedCornerShape(50),
                        color = if (selected) LightBlue else scheme.surfaceContainerHigh,
                    ) {
                        Text(
                            label,
                            style = MaterialTheme.typography.labelSmall,
                            fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                            color = if (selected) scheme.onPrimary else scheme.onSurfaceVariant,
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
                        )
                    }
                }
            }

            // 新增输入框
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = draft,
                    onValueChange = { if (it.length <= maxChars) draft = it },
                    placeholder = { Text("例如：偏爱高口碑完结恋爱喜剧，不要机甲番") },
                    singleLine = true,
                    shape = RoundedCornerShape(14.dp),
                    modifier = Modifier.weight(1f),
                )
                Button(
                    enabled = !busy && draft.isNotBlank(),
                    onClick = {
                        val content = draft.trim()
                        if (content.isEmpty()) return@Button
                        scope.launch {
                            busy = true
                            runCatching {
                                client.services.addAgentUserMemory(
                                    AddAgentUserMemoryRequest(content = content, category = selectedCategory),
                                )
                            }.onSuccess {
                                applyPayload(it)
                                draft = ""
                                confirmClear = false
                            }.onFailure {
                                errorText = it.message ?: "保存失败"
                            }
                            busy = false
                        }
                    },
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 12.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = LightBlue, contentColor = scheme.onPrimary),
                    shape = RoundedCornerShape(14.dp),
                ) {
                    Icon(Icons.Default.Add, contentDescription = "添加记忆", modifier = Modifier.size(18.dp))
                }
            }

            if (errorText.isNotBlank()) {
                Text(errorText, style = MaterialTheme.typography.labelSmall, color = scheme.error)
            }

            if (loading) {
                Text("正在读取…", style = MaterialTheme.typography.labelMedium, color = scheme.onSurfaceVariant)
            } else if (entries.isEmpty()) {
                Text(
                    "还没有长期记忆。你可以手动添加，或在聊天时告诉小寻「记住我喜欢…」。",
                    style = MaterialTheme.typography.bodySmall,
                    color = scheme.onSurfaceVariant,
                    modifier = Modifier.padding(vertical = 12.dp),
                )
            } else {
                LazyColumn(
                    modifier = Modifier.fillMaxWidth().heightIn(max = 320.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    items(entries, key = { it.id }) { entry ->
                        val catLabel = categoryLabels[entry.category] ?: entry.category
                        val dateText = formatMemoryDate(entry.updatedAt.takeIf { it > 0.0 } ?: entry.createdAt)
                        val dark = scheme.surface.luminance() < 0.3f
                        Surface(
                            shape = RoundedCornerShape(14.dp),
                            color = scheme.surface.copy(alpha = if (dark) 0.72f else 0.92f),
                            border = BorderStroke(0.75.dp, scheme.outlineVariant.copy(alpha = 0.55f)),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Row(
                                modifier = Modifier.fillMaxWidth().padding(start = 12.dp, end = 4.dp, top = 8.dp, bottom = 8.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                                        Surface(
                                            shape = RoundedCornerShape(50),
                                            color = LightBlue.copy(alpha = if (dark) 0.22f else 0.14f),
                                        ) {
                                            Text(
                                                catLabel,
                                                style = MaterialTheme.typography.labelSmall,
                                                color = if (dark) Color(0xFF92D2F7) else Color(0xFF1674A8),
                                                modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp),
                                            )
                                        }
                                        if (dateText.isNotEmpty()) {
                                            Text(dateText, style = MaterialTheme.typography.labelSmall, color = scheme.onSurfaceVariant)
                                        }
                                    }
                                    Text(entry.content, style = MaterialTheme.typography.bodySmall, color = scheme.onSurface)
                                }
                                IconButton(
                                    enabled = !busy,
                                    onClick = {
                                        scope.launch {
                                            busy = true
                                            runCatching { client.services.deleteAgentUserMemory(entry.id) }
                                                .onSuccess { applyPayload(it); confirmClear = false }
                                                .onFailure { errorText = it.message ?: "删除失败" }
                                            busy = false
                                        }
                                    },
                                ) {
                                    Icon(
                                        Icons.Default.DeleteOutline,
                                        contentDescription = "删除记忆",
                                        tint = scheme.onSurfaceVariant,
                                        modifier = Modifier.size(18.dp),
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
