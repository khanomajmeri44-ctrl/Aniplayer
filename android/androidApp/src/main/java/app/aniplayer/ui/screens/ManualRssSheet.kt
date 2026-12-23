package app.aniplayer.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.DeleteOutline
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.RssFeed
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.ManualRssRequest
import app.aniplayer.shared.model.ManualRssResult
import app.aniplayer.shared.model.ManualRssSubscription
import app.aniplayer.shared.model.ManualRssUpdateRequest
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.ui.components.CenteredProgress
import app.aniplayer.ui.components.ErrorBanner
import app.aniplayer.ui.components.SegmentedTabBar
import app.aniplayer.ui.components.SoftIconBadge
import app.aniplayer.ui.components.StatusPillBadge
import app.aniplayer.ui.components.TonalActionPill
import app.aniplayer.ui.theme.GlassCard
import app.aniplayer.ui.theme.GlassModalBottomSheet
import app.aniplayer.ui.theme.LocalDockBottom
import app.aniplayer.ui.theme.StatusDownloading
import app.aniplayer.ui.theme.ThemeState
import kotlinx.coroutines.launch

private const val DEFAULT_MANUAL_RSS_REQUIREMENTS =
    "1080p 及以上；有简体中文字幕，繁体中文字幕可接受；避免生肉、低清 720p/480p、合集或总集篇资源。"
private val DEFAULT_MANUAL_RSS_FILTERS = listOf("720p", "繁体", "\\d+-\\d+")

