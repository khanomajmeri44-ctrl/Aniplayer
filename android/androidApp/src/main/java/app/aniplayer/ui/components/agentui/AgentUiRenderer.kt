package app.aniplayer.ui.components.agentui

import androidx.compose.foundation.BorderStroke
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
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.model.AgentUiStream
import app.aniplayer.ui.components.ThinProgress
import app.aniplayer.ui.components.cardHairlineBorder
import app.aniplayer.ui.screens.resolveCoverUrl
import app.aniplayer.ui.theme.GlassMaterial
import app.aniplayer.ui.theme.GlassSurface
import app.aniplayer.ui.theme.LightBlue
import app.aniplayer.ui.theme.LocalAdaptiveLayout
import coil3.compose.AsyncImage
import kotlinx.serialization.json.JsonElement
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

private fun scopeWithBoundValue(
    scope: Map<String, Any?>,
    state: Map<String, Any?>,
    bind: String?,
    nextVal: Any?,
): Map<String, Any?> {
    if (bind.isNullOrBlank()) return scope
    val nextState = writeStatePath(state, bind, nextVal)
    val nextScope = LinkedHashMap(scope)
    nextScope["state"] = nextState
    val topKey = bind.removePrefix("state.").substringBefore('.')
    if (topKey.isNotEmpty() && topKey != "state" && nextState.containsKey(topKey)) {
        nextScope[topKey] = nextState[topKey]
    }
    return nextScope
}

internal fun dispatchAgentUiAction(
    action: AgentUiAction,
    scope: Map<String, Any?>,
    updateState: ((Map<String, Any?>) -> Map<String, Any?>) -> Unit,
    handlers: AgentUiActionHandlers,
) {
    when (action.type) {
        "navigate" -> {
            val evaluated = uiValueToString(evaluateTemplate(action.path.orEmpty(), scope))
            val safePath = isSafeInternalPath(evaluated)
            if (safePath != null) {
                handlers.onNavigate(safePath)
            } else {
                handlers.onNotice("该页面路径无效，已阻止跳转。")
            }
        }
        "external" -> {
            val evaluated = uiValueToString(evaluateTemplate(action.href.orEmpty(), scope))
            val safeHref = isSafeExternalUrl(evaluated)
            if (safeHref != null) {
                handlers.onExternalUrl(safeHref)
            } else {
                handlers.onNotice("外部链接不符合安全规则，已阻止打开。")
            }
        }
        "copy" -> {
            val content = uiValueToString(evaluateTemplate(action.text.orEmpty(), scope))
            if (content.isNotEmpty()) {
                handlers.onCopy(content)
            }
        }
        "set" -> {
            val updates = action.updates ?: return
            val evaluatedEntries = buildList {
                for ((path, rawVal) in updates) {
                    if (!isSafeStatePath(path)) continue
                    val evaluated = evaluateTemplate(rawVal, scope)
                    add(path to toSafeUiValue(evaluated))
                }
            }
            if (evaluatedEntries.isEmpty()) return
            updateState { current ->
                var next = current
                for ((path, value) in evaluatedEntries) {
                    next = writeStatePath(next, path, value)
                }
                next
            }
        }
        "send" -> {
            val msg = uiValueToString(evaluateTemplate(action.message.orEmpty(), scope)).trim()
            if (msg.isNotEmpty()) {
                handlers.onSend(msg.take(1_000))
            }
        }
    }
}

/**
 * 渲染小寻返回的可视化卡片列表（支持多卡去重 + 流式生成实时预览）。
 */
