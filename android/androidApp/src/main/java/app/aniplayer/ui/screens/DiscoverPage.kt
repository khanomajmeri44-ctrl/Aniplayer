package app.aniplayer.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.luminance
import app.aniplayer.ui.components.PolishedSearchField
import app.aniplayer.ui.components.SoftIconBadge
import app.aniplayer.ui.components.TonalActionPill
import app.aniplayer.ui.components.cardHairlineBorder
import app.aniplayer.ui.components.tvFocusHighlight
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Groups
import androidx.compose.material.icons.filled.RssFeed
import app.aniplayer.ui.components.HeaderCircleButton
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import app.aniplayer.ui.theme.GlassFilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import app.aniplayer.ui.theme.GlassModalBottomSheet as ModalBottomSheet
import androidx.compose.ui.graphics.Color
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import app.aniplayer.ui.theme.*
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.MikanCard
import app.aniplayer.shared.model.MikanDetail
import app.aniplayer.shared.model.MikanGroup
import app.aniplayer.shared.model.SubscribeRequest
import app.aniplayer.shared.model.User
import app.aniplayer.shared.model.WatchRoom
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.ui.components.PosterCardSkeleton
import app.aniplayer.ui.components.CenteredProgress
import app.aniplayer.ui.components.EmptyState
import app.aniplayer.ui.components.ErrorBanner
import app.aniplayer.ui.components.RatingText
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import java.util.UUID