/** 发现页「手动 RSS 订阅」弹层：对齐 Web ManualRssDialog，支持检测预览、新增订阅与已添加管理。 */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun ManualRssSheet(
    client: AniPlayerClient,
    onDismiss: () -> Unit,
    onSubscribed: () -> Unit = {},
) {
    val scope = rememberCoroutineScope()
    var tab by remember { mutableIntStateOf(0) } // 0 = 新增, 1 = 已添加
    var items by remember { mutableStateOf<List<ManualRssSubscription>>(emptyList()) }
    var listLoading by remember { mutableStateOf(false) }
    var listError by remember { mutableStateOf("") }

    fun refreshList() {
        scope.launch {
            listLoading = true
            listError = ""
            runCatching { client.services.manualRssList() }
                .onSuccess { items = it.items }
                .onFailure { listError = it.userFacingMessage() }
            listLoading = false
        }
    }

    LaunchedEffect(Unit) { refreshList() }

    GlassModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = if (ThemeState.liquidGlass) Color.Transparent else MaterialTheme.colorScheme.surfaceContainerLow,
    ) {
        Column(
            Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(bottom = 24.dp + LocalDockBottom.current),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                SoftIconBadge(icon = Icons.Default.RssFeed, size = 38.dp, iconSize = 20.dp, cornerRadius = 11.dp)
                Column(Modifier.weight(1f).padding(start = 10.dp)) {
                    Text("手动 RSS 订阅", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                    Text(
                        "支持任意 RSS / Atom 地址预览并建立订阅",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                IconButton(onClick = onDismiss, modifier = Modifier.size(44.dp)) {
                    Icon(Icons.Default.Close, "关闭手动 RSS 面板")
                }
            }

            SegmentedTabBar(
                labels = listOf("新增订阅", "已添加 (${items.size})"),
                selectedIndex = tab,
                onSelect = {
                    tab = it
                    if (it == 1) refreshList()
                },
            )

            if (tab == 0) {
                ManualRssAddSection(
                    client = client,
                    onSubscribed = {
                        refreshList()
                        onSubscribed()
                    },
                )
            } else {
                ManualRssManageSection(
                    client = client,
                    items = items,
                    loading = listLoading,
                    error = listError,
                    onReload = { refreshList() },
                )
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ManualRssAddSection(
    client: AniPlayerClient,
    onSubscribed: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val scheme = MaterialTheme.colorScheme
    val fieldColors = OutlinedTextFieldDefaults.colors(
        focusedBorderColor = scheme.secondary,
        focusedLabelColor = scheme.secondary,
        cursorColor = scheme.secondary,
    )
    var url by remember { mutableStateOf("") }
    var title by remember { mutableStateOf("") }
    var groupName by remember { mutableStateOf("") }
    var seasonText by remember { mutableStateOf("0") }
    var requirements by remember { mutableStateOf(DEFAULT_MANUAL_RSS_REQUIREMENTS) }
    var filters by remember { mutableStateOf(DEFAULT_MANUAL_RSS_FILTERS) }
    var filterDraft by remember { mutableStateOf("") }
    var downloadExisting by remember { mutableStateOf(true) }
    var detectedUrl by remember { mutableStateOf("") }
    var preview by remember { mutableStateOf<ManualRssResult?>(null) }
    var success by remember { mutableStateOf<ManualRssResult?>(null) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }

    fun buildRequest(dryRun: Boolean) = ManualRssRequest(
        url = url.trim(),
        title = title.trim(),
        groupName = groupName.trim(),
        season = (seasonText.toIntOrNull() ?: 0).coerceIn(0, 99),
        requirements = requirements,
        filters = filters,
        downloadExisting = downloadExisting,
        dryRun = dryRun,
    )

    OutlinedTextField(
        value = url,
        onValueChange = { next ->
            url = next
            error = ""
            success = null
            if (detectedUrl.isNotEmpty() && next.trim() != detectedUrl) {
                preview = null
            }
        },
        label = { Text("RSS / Atom 地址") },
        placeholder = { Text("https://example.com/feed.xml") },
        singleLine = true,
        shape = RoundedCornerShape(16.dp),
        colors = fieldColors,
        modifier = Modifier.fillMaxWidth(),
    )

    TonalActionPill(
        label = if (busy && preview == null) "正在检测…" else if (detectedUrl == url.trim() && preview != null) "重新检测 RSS" else "检测并预览 RSS",
        leadingIcon = Icons.Default.Search,
        enabled = url.trim().isNotEmpty() && !busy,
        emphasized = true,
        modifier = Modifier.fillMaxWidth(),
        onClick = {
            scope.launch {
                busy = true
                error = ""
                success = null
                runCatching { client.services.manualRss(buildRequest(dryRun = true)) }
                    .onSuccess { res ->
                        preview = res
                        detectedUrl = url.trim()
                        if (res.title.isNotBlank()) title = res.title
                        if (res.groupName.isNotBlank()) groupName = res.groupName
                        seasonText = res.season.toString()
                    }
                    .onFailure { error = it.userFacingMessage() }
                busy = false
            }
        },
    )

    if (preview != null && success == null) {
        val p = preview!!
        GlassCard(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        p.title.ifBlank { "未识别标题" },
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.weight(1f),
                    )
                    if (!p.alreadySubscribed) {
                        StatusPillBadge(
                            label = "识别 ${(p.analysis.confidence * 100).toInt()}%",
                            accentColor = if (p.analysis.confidence >= 0.6) StatusDownloading else scheme.secondary,
                        )
                    } else {
                        StatusPillBadge(label = "已订阅", accentColor = StatusDownloading)
                    }
                }
                Text(
                    "${p.groupName.ifBlank { "手动 RSS" }} · 第 ${p.season} 季 · ${p.itemCount} 条 · ${
                        if (downloadExisting) "可补 ${p.initialDownloadPlan.size} 集" else "不补已有集"
                    }",
                    style = MaterialTheme.typography.labelSmall,
                    color = scheme.onSurfaceVariant,
                )
                p.samples.take(3).forEach { sample ->
                    Text(
                        "· $sample",
                        style = MaterialTheme.typography.bodySmall,
                        color = scheme.onSurfaceVariant,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                if (p.analysis.warnings.isNotEmpty()) {
                    ErrorBanner(p.analysis.warnings.joinToString("；"))
                }
            }
        }
    }

    if (success != null) {
        GlassCard(Modifier.fillMaxWidth()) {
            Row(Modifier.padding(14.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Icon(Icons.Default.CheckCircle, null, tint = StatusDownloading, modifier = Modifier.size(22.dp))
                Column(Modifier.weight(1f)) {
                    Text(success!!.message.ifBlank { "手动 RSS 订阅已创建" }, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    Text("后续更新由订阅引擎自动拉取，可在片库查看。", style = MaterialTheme.typography.labelSmall, color = scheme.onSurfaceVariant)
                }
            }
        }
    } else if (preview?.alreadySubscribed != true) {
        OutlinedTextField(
            value = title,
            onValueChange = { title = it },
            label = { Text("作品名（留空自动识别）") },
            singleLine = true,
            shape = RoundedCornerShape(16.dp),
            colors = fieldColors,
            modifier = Modifier.fillMaxWidth(),
        )
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxWidth()) {
            OutlinedTextField(
                value = groupName,
                onValueChange = { groupName = it },
                label = { Text("字幕组（可选）") },
                singleLine = true,
                shape = RoundedCornerShape(16.dp),
                colors = fieldColors,
                modifier = Modifier.weight(1.6f),
            )
            OutlinedTextField(
                value = seasonText,
                onValueChange = { seasonText = it.filter(Char::isDigit).take(2) },
                label = { Text("季度") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                shape = RoundedCornerShape(16.dp),
                colors = fieldColors,
                modifier = Modifier.weight(0.9f),
            )
        }
        Text("排除词", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            filters.forEach { term ->
                Surface(
                    onClick = { filters = filters - term },
                    shape = RoundedCornerShape(12.dp),
                    color = scheme.secondaryContainer,
                ) {
                    Row(
                        Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        Text(term, style = MaterialTheme.typography.labelSmall, color = scheme.secondary)
                        Icon(Icons.Default.Close, "移除 $term", tint = scheme.secondary, modifier = Modifier.size(13.dp))
                    }
                }
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(
                value = filterDraft,
                onValueChange = { filterDraft = it },
                placeholder = { Text("添加排除词，如 720p") },
                singleLine = true,
                shape = RoundedCornerShape(16.dp),
                colors = fieldColors,
                modifier = Modifier.weight(1f),
            )
            TonalActionPill(
                label = "添加",
                leadingIcon = Icons.Default.Add,
                enabled = filterDraft.trim().isNotEmpty(),
                onClick = {
                    val word = filterDraft.trim()
                    if (word.isNotEmpty() && word !in filters) filters = filters + word
                    filterDraft = ""
                },
            )
        }
        OutlinedTextField(
            value = requirements,
            onValueChange = { requirements = it },
            label = { Text("资源要求") },
            minLines = 2,
            maxLines = 4,
            shape = RoundedCornerShape(16.dp),
            colors = fieldColors,
            modifier = Modifier.fillMaxWidth(),
        )
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(Modifier.weight(1f).padding(end = 10.dp)) {
                Text("立即下载 RSS 中已有剧集", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                Text("关闭后仅保存订阅并等待后续新集。", style = MaterialTheme.typography.labelSmall, color = scheme.onSurfaceVariant)
            }
            Switch(checked = downloadExisting, onCheckedChange = { downloadExisting = it })
        }
        if (error.isNotBlank()) ErrorBanner(error)
        Button(
            onClick = {
                scope.launch {
                    busy = true
                    error = ""
                    runCatching { client.services.manualRss(buildRequest(dryRun = false)) }
                        .onSuccess { res ->
                            success = res
                            preview = res
                            onSubscribed()
                        }
                        .onFailure { error = it.userFacingMessage() }
                    busy = false
                }
            },
            enabled = url.trim().isNotEmpty() && !busy,
            shape = RoundedCornerShape(16.dp),
            modifier = Modifier.fillMaxWidth().height(50.dp),
        ) {
            if (busy) {
                CircularProgressIndicator(Modifier.size(18.dp), color = scheme.onPrimary, strokeWidth = 2.dp)
                Spacer(Modifier.width(8.dp))
            }
            Text("确认添加订阅", fontWeight = FontWeight.Bold)
        }
    }
}

@Composable
private fun ManualRssManageSection(
    client: AniPlayerClient,
    items: List<ManualRssSubscription>,
    loading: Boolean,
    error: String,
    onReload: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var editingId by remember { mutableStateOf<Int?>(null) }
    var editTitle by remember { mutableStateOf("") }
    var editGroup by remember { mutableStateOf("") }
    var editSeason by remember { mutableStateOf("1") }
    var busyId by remember { mutableStateOf<Int?>(null) }
    var actionError by remember { mutableStateOf("") }

    if (error.isNotBlank()) ErrorBanner(error)
    if (actionError.isNotBlank()) ErrorBanner(actionError)
    if (loading && items.isEmpty()) {
        CenteredProgress("正在读取手动 RSS 订阅…", Modifier.fillMaxWidth().heightIn(min = 140.dp))
        return
    }
    if (items.isEmpty()) {
        Text(
            "还没有添加过手动 RSS 订阅。",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(vertical = 24.dp),
        )
        return
    }
    items.forEach { item ->
        val isEditing = editingId == item.rssId
        val isBusy = busyId == item.rssId
        GlassCard(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(item.title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        Text(
                            "${item.groupName.ifBlank { "手动 RSS" }} · 第 ${item.season} 季 · ${item.sourceHost}",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    IconButton(
                        onClick = {
                            if (isEditing) {
                                editingId = null
                            } else {
                                editingId = item.rssId
                                editTitle = item.title
                                editGroup = item.groupName
                                editSeason = item.season.toString()
                            }
                        },
                        enabled = !isBusy,
                    ) {
                        Icon(Icons.Default.Edit, "编辑 ${item.title}", tint = MaterialTheme.colorScheme.secondary, modifier = Modifier.size(18.dp))
                    }
                    IconButton(
                        onClick = {
                            scope.launch {
                                busyId = item.rssId
                                actionError = ""
                                runCatching { client.services.manualRssDelete(item.rssId) }
                                    .onSuccess { onReload() }
                                    .onFailure { actionError = it.userFacingMessage() }
                                busyId = null
                            }
                        },
                        enabled = !isBusy,
                    ) {
                        Icon(Icons.Default.DeleteOutline, "删除 ${item.title}", tint = MaterialTheme.colorScheme.error, modifier = Modifier.size(18.dp))
                    }
                }
                if (item.filters.isNotEmpty()) {
                    Text(
                        "排除词：${item.filters.joinToString("、")}",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                if (isEditing) {
                    OutlinedTextField(
                        value = editTitle,
                        onValueChange = { editTitle = it },
                        label = { Text("作品名") },
                        singleLine = true,
                        shape = RoundedCornerShape(14.dp),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(
                            value = editGroup,
                            onValueChange = { editGroup = it },
                            label = { Text("字幕组") },
                            singleLine = true,
                            shape = RoundedCornerShape(14.dp),
                            modifier = Modifier.weight(1.6f),
                        )
                        OutlinedTextField(
                            value = editSeason,
                            onValueChange = { editSeason = it.filter(Char::isDigit).take(2) },
                            label = { Text("季度") },
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            shape = RoundedCornerShape(14.dp),
                            modifier = Modifier.weight(0.9f),
                        )
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        TonalActionPill(
                            label = if (isBusy) "保存中…" else "保存修改",
                            emphasized = true,
                            enabled = !isBusy,
                            onClick = {
                                scope.launch {
                                    busyId = item.rssId
                                    actionError = ""
                                    runCatching {
                                        client.services.manualRssUpdate(
                                            item.rssId,
                                            ManualRssUpdateRequest(
                                                title = editTitle.trim().ifBlank { null },
                                                groupName = editGroup.trim().ifBlank { null },
                                                season = editSeason.toIntOrNull(),
                                            ),
                                        )
                                    }.onSuccess {
                                        editingId = null
                                        onReload()
                                    }.onFailure { actionError = it.userFacingMessage() }
                                    busyId = null
                                }
                            },
                        )
                        TonalActionPill(label = "取消", onClick = { editingId = null })
                    }
                }
            }
        }
    }
}