@Composable
fun AgentUiArtifactList(
    documents: List<JsonElement>,
    stream: AgentUiStream? = null,
    runId: String? = null,
    handlers: AgentUiActionHandlers,
    modifier: Modifier = Modifier,
) {
    val dedupedDocs = remember(documents) {
        val normalized = documents.take(8).mapNotNull { normalizeAgentUiDocument(it) }
        dedupeAgentUiDocuments(normalized)
    }
    val streamingDoc = remember(stream) { parseStreamingAgentUi(stream) }
    val streamingTitleKey = remember(streamingDoc) { streamingDoc?.let(::normalizeAgentUiTitle).orEmpty() }
    val safeDocs = remember(dedupedDocs, streamingTitleKey) {
        if (streamingTitleKey.isNotEmpty()) {
            dedupedDocs.filter { normalizeAgentUiTitle(it) != streamingTitleKey }
        } else {
            dedupedDocs
        }
    }

    if (safeDocs.isEmpty() && streamingDoc == null) return

    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        safeDocs.forEachIndexed { idx, doc ->
            androidx.compose.runtime.key("${runId ?: "doc"}-$idx-${doc.title ?: doc.root.id}") {
                AgentUiRenderer(
                    document = doc,
                    streaming = false,
                    handlers = handlers,
                )
            }
        }
        if (streamingDoc != null) {
            androidx.compose.runtime.key("${runId ?: "stream"}-draft") {
                AgentUiRenderer(
                    document = streamingDoc,
                    streaming = true,
                    handlers = handlers,
                )
            }
        }
    }
}

@Composable
fun AgentUiRenderer(
    document: AgentUiDocument,
    streaming: Boolean = false,
    handlers: AgentUiActionHandlers,
    modifier: Modifier = Modifier,
) {
    var state by remember { mutableStateOf(document.state) }
    val hydratedKeys = remember { document.state.keys.toMutableSet() }

    LaunchedEffect(document.state) {
        if (document.state.isEmpty()) return@LaunchedEffect
        var changed = false
        val next = LinkedHashMap(state)
        for ((k, v) in document.state) {
            if (k !in hydratedKeys || !next.containsKey(k)) {
                next[k] = v
                hydratedKeys.add(k)
                changed = true
            }
        }
        if (changed) state = next
    }

    val scheme = MaterialTheme.colorScheme
    val dark = scheme.surface.luminance() < 0.3f

    GlassSurface(
        cornerRadius = 20.dp,
        material = GlassMaterial.Regular,
        shape = RoundedCornerShape(20.dp),
        fallbackColor = scheme.surface,
        fallbackBorder = if (streaming) {
            BorderStroke(1.dp, LightBlue.copy(alpha = 0.55f))
        } else {
            cardHairlineBorder(0.75f)
        },
        fallbackShadow = if (dark) 0.dp else 2.dp,
        modifier = modifier.fillMaxWidth(),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(10.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (!document.title.isNullOrBlank() || streaming) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (!document.title.isNullOrBlank()) {
                        Text(
                            document.title,
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.Bold,
                            color = scheme.onSurface,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f),
                        )
                    } else {
                        Spacer(Modifier.weight(1f))
                    }
                    if (streaming) {
                        Surface(
                            shape = RoundedCornerShape(50),
                            color = scheme.primaryContainer.copy(alpha = 0.7f),
                        ) {
                            Row(
                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                Icon(
                                    Icons.Default.AutoAwesome,
                                    contentDescription = null,
                                    tint = scheme.secondary,
                                    modifier = Modifier.size(12.dp),
                                )
                                Text(
                                    "生成中",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = scheme.secondary,
                                    fontWeight = FontWeight.SemiBold,
                                )
                            }
                        }
                    }
                }
            }
            val budget = NodeBudget()
            RenderNodeWithEach(
                node = document.root,
                state = state,
                locals = emptyMap(),
                depth = 0,
                budget = budget,
                updateState = { updater -> state = updater(state) },
                handlers = handlers,
            )
        }
    }
}

private class NodeBudget(var rendered: Int = 0)