private val DAYS = listOf(
    "Sun" to "周日", "Sat" to "周六", "Fri" to "周五", "Thu" to "周四", "Wed" to "周三", "Tue" to "周二", "Mon" to "周一",
    "Mov" to "剧场版", "OVA" to "OVA",
)

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun DiscoverScreen(
    client: AniPlayerClient,
    user: User,
    onPlayRoom: (WatchRoom) -> Unit,
    onOpenLocal: (Int) -> Unit = {},
    externalMikan: Int? = null,
    onExternalMikanConsumed: () -> Unit = {},
    externalQuery: String? = null,
    onExternalQueryConsumed: () -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val scope = rememberCoroutineScope()
    var day by rememberSaveable { mutableStateOf("Sun") }
    var searchText by rememberSaveable { mutableStateOf("") }
    var query by rememberSaveable { mutableStateOf("") }
    var items by remember { mutableStateOf<List<MikanCard>>(emptyList()) }
    var selected by remember { mutableStateOf<MikanDetail?>(null) }
    var quickFollow by remember { mutableStateOf(true) }
    // 快速追番默认提示词：读「我的-设置-追番提示词」中的用户自定义（默认内置文案）
    val context = androidx.compose.ui.platform.LocalContext.current
    var requirements by remember {
        mutableStateOf(app.aniplayer.platform.PlaybackDisplayPrefs.followRequirements(context))
    }
    var groupId by remember { mutableStateOf<Int?>(null) }
    var filters by rememberSaveable { mutableStateOf(listOf("720p", "繁体")) }
    var statusMessage by remember { mutableStateOf("") }
    var errorMessage by remember { mutableStateOf("") }
    var listingError by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    var rooms by remember { mutableStateOf<List<WatchRoom>>(emptyList()) }
    var manualRssOpen by remember { mutableStateOf(false) }
    val canManualRss = user.isAdmin || user.permissions.contains("subscription.create")

    LaunchedEffect(day, query) {
        // 切换周几/搜索词先清空上一组列表: items 不随选中项归属, 网络慢或失败时
        // 旧一天的列表会顶着新标题继续显示——正是「切换周几不生效」的观感
        // （2026-10-03 凌晨生产被 NAS 卡死拖垮、请求超时的时段集中暴露）。
        // 清空后加载中出骨架、失败出空态+错误条, 所见即所选。
        items = emptyList()
        // 先补水缓存秒出列表；网络回来后覆盖。网络失败显示空态与错误条。
        loading = true
        listingError = ""
        runCatching {
            client.mikanListingHydrated(day, query) { cached -> items = cached.items }
        }.onSuccess { payload -> items = payload.items }
            .onFailure { caught ->
                // 与片库/详情页同语义：已有缓存内容时明示「刷新失败，显示已缓存内容」，
                // 裸错误文案会让用户误把缓存列表当成服务端现状（2e3de002 曾简化掉）。
                listingError = if (items.isEmpty()) {
                    caught.userFacingMessage()
                } else {
                    "刷新失败，显示已缓存内容：${caught.userFacingMessage()}"
                }
            }
        loading = false
    }
    // 一起看房间列表轮询：STARTED 门控（repeatOnLifecycle），退后台即停，
    // 不再整夜每 5s 打一次服务器；回前台立即补拉一次。
    val roomPollOwner = LocalLifecycleOwner.current
    LaunchedEffect(Unit) {
        roomPollOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                runCatching { client.services.watchRooms() }.onSuccess { rooms = it.rooms }
                kotlinx.coroutines.delay(5_000)
            }
        }
    }

    var pendingMikan by remember { mutableStateOf<Int?>(null) }
    var sheetGeneration by remember { mutableStateOf(0L) }
    var previewGeneration by remember { mutableStateOf(0L) }
    var previewLoading by remember { mutableStateOf(false) }
    var previewError by remember { mutableStateOf("") }
    var subscribingSheet by remember { mutableStateOf<Long?>(null) }
    val subscribing = subscribingSheet == sheetGeneration
    fun closeMikan() {
        sheetGeneration++
        previewGeneration++
        pendingMikan = null
        selected = null
        previewLoading = false
        previewError = ""
        statusMessage = ""
        errorMessage = ""
    }
    fun openMikan(id: Int, subgroupId: Int? = null) {
        if (subgroupId == null) {
            sheetGeneration++
            selected = null
            groupId = null
            statusMessage = ""
            errorMessage = ""
        }
        pendingMikan = id
        previewLoading = true
        previewError = ""
        previewGeneration++
        val sheetToken = sheetGeneration
        val requestToken = previewGeneration
        fun isCurrentRequest() = sheetGeneration == sheetToken && previewGeneration == requestToken && pendingMikan == id
        scope.launch {
            try {
                val detail = client.services.mikanDetail(id, subgroupId)
                if (isCurrentRequest()) {
                    selected = detail
                    if (subgroupId == null) {
                        groupId = detail.groups
                            .firstOrNull { !it.alreadySubscribed && !it.subscribed }?.id
                    }
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                if (isCurrentRequest()) previewError = error.userFacingMessage()
            } finally {
                if (isCurrentRequest()) previewLoading = false
            }
        }
    }
    // 手动选择字幕组后带 subgroup_id 重新拉详情：服务端返回该组 RSS 最近条目做预览。
    fun refreshRssPreview(id: Int, subgroupId: Int) {
        previewLoading = true
        previewError = ""
        openMikan(id, subgroupId)
    }
    // 从 AI 找番页跨 Tab 跳转：消费待处理的 mikan id 打开字幕组面板。
    LaunchedEffect(externalMikan) {
        externalMikan?.let { id ->
            openMikan(id)
            onExternalMikanConsumed()
        }
    }
    // 从人物详情页点击非本地作品跳转：自动按作品名在发现页搜索。
    LaunchedEffect(externalQuery) {
        externalQuery?.takeIf { it.isNotBlank() }?.let { q ->
            searchText = q
            query = q
            onExternalQueryConsumed()
        }
    }
    val adaptive = LocalAdaptiveLayout.current
    val pagePadding = catalogPagePadding()
    GlassPage(modifier = modifier, header = {
        val scheme = MaterialTheme.colorScheme
        val dark = scheme.surface.luminance() < 0.3f
        val searchBox: @Composable (Modifier) -> Unit = { mod ->
            PolishedSearchField(
                value = searchText,
                onValueChange = { searchText = it },
                placeholder = "搜索番剧",
                modifier = mod,
                trailingAction = {
                    Surface(
                        onClick = { query = searchText.trim() },
                        shape = RoundedCornerShape(14.dp),
                        color = scheme.primaryContainer,
                        modifier = Modifier.padding(end = 4.dp).heightIn(min = 38.dp),
                    ) {
                        androidx.compose.foundation.layout.Box(
                            Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                "搜索",
                                style = MaterialTheme.typography.labelLarge,
                                fontWeight = FontWeight.SemiBold,
                                color = scheme.onPrimaryContainer,
                            )
                        }
                    }
                },
            )
        }
        Column(Modifier.statusBarsPadding()) {
            Row(
                Modifier.fillMaxWidth().padding(horizontal = pagePadding, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Column(Modifier.weight(1f)) {
                    Text("发现", style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Bold)
                    Text("在一周的更新里，发现下一个故事", style = MaterialTheme.typography.bodySmall, color = scheme.onSurfaceVariant, modifier = Modifier.padding(top = 2.dp))
                }
                if (!adaptive.isPhone) {
                    searchBox(Modifier.width(if (adaptive.isTv) 360.dp else 300.dp))
                }
                if (canManualRss) {
                    HeaderCircleButton(
                        icon = Icons.Default.RssFeed,
                        contentDescription = "手动 RSS 订阅",
                        onClick = { manualRssOpen = true },
                        tint = scheme.secondary,
                    )
                }
            }
            val trackShape = RoundedCornerShape(18.dp)
            BoxWithConstraints(
                Modifier
                    .fillMaxWidth()
                    .padding(horizontal = pagePadding)
                    .clip(trackShape)
                    .background(scheme.surfaceContainerLow.copy(alpha = if (dark) 0.85f else 0.92f))
                    .border(0.75.dp, scheme.outlineVariant.copy(alpha = 0.55f), trackShape)
                    .padding(4.dp),
            ) {
                val dayWidth = ((maxWidth - 12.dp) / 7).coerceAtLeast(42.dp)
                LazyRow(horizontalArrangement = Arrangement.spacedBy(2.dp)) {
                    items(DAYS.take(7).reversed(), key = { it.first }) { (value, label) ->
                        val active = day == value && query.isBlank()
                        val pillShape = RoundedCornerShape(14.dp)
                        val dayInteraction = remember { androidx.compose.foundation.interaction.MutableInteractionSource() }
                        Surface(
                            onClick = { day = value; query = ""; searchText = "" },
                            interactionSource = dayInteraction,
                            shape = pillShape,
                            color = if (active) scheme.primary else Color.Transparent,
                            shadowElevation = if (active && !dark) 2.dp else 0.dp,
                            modifier = Modifier
                                .width(dayWidth)
                                .heightIn(min = 44.dp)
                                .tvFocusHighlight(pillShape, interactionSource = dayInteraction, tvScale = 1.03f, padScale = 1.015f),
                        ) {
                            androidx.compose.foundation.layout.Box(contentAlignment = Alignment.Center) {
                                Text(
                                    if (!adaptive.isPhone) label else label.removePrefix("周"),
                                    style = MaterialTheme.typography.titleSmall,
                                    fontWeight = if (active) FontWeight.Bold else FontWeight.Medium,
                                    color = if (active) scheme.onPrimary else scheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                }
            }
            FlowRow(
                Modifier.fillMaxWidth().padding(horizontal = pagePadding, vertical = 4.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                DAYS.drop(7).forEach { (value, label) ->
                    CatalogFilterButton(day == value && query.isBlank(), { day = value; query = ""; searchText = "" }, label)
                }
            }
            if (adaptive.isPhone) {
                searchBox(Modifier.padding(horizontal = pagePadding).padding(bottom = 6.dp))
            }
        }
    }) {
        LazyVerticalGrid(
            columns = GridCells.Fixed(adaptive.posterGridColumns),
            horizontalArrangement = Arrangement.spacedBy(adaptive.cardSpacing),
            verticalArrangement = Arrangement.spacedBy(adaptive.cardSpacing),
            contentPadding = PaddingValues(start = pagePadding, end = pagePadding, top = 12.dp + LocalGlassTop.current, bottom = 12.dp + LocalDockBottom.current),
            modifier = Modifier.fillMaxSize(),
        ) {
            // Keep a stable first row while the calendar and room poll complete in
            // either order. Inserting above a keyed skeleton can otherwise preserve
            // its scroll position and hide the incoming row under the glass header.
            item(key = "discover-header", span = { GridItemSpan(maxLineSpan) }) {
                Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(adaptive.cardSpacing)) {
                    if (listingError.isNotBlank()) ErrorBanner(listingError)
                    if (rooms.isNotEmpty()) DiscoverRooms(rooms, onPlayRoom)
                    if (loading || items.isNotEmpty()) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text(if (query.isNotBlank()) "搜索结果" else DAYS.firstOrNull { it.first == day }?.second.orEmpty().let { if (day in setOf("Mov", "OVA")) it else "${it}更新" },
                                style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                            if (items.isNotEmpty()) Text("${items.size} 部", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    } else {
                        EmptyState(if (listingError.isNotBlank()) "暂时无法读取作品，请检查连接后重试" else if (query.isBlank()) "当前分类暂时没有收录作品" else "没有找到符合搜索条件的番剧",
                            modifier = Modifier.fillMaxWidth().padding(vertical = 48.dp), illustrationPath = if (query.isBlank()) "/static/empty-state.png" else "/static/search-empty.png")
                    }
                }
            }
            if (loading && items.isEmpty()) {
                items(6, key = { "skeleton:$it" }) { PosterCardSkeleton() }
            } else {
                items(items, key = { it.id }) { card ->
                    MediaCoverCard(card.title, card.bestImage, { openMikan(card.id) }) {
                        RatingText(card.bangumi?.bestScore, card.bangumi?.bestTotal)
                        card.updateText?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 3.dp)) }
                    }
                }
            }
            item(span = { GridItemSpan(maxLineSpan) }) { Spacer(Modifier.navigationBarsPadding().height(4.dp)) }
        }
    }

    if (manualRssOpen) {
        ManualRssSheet(
            client = client,
            onDismiss = { manualRssOpen = false },
            onSubscribed = { client.libraryStore.refresh(false) },
        )
    }

    pendingMikan?.takeIf { selected == null }?.let { id ->
        ModalBottomSheet(onDismissRequest = { closeMikan() }, containerColor = if (ThemeState.liquidGlass) Color.Transparent else MaterialTheme.colorScheme.surfaceContainerLow) {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = pagePadding).padding(bottom = 24.dp)) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("追番", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                    IconButton(onClick = { closeMikan() }, modifier = Modifier.size(48.dp)) { Icon(Icons.Default.Close, "关闭追番面板") }
                }
                if (previewLoading) CenteredProgress("正在读取作品…", Modifier.fillMaxWidth().heightIn(min = 160.dp))
                else {
                    ErrorBanner(previewError)
                    OutlinedButton(onClick = { openMikan(id) }, modifier = Modifier.fillMaxWidth().padding(top = 12.dp).heightIn(min = 48.dp)) {
                        Text("重新读取", color = MaterialTheme.colorScheme.secondary)
                    }
                }
            }
        }
    }

    if (selected != null) {
        ModalBottomSheet(
            onDismissRequest = { closeMikan() },
            containerColor = if (app.aniplayer.ui.theme.ThemeState.liquidGlass) Color.Transparent else MaterialTheme.colorScheme.surfaceContainerLow,
        ) {
            val detail = selected!!
            // 内容可滚动：字幕组/排除词较多时确认按钮必须始终可达（此前 Column
            // 不可滚动, 按钮被挤出屏幕且无法滚回, 表现为“没有确认按钮”）。
            Column(
                Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp)
                    .padding(bottom = 24.dp + app.aniplayer.ui.theme.LocalDockBottom.current),
            ) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(detail.title, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                    IconButton(onClick = { closeMikan() }, modifier = Modifier.size(48.dp)) { Icon(Icons.Default.Close, "关闭追番面板") }
                }
                RatingText(detail.bangumi?.bestScore, detail.bangumi?.bestTotal, Modifier.padding(top = 2.dp))
                detail.summary?.let {
                    Text(
                        it,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 4,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.padding(top = 6.dp),
                    )
                }
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp)) {
                    Checkbox(checked = quickFollow, onCheckedChange = { quickFollow = it })
                    Column(Modifier.padding(start = 4.dp)) {
                        Text("一键快速自动追番", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold)
                        Text("自动选择最早发布的符合要求资源", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                if (quickFollow) {
                    OutlinedTextField(
                        value = requirements,
                        onValueChange = { requirements = it },
                        label = { Text("资源要求") },
                        shape = RoundedCornerShape(18.dp),
                        colors = OutlinedTextFieldDefaults.colors(focusedBorderColor = MaterialTheme.colorScheme.secondary, focusedLabelColor = MaterialTheme.colorScheme.secondary, cursorColor = MaterialTheme.colorScheme.secondary),
                        minLines = 3,
                        modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
                    )
                } else {
                    Text("字幕组", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 8.dp))
                    detail.groups.forEach { group: MikanGroup ->
                        val disabled = group.alreadySubscribed || group.subscribed
                        GlassFilterChip(
                            selected = groupId == group.id,
                            onClick = {
                                groupId = group.id
                                refreshRssPreview(detail.id, group.id)
                            },
                            enabled = !disabled,
                            label = { Text(if (group.alreadySubscribed) "${group.name}（已订阅）" else group.name) },
                            modifier = Modifier.padding(vertical = 2.dp).heightIn(min = 48.dp),
                        )
                    }
                    // RSS 预览：让用户确认前看到该字幕组最近的资源与排除词过滤结果
                    Text(
                        "RSS 预览（最近更新）",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.padding(top = 10.dp),
                    )
                    if (previewLoading) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            modifier = Modifier.fillMaxWidth().padding(vertical = 10.dp),
                        ) {
                            CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                            Text("正在读取 RSS…", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    } else if (previewError.isNotBlank()) {
                        Text(
                            "RSS 预览获取失败：$previewError",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(vertical = 8.dp),
                        )
                    } else {
                        val preview = detail.rssPreview
                        if (preview.isEmpty()) {
                            Text(
                                "该字幕组 RSS 暂无条目",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(vertical = 8.dp),
                            )
                        } else {
                            Column(
                                Modifier
                                    .fillMaxWidth()
                                    .heightIn(max = 220.dp)
                                    .verticalScroll(rememberScrollState())
                                    .padding(top = 4.dp),
                                verticalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                preview.forEach { item ->
                                    val excluded = filters.any { subscriptionFilterMatches(item.name, it) }
                                    Column(Modifier.fillMaxWidth().alpha(if (excluded) 0.45f else 1f)) {
                                        Text(
                                            item.name,
                                            style = MaterialTheme.typography.bodySmall,
                                            maxLines = 2,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                                            rssPreviewDate(item.pubdate)?.let { date ->
                                                Text(
                                                    date,
                                                    style = MaterialTheme.typography.labelSmall,
                                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                )
                                            }
                                            if (excluded) {
                                                Text(
                                                    "命中排除词，订阅后不会下载",
                                                    style = MaterialTheme.typography.labelSmall,
                                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                )
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                    Text("排除词", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 8.dp))
                    var newFilter by remember { mutableStateOf("") }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
                    ) {
                        OutlinedTextField(
                            value = newFilter,
                            onValueChange = { newFilter = it },
                            placeholder = { Text("添加排除词") },
                            shape = RoundedCornerShape(18.dp),
                            colors = OutlinedTextFieldDefaults.colors(focusedBorderColor = MaterialTheme.colorScheme.secondary, focusedLabelColor = MaterialTheme.colorScheme.secondary, cursorColor = MaterialTheme.colorScheme.secondary),
                            singleLine = true,
                            modifier = Modifier.weight(1f).heightIn(min = 52.dp),
                        )
                        Button(
                            onClick = { val v = newFilter.trim(); if (v.isNotBlank() && v !in filters) filters = filters + v; newFilter = "" },
                            enabled = newFilter.isNotBlank(),
                        ) { Text("添加") }
                    }
                    if (filters.isNotEmpty()) {
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.fillMaxWidth().padding(top = 4.dp)) {
                            filters.forEach { filter ->
                                GlassFilterChip(
                                    selected = true,
                                    onClick = { filters = filters - filter },
                                    label = { Text("$filter ✕") },
                                )
                            }
                        }
                    }
                }
                Button(
                    onClick = {
                        val sheetToken = sheetGeneration
                        val request = SubscribeRequest(
                            mikanBangumiId = detail.id,
                            subgroupId = if (quickFollow) null else groupId,
                            filters = filters,
                            quickAuto = quickFollow,
                            requirements = requirements.takeIf { quickFollow },
                            displayTitle = detail.title,
                            clientActionKey = UUID.randomUUID().toString(),
                        )
                        fun isCurrentSheet() = sheetGeneration == sheetToken && pendingMikan == detail.id
                        subscribingSheet = sheetToken
                        statusMessage = ""
                        errorMessage = ""
                        // A submitted action continues after closing; only its sheet feedback expires.
                        scope.launch {
                            try {
                                client.services.subscribe(request)
                                if (isCurrentSheet()) statusMessage = "已加入后台任务，可在“任务”页查看进度。"
                            } catch (cancelled: CancellationException) {
                                throw cancelled
                            } catch (error: Exception) {
                                if (isCurrentSheet()) errorMessage = error.userFacingMessage()
                            } finally {
                                if (subscribingSheet == sheetToken) subscribingSheet = null
                            }
                        }
                    },
                    enabled = (quickFollow || groupId != null) && !subscribing,
                    modifier = Modifier.fillMaxWidth().padding(top = 12.dp).heightIn(min = 48.dp),
                ) {
                    // 手动模式按钮明确为「确认追番」：字幕组/排除词/RSS 预览确认后再提交
                    Text(
                        when {
                            subscribing -> "正在提交…"
                            quickFollow -> "追番"
                            else -> "确认追番"
                        },
                    )
                }
                if (statusMessage.isNotBlank()) {
                    Text(statusMessage, color = MaterialTheme.colorScheme.secondary, style = MaterialTheme.typography.labelMedium, modifier = Modifier.padding(top = 6.dp))
                }
                ErrorBanner(errorMessage, Modifier.padding(top = 6.dp))
            }
        }
    }
}

/** 与后端 filter_matches_title 同语义: 先按正则匹配, 非法正则回退大小写不敏感包含。 */
internal fun subscriptionFilterMatches(title: String, filterText: String): Boolean {
    val text = filterText.trim()
    if (text.isEmpty()) return false
    return try {
        Regex(text, RegexOption.IGNORE_CASE).containsMatchIn(title)
    } catch (_: Exception) {
        title.contains(text, ignoreCase = true)
    }
}

/** 预览时间展示: ISO 取日期部分, RFC1123 截前 16 字符（"Thu, 18 Sep 2025"）。 */
internal fun rssPreviewDate(raw: String?): String? {
    val text = raw?.trim().takeUnless { it.isNullOrEmpty() } ?: return null
    return text.substringBefore("T").take(16)
}


@Composable
private fun DiscoverRooms(rooms: List<WatchRoom>, onPlayRoom: (WatchRoom) -> Unit) {
    GlassCard(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("一起看 · ${rooms.size} 个房间", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            rooms.forEach { room ->
                Row(
                    Modifier
                        .fillMaxWidth()
                        .heightIn(min = 52.dp)
                        .clip(RoundedCornerShape(14.dp))
                        .clickable(enabled = room.hostConnected) { onPlayRoom(room) }
                        .padding(vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    SoftIconBadge(
                        icon = Icons.Default.Groups,
                        size = 42.dp,
                        iconSize = 22.dp,
                        cornerRadius = 13.dp,
                    )
                    Column(Modifier.weight(1f).padding(horizontal = 12.dp)) {
                        Text(room.name, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        val details = listOf(room.title, room.hostUsername, "${room.members} 人")
                            .filter(String::isNotBlank).joinToString(" · ")
                        Text(details, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    }
                    Surface(
                        shape = RoundedCornerShape(12.dp),
                        color = if (room.hostConnected) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceVariant,
                    ) {
                        Text(
                            if (room.hostConnected) "加入" else "等待房主",
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = if (room.hostConnected) MaterialTheme.colorScheme.onPrimaryContainer else MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 7.dp),
                        )
                    }
                }
            }
        }
    }
}