@Composable
private fun RenderNodeWithEach(
    node: AgentUiNode,
    state: Map<String, Any?>,
    locals: Map<String, Any?>,
    depth: Int,
    budget: NodeBudget,
    updateState: ((Map<String, Any?>) -> Map<String, Any?>) -> Unit,
    handlers: AgentUiActionHandlers,
    modifier: Modifier = Modifier,
) {
    val each = node.each
    if (each == null) {
        RenderSingleNode(
            node = node,
            state = state,
            locals = locals,
            depth = depth,
            budget = budget,
            updateState = updateState,
            handlers = handlers,
            modifier = modifier,
        )
        return
    }
    val scope = buildAgentUiScope(state, locals)
    val evaluated = evaluateTemplate(each.items, scope) as? List<*> ?: return
    if (evaluated.isEmpty()) return
    val baseNode = node.copy(each = null)
    evaluated.take(MAX_AGENT_UI_ITEMS).forEachIndexed { idx, item ->
        val nextLocals = LinkedHashMap(locals)
        nextLocals[each.alias] = item
        nextLocals["index"] = idx.toDouble()
        RenderSingleNode(
            node = baseNode,
            state = state,
            locals = nextLocals,
            depth = depth,
            budget = budget,
            updateState = updateState,
            handlers = handlers,
            modifier = modifier,
        )
    }
}

/** 展开包含 `each` 的直接子节点列表（用于 `grid`、`carousel` 等需要逐个布局容器的子项）。 */
private fun expandChildren(
    children: List<AgentUiNode>,
    state: Map<String, Any?>,
    locals: Map<String, Any?>,
): List<Pair<AgentUiNode, Map<String, Any?>>> {
    val out = mutableListOf<Pair<AgentUiNode, Map<String, Any?>>>()
    for (child in children) {
        val each = child.each
        if (each == null) {
            out.add(child to locals)
        } else {
            val scope = buildAgentUiScope(state, locals)
            val list = evaluateTemplate(each.items, scope) as? List<*> ?: continue
            val plain = child.copy(each = null)
            list.take(MAX_AGENT_UI_ITEMS).forEachIndexed { idx, item ->
                val nextLocals = LinkedHashMap(locals)
                nextLocals[each.alias] = item
                nextLocals["index"] = idx.toDouble()
                out.add(plain to nextLocals)
            }
        }
        if (out.size >= MAX_AGENT_UI_ITEMS) break
    }
    return out
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun RenderSingleNode(
    node: AgentUiNode,
    state: Map<String, Any?>,
    locals: Map<String, Any?>,
    depth: Int,
    budget: NodeBudget,
    updateState: ((Map<String, Any?>) -> Map<String, Any?>) -> Unit,
    handlers: AgentUiActionHandlers,
    modifier: Modifier = Modifier,
) {
    if (depth > MAX_AGENT_UI_DEPTH || budget.rendered >= MAX_AGENT_UI_NODES) return
    budget.rendered += 1

    val scope = buildAgentUiScope(state, locals)
    @Suppress("UNCHECKED_CAST")
    val props = (evaluateTemplate(node.props, scope) as? Map<String, Any?>).orEmpty()

    if (props["visible"] == false || props["hidden"] == true) return

    val scheme = MaterialTheme.colorScheme
    val dark = scheme.surface.luminance() < 0.3f
    val triggerAction: () -> Unit = {
        node.action?.let { dispatchAgentUiAction(it, scope, updateState, handlers) }
    }

    when (node.type) {
        "chart" -> AgentUiChart(props = props)
        "svg" -> AgentUiSvg(node = node, scope = scope)
        "map" -> AgentUiMap(props = props, onExternalUrl = handlers.onExternalUrl)
        "html" -> {
            val title = uiValueToString(props["title"]).ifEmpty { "交互画布" }
            Surface(
                shape = RoundedCornerShape(14.dp),
                color = scheme.surfaceContainerLow,
                border = BorderStroke(0.75.dp, scheme.outlineVariant.copy(alpha = 0.55f)),
                modifier = modifier.fillMaxWidth(),
            ) {
                Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                    Text(
                        "此交互沙箱画布目前仅支持网页端展示。",
                        style = MaterialTheme.typography.bodySmall,
                        color = scheme.onSurfaceVariant,
                    )
                }
            }
        }

        "stack" -> {
            val gap = uiValueToNumber(props["gap"], 8.0).coerceIn(2.0, 24.0).dp
            Column(
                modifier = modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(gap),
            ) {
                node.children.forEach { child ->
                    RenderNodeWithEach(child, state, locals, depth + 1, budget, updateState, handlers)
                }
            }
        }

        "row" -> {
            val gap = uiValueToNumber(props["gap"], 6.0).coerceIn(2.0, 20.0).dp
            val expanded = expandChildren(node.children, state, locals)
            FlowRow(
                modifier = modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(gap),
                verticalArrangement = Arrangement.spacedBy(gap),
            ) {
                expanded.forEach { (child, childLocals) ->
                    RenderSingleNode(child, state, childLocals, depth + 1, budget, updateState, handlers)
                }
            }
        }

        "grid" -> {
            val adaptive = LocalAdaptiveLayout.current
            val requested = uiValueToNumber(props["columns"], 2.0).toInt().coerceIn(1, 4)
            // 手机竖屏下卡片超过 2 列会过度挤压文字与按钮；1 列保持 1 列，多列上限为 2 列
            val cols = if (adaptive.isPhone) min(requested, 2) else requested
            val gap = uiValueToNumber(props["gap"], 10.0).coerceIn(4.0, 20.0).dp
            val expanded = expandChildren(node.children, state, locals)
            Column(
                modifier = modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(gap),
            ) {
                expanded.chunked(cols).forEach { rowItems ->
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(gap),
                    ) {
                        rowItems.forEach { (child, childLocals) ->
                            Box(modifier = Modifier.weight(1f)) {
                                RenderSingleNode(child, state, childLocals, depth + 1, budget, updateState, handlers)
                            }
                        }
                        repeat(cols - rowItems.size) {
                            Spacer(modifier = Modifier.weight(1f))
                        }
                    }
                }
            }
        }

        "card" -> {
            val title = uiValueToString(props["title"])
            val subtitle = uiValueToString(props["subtitle"])
            val interactive = node.action != null
            Surface(
                shape = RoundedCornerShape(16.dp),
                color = scheme.surfaceContainerLow.copy(alpha = if (dark) 0.78f else 0.85f),
                border = BorderStroke(
                    width = if (interactive) 1.dp else 0.75.dp,
                    color = if (interactive) LightBlue.copy(alpha = 0.45f) else scheme.outlineVariant.copy(alpha = 0.55f),
                ),
                modifier = modifier
                    .fillMaxWidth()
                    .then(if (interactive) Modifier.clip(RoundedCornerShape(16.dp)).clickable(onClick = triggerAction) else Modifier),
            ) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(9.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    if (title.isNotEmpty() || subtitle.isNotEmpty()) {
                        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            if (title.isNotEmpty()) {
                                Text(
                                    title,
                                    style = MaterialTheme.typography.titleSmall,
                                    fontWeight = FontWeight.Bold,
                                    color = scheme.onSurface,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                            if (subtitle.isNotEmpty()) {
                                Text(
                                    subtitle,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = scheme.onSurfaceVariant,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                        }
                    }
                    node.children.forEach { child ->
                        RenderNodeWithEach(child, state, locals, depth + 1, budget, updateState, handlers)
                    }
                }
            }
        }

        "carousel" -> {
            val expanded = expandChildren(node.children, state, locals)
            if (expanded.isEmpty()) {
                Text("暂无可轮播内容", style = MaterialTheme.typography.bodySmall, color = scheme.onSurfaceVariant)
            } else {
                LazyRow(
                    modifier = modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                    contentPadding = PaddingValues(horizontal = 2.dp),
                ) {
                    itemsIndexed(expanded) { _, (child, childLocals) ->
                        Box(modifier = Modifier.width(228.dp)) {
                            RenderSingleNode(child, state, childLocals, depth + 1, budget, updateState, handlers)
                        }
                    }
                }
            }
        }

        "tabs" -> {
            TabsNode(
                node = node,
                props = props,
                state = state,
                scope = scope,
                locals = locals,
                depth = depth,
                budget = budget,
                updateState = updateState,
                handlers = handlers,
            )
        }

        "text" -> {
            val content = uiValueToString(props["text"] ?: props["content"] ?: props["value"])
            if (content.isEmpty()) return
            val variant = uiValueToString(props["variant"]).lowercase().ifEmpty { "body" }
            when (variant) {
                "title" -> Text(
                    content,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    color = scheme.onSurface,
                    modifier = modifier,
                )
                "subtitle" -> Text(
                    content,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = scheme.onSurface,
                    modifier = modifier,
                )
                "caption", "muted" -> Text(
                    content,
                    style = MaterialTheme.typography.bodySmall,
                    color = scheme.onSurfaceVariant,
                    modifier = modifier,
                )
                "code" -> Surface(
                    shape = RoundedCornerShape(8.dp),
                    color = scheme.surfaceContainerHighest.copy(alpha = 0.72f),
                    modifier = modifier,
                ) {
                    Text(
                        content,
                        style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                        color = scheme.onSurface,
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp),
                    )
                }
                else -> Text(
                    content,
                    style = MaterialTheme.typography.bodySmall,
                    color = scheme.onSurface,
                    modifier = modifier,
                )
            }
        }

        "badge" -> {
            val label = uiValueToString(props["label"] ?: props["text"] ?: props["value"])
            if (label.isEmpty()) return
            val tone = uiValueToString(props["tone"] ?: props["variant"]).lowercase().ifEmpty { "info" }
            val (bg, fg) = when (tone) {
                "success" -> Color(0xFF2E9B6E).copy(alpha = if (dark) 0.22f else 0.13f) to if (dark) Color(0xFF8BE2BC) else Color(0xFF1F7A54)
                "warning" -> Color(0xFFE09638).copy(alpha = if (dark) 0.24f else 0.15f) to if (dark) Color(0xFFF6C77E) else Color(0xFF9C5F12)
                "danger" -> scheme.error.copy(alpha = if (dark) 0.22f else 0.13f) to scheme.error
                "neutral" -> scheme.surfaceContainerHighest.copy(alpha = 0.75f) to scheme.onSurfaceVariant
                else -> LightBlue.copy(alpha = if (dark) 0.22f else 0.14f) to if (dark) Color(0xFF92D2F7) else Color(0xFF1674A8)
            }
            Surface(
                shape = RoundedCornerShape(50),
                color = bg,
                modifier = modifier,
            ) {
                Text(
                    label,
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = fg,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                )
            }
        }

        "divider" -> HorizontalDivider(
            modifier = modifier.fillMaxWidth().padding(vertical = 2.dp),
            thickness = 0.75.dp,
            color = scheme.outlineVariant.copy(alpha = 0.6f),
        )

        "image" -> {
            val safeSrc = isSafeLocalImageUrl(props["src"])
            val alt = uiValueToString(props["alt"] ?: props["caption"] ?: props["title"]).ifEmpty { "图片" }
            val caption = uiValueToString(props["caption"])
            if (safeSrc == null) {
                if (caption.isNotEmpty()) {
                    Text(caption, style = MaterialTheme.typography.labelSmall, color = scheme.onSurfaceVariant)
                }
                return
            }
            val primaryUrl = resolveCoverUrl(safeSrc)
            val fallbackUrl = resolveCoverUrl("/static/monitor-hero.png")
            var useFallback by remember(primaryUrl) { mutableStateOf(false) }
            val aspectRatio = uiValueToString(props["aspectRatio"]).let { raw ->
                val parts = raw.split('/')
                if (parts.size == 2) {
                    val a = parts[0].trim().toFloatOrNull()
                    val b = parts[1].trim().toFloatOrNull()
                    if (a != null && b != null && a > 0f && b > 0f) (a / b).coerceIn(0.55f, 2.5f) else null
                } else {
                    raw.toFloatOrNull()?.coerceIn(0.55f, 2.5f)
                }
            } ?: 1.45f
            Column(modifier = modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Surface(
                    shape = RoundedCornerShape(10.dp),
                    color = scheme.surfaceContainerHigh,
                    modifier = Modifier
                        .fillMaxWidth()
                        .aspectRatio(aspectRatio)
                        .heightIn(max = 165.dp),
                ) {
                    AsyncImage(
                        model = if (useFallback) fallbackUrl else primaryUrl,
                        contentDescription = alt,
                        contentScale = ContentScale.Crop,
                        alignment = Alignment.TopCenter,
                        modifier = Modifier.fillMaxSize(),
                        onError = { if (!useFallback) useFallback = true },
                    )
                }
                if (caption.isNotEmpty()) {
                    Text(
                        caption,
                        style = MaterialTheme.typography.labelSmall,
                        color = scheme.onSurfaceVariant,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }

        "progress" -> {
            val maxVal = max(0.0001, uiValueToNumber(props["max"], 100.0))
            val rawVal = uiValueToNumber(props["value"], 0.0)
            val pct = if (props["percent"] != null) {
                uiValueToNumber(props["percent"], 0.0)
            } else {
                (rawVal / maxVal) * 100.0
            }.coerceIn(0.0, 100.0)
            val label = uiValueToString(props["label"])
            val detail = uiValueToString(props["detail"]).ifEmpty { "${pct.roundToInt()}%" }
            Column(modifier = modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                if (label.isNotEmpty() || detail.isNotEmpty()) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(label, style = MaterialTheme.typography.labelSmall, color = scheme.onSurface)
                        Text(detail, style = MaterialTheme.typography.labelSmall, color = scheme.onSurfaceVariant)
                    }
                }
                ThinProgress(ratio = pct / 100.0)
            }
        }

        "button" -> {
            val label = uiValueToString(props["label"] ?: props["text"] ?: node.action?.label).ifEmpty { "操作" }
            val variant = uiValueToString(props["variant"]).lowercase().ifEmpty { "secondary" }
            val disabled = uiValueTruthy(props["disabled"])
            val compactPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
            when (variant) {
                "primary" -> Button(
                    onClick = triggerAction,
                    enabled = !disabled,
                    contentPadding = compactPadding,
                    colors = ButtonDefaults.buttonColors(containerColor = LightBlue, contentColor = scheme.onPrimary),
                    shape = RoundedCornerShape(12.dp),
                    modifier = modifier,
                ) {
                    Text(label, style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                "danger" -> Button(
                    onClick = triggerAction,
                    enabled = !disabled,
                    contentPadding = compactPadding,
                    colors = ButtonDefaults.buttonColors(containerColor = scheme.error, contentColor = scheme.onError),
                    shape = RoundedCornerShape(12.dp),
                    modifier = modifier,
                ) {
                    Text(label, style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                "ghost" -> TextButton(
                    onClick = triggerAction,
                    enabled = !disabled,
                    contentPadding = compactPadding,
                    modifier = modifier,
                ) {
                    Text(label, style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                else -> FilledTonalButton(
                    onClick = triggerAction,
                    enabled = !disabled,
                    contentPadding = compactPadding,
                    shape = RoundedCornerShape(12.dp),
                    modifier = modifier,
                ) {
                    Text(label, style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
        }

        "input" -> {
            val label = uiValueToString(props["label"])
            val placeholder = uiValueToString(props["placeholder"])
            val inputType = uiValueToString(props["inputType"] ?: props["kind"]).lowercase()
            val bound = node.bind?.let { readStatePath(state, it) } ?: props["value"]
            val value = uiValueToString(bound)
            OutlinedTextField(
                value = value,
                onValueChange = { nextStr ->
                    val nextVal: Any? = if (inputType == "number" && nextStr.isNotEmpty()) {
                        nextStr.toDoubleOrNull() ?: nextStr
                    } else {
                        nextStr
                    }
                    node.bind?.let { path -> updateState { writeStatePath(it, path, nextVal) } }
                },
                label = if (label.isNotEmpty()) ({ Text(label) }) else null,
                placeholder = if (placeholder.isNotEmpty()) ({ Text(placeholder) }) else null,
                singleLine = true,
                keyboardOptions = KeyboardOptions(
                    keyboardType = if (inputType == "number") KeyboardType.Decimal else KeyboardType.Text,
                    imeAction = if (node.action != null) ImeAction.Done else ImeAction.Default,
                ),
                keyboardActions = KeyboardActions(onDone = { triggerAction() }),
                shape = RoundedCornerShape(12.dp),
                modifier = modifier.fillMaxWidth(),
            )
        }

        "slider" -> {
            val label = uiValueToString(props["label"]).ifEmpty { "滑块" }
            val unit = uiValueToString(props["unit"])
            val minVal = uiValueToNumber(props["min"], 0.0).toFloat()
            val maxVal = max(minVal + 0.001f, uiValueToNumber(props["max"], 100.0).toFloat())
            val step = max(0.01f, uiValueToNumber(props["step"], 1.0).toFloat())
            val bound = node.bind?.let { readStatePath(state, it) } ?: props["value"]
            val value = uiValueToNumber(bound, minVal.toDouble()).toFloat().coerceIn(minVal, maxVal)
            Column(modifier = modifier.fillMaxWidth()) {
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(label, style = MaterialTheme.typography.labelMedium, color = scheme.onSurface)
                    Text(
                        "${uiValueToString(value.toDouble())}$unit",
                        style = MaterialTheme.typography.labelMedium,
                        fontWeight = FontWeight.Bold,
                        color = scheme.secondary,
                    )
                }
                Slider(
                    value = value,
                    onValueChange = { raw ->
                        val snapped = ((raw - minVal) / step).roundToInt() * step + minVal
                        val clamped = snapped.coerceIn(minVal, maxVal).toDouble()
                        node.bind?.let { path -> updateState { writeStatePath(it, path, clamped) } }
                        node.action?.let { act ->
                            val nextScope = scopeWithBoundValue(scope, state, node.bind, clamped)
                            dispatchAgentUiAction(act, nextScope, updateState, handlers)
                        }
                    },
                    valueRange = minVal..maxVal,
                )
            }
        }

        "select" -> {
            val label = uiValueToString(props["label"])
            val rawOptions = props["options"] as? List<*> ?: emptyList<Any?>()
            val options = rawOptions.mapIndexedNotNull { idx, opt ->
                when (opt) {
                    is String, is Number -> uiValueToString(opt).let { it to it }
                    is Map<*, *> -> {
                        val v = uiValueToString(opt["value"] ?: opt["label"]).ifEmpty { idx.toString() }
                        val l = uiValueToString(opt["label"] ?: opt["value"]).ifEmpty { v }
                        v to l
                    }
                    else -> null
                }
            }
            val bound = node.bind?.let { readStatePath(state, it) } ?: props["value"]
            val value = uiValueToString(bound).ifEmpty { options.firstOrNull()?.first.orEmpty() }
            val activeLabel = options.firstOrNull { it.first == value }?.second ?: value
            var expanded by remember { mutableStateOf(false) }

            Column(modifier = modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                if (label.isNotEmpty()) {
                    Text(label, style = MaterialTheme.typography.labelSmall, color = scheme.onSurfaceVariant)
                }
                Box {
                    OutlinedButton(
                        onClick = { expanded = true },
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(
                            activeLabel.ifEmpty { "请选择" },
                            style = MaterialTheme.typography.bodySmall,
                            modifier = Modifier.weight(1f),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Icon(Icons.Default.KeyboardArrowDown, contentDescription = null, modifier = Modifier.size(18.dp))
                    }
                    DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
                        options.forEach { (optVal, optLabel) ->
                            DropdownMenuItem(
                                text = { Text(optLabel) },
                                onClick = {
                                    expanded = false
                                    node.bind?.let { path -> updateState { writeStatePath(it, path, optVal) } }
                                    node.action?.let { act ->
                                        val nextScope = scopeWithBoundValue(scope, state, node.bind, optVal)
                                        dispatchAgentUiAction(act, nextScope, updateState, handlers)
                                    }
                                },
                            )
                        }
                    }
                }
            }
        }

        "checkbox" -> {
            val label = uiValueToString(props["label"] ?: props["text"])
            val bound = node.bind?.let { readStatePath(state, it) } ?: props["checked"] ?: props["value"]
            val checked = uiValueTruthy(bound)
            Row(
                modifier = modifier
                    .clip(RoundedCornerShape(10.dp))
                    .clickable {
                        val next = !checked
                        node.bind?.let { path -> updateState { writeStatePath(it, path, next) } }
                        node.action?.let { act ->
                            val nextScope = scopeWithBoundValue(scope, state, node.bind, next)
                            dispatchAgentUiAction(act, nextScope, updateState, handlers)
                        }
                    }
                    .padding(end = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Checkbox(
                    checked = checked,
                    onCheckedChange = { next ->
                        node.bind?.let { path -> updateState { writeStatePath(it, path, next) } }
                        node.action?.let { act ->
                            val nextScope = scopeWithBoundValue(scope, state, node.bind, next)
                            dispatchAgentUiAction(act, nextScope, updateState, handlers)
                        }
                    },
                )
                if (label.isNotEmpty()) {
                    Text(label, style = MaterialTheme.typography.bodySmall, color = scheme.onSurface)
                }
            }
        }
    }
}

private data class TabDef(val value: String, val label: String, val childIndex: Int)

@Composable
private fun TabsNode(
    node: AgentUiNode,
    props: Map<String, Any?>,
    state: Map<String, Any?>,
    scope: Map<String, Any?>,
    locals: Map<String, Any?>,
    depth: Int,
    budget: NodeBudget,
    updateState: ((Map<String, Any?>) -> Map<String, Any?>) -> Unit,
    handlers: AgentUiActionHandlers,
) {
    val rawTabs = props["tabs"] as? List<*> ?: emptyList<Any?>()
    val tabDefs = buildList {
        if (rawTabs.isNotEmpty()) {
            rawTabs.forEachIndexed { idx, tab ->
                when (tab) {
                    is String -> add(TabDef(tab, tab, idx))
                    is Map<*, *> -> {
                        val label = uiValueToString(tab["label"] ?: tab["title"] ?: tab["value"]).ifEmpty { "标签 ${idx + 1}" }
                        val value = uiValueToString(tab["value"] ?: tab["id"] ?: label).ifEmpty { idx.toString() }
                        add(TabDef(value, label, idx))
                    }
                }
            }
        } else {
            node.children.forEachIndexed { idx, child ->
                val label = uiValueToString(child.props["label"] ?: child.props["title"]).ifEmpty { "标签 ${idx + 1}" }
                val value = uiValueToString(child.props["value"] ?: child.id).ifEmpty { idx.toString() }
                add(TabDef(value, label, idx))
            }
        }
    }
    if (tabDefs.isEmpty()) return

    val defaultTab = uiValueToString(props["defaultTab"] ?: props["value"]).ifEmpty { tabDefs.first().value }
    var localTab by remember(node.id) { mutableStateOf(defaultTab) }
    val boundVal = node.bind?.let { readStatePath(state, it) }
    val activeValue = if (node.bind != null && boundVal != null) uiValueToString(boundVal).ifEmpty { defaultTab } else localTab
    val activeIdx = max(0, tabDefs.indexOfFirst { it.value == activeValue || it.childIndex.toString() == activeValue })
    val scheme = MaterialTheme.colorScheme

    Column(modifier = Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            tabDefs.forEachIndexed { idx, tab ->
                val selected = idx == activeIdx
                Surface(
                    onClick = {
                        localTab = tab.value
                        node.bind?.let { path -> updateState { writeStatePath(it, path, tab.value) } }
                        node.action?.let { act ->
                            val nextScope = scopeWithBoundValue(scope, state, node.bind, tab.value)
                            dispatchAgentUiAction(act, nextScope, updateState, handlers)
                        }
                    },
                    shape = RoundedCornerShape(50),
                    color = if (selected) LightBlue else scheme.surfaceContainerHigh,
                ) {
                    Text(
                        tab.label,
                        style = MaterialTheme.typography.labelMedium,
                        fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                        color = if (selected) scheme.onPrimary else scheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                    )
                }
            }
        }
        node.children.getOrNull(activeIdx)?.let { activeChild ->
            RenderNodeWithEach(activeChild, state, locals, depth + 1, budget, updateState, handlers)
        }
    }
}
