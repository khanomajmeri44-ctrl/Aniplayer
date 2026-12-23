package app.aniplayer.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import app.aniplayer.ui.components.HeaderCircleButton
import app.aniplayer.ui.components.PolishedSearchField
import app.aniplayer.ui.components.cardHairlineBorder
import app.aniplayer.ui.components.coverScrim
import app.aniplayer.ui.components.tvFocusHighlight
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.TextButton
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material.icons.filled.ChevronLeft
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.progressBarRangeInfo
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import app.aniplayer.ui.components.formatTime
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyGridState
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.VideoLibrary
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import app.aniplayer.ui.theme.*
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.CatalogSummary
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.store.LibraryViewState
import app.aniplayer.ui.components.EmptyState
import app.aniplayer.ui.components.RatingText
import app.aniplayer.ui.theme.StatusDownloading
import app.aniplayer.ui.components.PosterCardSkeleton
import app.aniplayer.ui.components.pressScale
import app.aniplayer.ui.components.ThinProgress
import coil3.compose.AsyncImage
import kotlinx.coroutines.launch
import java.net.URI

/**
 * 片库页面跨页面状态：滚动位置、搜索词、筛选与排序。
 * 实例必须由 AnimatedContent 之外持有——页面切换会丢弃组合内状态，
 * 从播放页/详情页返回片库时才能恢复之前的浏览位置与筛选。
 */
class LibraryUiState {
    val gridState = LazyGridState()
    var query by androidx.compose.runtime.mutableStateOf("")
    var filter by androidx.compose.runtime.mutableStateOf("all")
    var mineOnly by androidx.compose.runtime.mutableStateOf(false)

    /** 默认按上次观看时间排序（退出重进保留上次选择, 见 [LibraryViewPrefs]）。 */
    var sort by androidx.compose.runtime.mutableStateOf(LibraryViewPrefs.SORT_LAST_WATCHED)
}

/** 片库筛选/排序的本机持久化：退出重进保留选择状态。 */
object LibraryViewPrefs {
    const val SORT_LAST_WATCHED = "watched"
    const val SORT_UPDATED = "updated"
    private const val PREFS = "library_view"

    fun load(context: android.content.Context, state: LibraryUiState) {
        val prefs = context.getSharedPreferences(PREFS, android.content.Context.MODE_PRIVATE)
        state.filter = prefs.getString("filter", "all") ?: "all"
        state.mineOnly = prefs.getBoolean("mine_only", false)
        state.sort = prefs.getString("sort", SORT_LAST_WATCHED) ?: SORT_LAST_WATCHED
    }

    fun save(context: android.content.Context, state: LibraryUiState) {
        context.getSharedPreferences(PREFS, android.content.Context.MODE_PRIVATE).edit()
            .putString("filter", state.filter)
            .putBoolean("mine_only", state.mineOnly)
            .putString("sort", state.sort)
            .apply()
    }
}

/** 与网页端 collapseSeries 对齐：同一 series_key 折叠为一张卡片并聚合进度。 */
fun collapseSeries(items: List<CatalogItem>): List<CatalogItem> {
    val groups = LinkedHashMap<String, List<CatalogItem>>()
    for (item in items) {
        val key = item.seriesKey ?: "item-${item.id}"
        groups[key] = (groups[key] ?: emptyList()) + item
    }
    return groups.values.map { group ->
        val sorted = group.sortedBy { it.id }
        val primary = sorted.first()
        if (group.size == 1) return@map primary
        val allowed = primary.seriesEntries.map { it.id }.toSet()
        val installments = if (allowed.isEmpty()) sorted else sorted.filter { it.id in allowed }
        val expected = installments.sumOf { it.summary?.expectedCount ?: 0 }
        val landed = installments.sumOf { it.summary?.landedCount ?: 0 }
        primary.copy(
            title = primary.seriesTitle ?: primary.title,
            officialCompleted = installments.all { it.officialCompleted },
            followed = installments.any { it.followed },
            userFollowed = installments.any { it.userFollowed },
            summary = (primary.summary ?: CatalogSummary()).copy(expectedCount = expected, landedCount = landed),
            latestEpisodeAt = group.maxOf { it.latestEpisodeAt },
        )
    }
}

/** 继续观看：过滤已完成/刚开头，每部番只保留最新在看的一集，按最近更新排序。 */
fun buildResumeEntries(
    progressItems: Collection<WatchProgress>,
    items: List<CatalogItem>,
): List<Pair<WatchProgress, CatalogItem>> {
    val byId = items.associateBy { it.id }
    return progressItems
        .filter { it.duration > 0 && !it.completed && it.position > 5 && it.position < it.duration * 0.96 }
        .groupBy { it.bangumiId }
        .mapNotNull { (_, entries) ->
            val latest = entries.maxByOrNull { it.updatedAt } ?: return@mapNotNull null
            byId[latest.bangumiId]?.let { latest to it }
        }
        .sortedByDescending { it.first.updatedAt }
        .take(10)
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun LibraryScreen(
    client: AniPlayerClient,
    username: String,
    onOpen: (Int) -> Unit,
    onPlayResume: (WatchProgress, CatalogItem) -> Unit,
    uiState: LibraryUiState = remember { LibraryUiState() },
    onDiscover: (() -> Unit)? = null,
) {
    val state by client.libraryStore.state.collectAsStateWithLifecycle()
    val scope = rememberCoroutineScope()
    var progressItems by remember { mutableStateOf<List<WatchProgress>>(emptyList()) }
    // 每次回到片库（切 Tab/前台）后台刷新一次：追番、下载任务数等变化即时反映到统计条与角标。
    // refresh(false) 走 stale-while-revalidate，先用缓存即时渲染再网络更新，不会闪加载态。
    LaunchedEffect(Unit) { client.libraryStore.refresh(false) }
    // 内容就绪后预热前几部番的剧集目录到磁盘缓存：首次点进详情也能 0.1s 级直接渲染（无需等网络）。
    // key 用前 6 部的 id 列表而不是整个 state 对象：每次 refresh(false)/追番切换
    // 都产生新的 Content 实例，按对象做 key 会把同样的目录重复下载一遍。
    val prewarmIds = (state as? LibraryViewState.Content)?.items?.take(6)?.map { it.id } ?: emptyList()
    LaunchedEffect(prewarmIds) {
        for (item in prewarmIds) {
            runCatching {
                val catalog = client.services.episodes(item)
                // 整季剧集目录可达数百 KB：写盘 + JSON 序列化放 IO，
                // 否则片库首屏内容出现后主线程会连续卡顿 6 次。
                kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                    client.cache.put("episodes:" + item + ":v1", catalog)
                }
            }
        }
    }
    // 每次回到前台都重取观看进度（对齐网页端 refetchOnMount），避免断点续播栏过期。
    val lifecycleOwner = androidx.lifecycle.compose.LocalLifecycleOwner.current
    DisposableEffect(lifecycleOwner, client) {
        // 先即时补水上次缓存的进度（冷启动秒出继续观看），再由观察者/首拉刷新。
        val observer = androidx.lifecycle.LifecycleEventObserver { _, event ->
            if (event == androidx.lifecycle.Lifecycle.Event.ON_RESUME) {
                scope.launch {
                    runCatching {
                        client.watchProgressHydrated { cached -> progressItems = cached.mediaItems.values.toList() }
                            .let { fresh -> progressItems = fresh.mediaItems.values.toList() }
                    }
                }
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        scope.launch {
            runCatching {
                client.watchProgressHydrated { cached -> progressItems = cached.mediaItems.values.toList() }
                    .let { fresh -> progressItems = fresh.mediaItems.values.toList() }
            }
        }
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
        }
    }
    val context = androidx.compose.ui.platform.LocalContext.current
    LaunchedEffect(uiState.filter, uiState.mineOnly, uiState.sort) {
        LibraryViewPrefs.save(context, uiState)
    }
    val stats = remember(state) {
        (state as? LibraryViewState.Content)?.items?.let { computeLibraryStats(it) }
    }
    GlassPage(header = {
        LibraryHeader(
            username = username,
            uiState = uiState,
            stats = stats,
            onRefresh = { client.libraryStore.refresh(true) },
        )
    }) {
            LibraryContent(
                state = state,
                client = client,
                onRefresh = { force -> client.libraryStore.refresh(force) },
                onOpen = onOpen,
                onPlayResume = onPlayResume,
                query = uiState.query,
                filter = uiState.filter,
                mineOnly = uiState.mineOnly,
                sort = uiState.sort,
                onSortChange = { uiState.sort = it },
                gridState = uiState.gridState,
                progressItems = progressItems,
                onFollow = { item, next ->
                    scope.launch {
                        runCatching { client.services.follow(item.id, next) }
                        client.libraryStore.refresh(false)
                    }
                },
                modifier = Modifier.fillMaxSize(),
                onDiscover = onDiscover,
            )
    }
}

/**
 * 内容级组合（instrumentation 测试直接使用）：空态文案、错误重试与标题点击行为保持不变。
 */
@Composable
internal fun LibraryContent(
    state: LibraryViewState,
    client: AniPlayerClient,
    onRefresh: (Boolean) -> Unit,
    onOpen: (Int) -> Unit,
    onPlayResume: (WatchProgress, CatalogItem) -> Unit,
    modifier: Modifier = Modifier,
    query: String = "",
    filter: String = "all",
    mineOnly: Boolean = false,
    sort: String = LibraryViewPrefs.SORT_LAST_WATCHED,
    onSortChange: (String) -> Unit = {},
    gridState: LazyGridState = androidx.compose.foundation.lazy.grid.rememberLazyGridState(),
    progressItems: List<WatchProgress> = emptyList(),
    onFollow: (CatalogItem, Boolean) -> Unit = { _, _ -> },
    onDiscover: (() -> Unit)? = null,
) {
    val adaptive = LocalAdaptiveLayout.current
    val pagePadding = catalogPagePadding()
    val columns = GridCells.Fixed(adaptive.posterGridColumns)
    val spacing = adaptive.cardSpacing
    when (val value = state) {
        LibraryViewState.Idle, LibraryViewState.Loading -> LazyVerticalGrid(
            columns = columns,
            modifier = modifier.fillMaxSize(),
            horizontalArrangement = Arrangement.spacedBy(spacing),
            verticalArrangement = Arrangement.spacedBy(spacing),
            contentPadding = PaddingValues(start = pagePadding, end = pagePadding, top = 12.dp + LocalGlassTop.current, bottom = 12.dp + LocalDockBottom.current),
            userScrollEnabled = false,
        ) {
            items(adaptive.posterGridColumns * 2, key = { it }) { PosterCardSkeleton(aspectRatio = 0.72f) }
        }
        LibraryViewState.Empty -> EmptyState("片库里还没有番剧", if (onDiscover != null) "去发现" else "刷新", onDiscover ?: { onRefresh(true) }, modifier, illustrationRes = app.aniplayer.R.drawable.library_empty)
        is LibraryViewState.Error -> EmptyState(value.message, "重试", { onRefresh(false) }, modifier)
        is LibraryViewState.Content -> {
            val needle = query.trim().lowercase()
            // 每部番剧的上次观看时间（成员番剧取最大值），供「上次观看」排序使用。
            val lastWatchByKey = remember(progressItems, value.items) {
                val idToKey = HashMap<Int, String>()
                for (item in value.items) idToKey[item.id] = item.seriesKey ?: "item-${item.id}"
                val byKey = HashMap<String, Double>()
                for (row in progressItems) {
                    if (row.updatedAt <= 0.0) continue
                    val key = idToKey[row.bangumiId] ?: continue
                    if (row.updatedAt > (byKey[key] ?: 0.0)) byKey[key] = row.updatedAt
                }
                byKey
            }
            // 折叠/筛选/继续观看只随输入变化重算，避免无关重组触发重复折叠。
            val collapsed = remember(value.items, needle, filter, mineOnly, sort, lastWatchByKey) {
                val filtered = collapseSeries(value.items).filter { item ->
                    val completed = item.officialCompleted
                    if (filter == "completed" && !completed) return@filter false
                    if (filter == "ongoing" && completed) return@filter false
                    if (mineOnly && !item.followedByUser) return@filter false
                    needle.isBlank() || "${item.title} ${item.rawTitle.orEmpty()} ${item.groupName.orEmpty()}".lowercase().contains(needle)
                }
                when (sort) {
                    "updated" -> filtered.sortedByDescending { it.latestEpisodeAt }
                    LibraryViewPrefs.SORT_LAST_WATCHED -> filtered.sortedByDescending { item ->
                        lastWatchByKey[item.seriesKey ?: "item-${item.id}"] ?: 0.0
                    }
                    "rating" -> filtered.sortedByDescending { it.bangumiTv?.subject?.rating?.score ?: 0.0 }
                    "progress" -> filtered.sortedByDescending { item ->
                        val summary = item.summary
                        if (summary != null && summary.expectedCount > 0) {
                            summary.landedCount.toDouble() / summary.expectedCount
                        } else {
                            0.0
                        }
                    }
                    else -> filtered
                }
            }
            val resume = remember(progressItems, value.items) {
                buildResumeEntries(progressItems, value.items)
            }
            // 预热「继续观看」头部的媒体信息+字幕目录（各自 30-60s 单飞缓存）：
            // 用户从卡片直达播放器时，open 的 meta 与默认字幕解析全部命中缓存，
            // 省下冷启动路径的两个网络往返（详情页已有同型预热，此路径原先没有）。
            val prewarmTarget = resume.firstOrNull()?.first
            LaunchedEffect(prewarmTarget?.bangumiId, prewarmTarget?.episode, prewarmTarget?.file, prewarmTarget?.episodeKind) {
                val target = prewarmTarget ?: return@LaunchedEffect
                runCatching {
                    client.services.videoMeta(target.bangumiId, target.episode, target.file, target.episodeKind)
                    client.services.subtitles(target.bangumiId, target.episode, target.file, target.episodeKind)
                }
            }
            val spotlight = remember(adaptive.isPhone, needle, resume, collapsed) {
                if (!adaptive.isPhone && needle.isBlank()) resolveFeaturedSpotlight(resume, collapsed) else null
            }
            LazyVerticalGrid(
                state = gridState,
                // 平板/电视按分辨率自适应列数：手机 2 列，Pad 3–5 列，TV 4–6 列
                columns = columns,
                modifier = modifier.fillMaxSize(),
                horizontalArrangement = Arrangement.spacedBy(spacing),
                verticalArrangement = Arrangement.spacedBy(if (adaptive.isPhone) 14.dp else spacing),
                contentPadding = PaddingValues(start = pagePadding, end = pagePadding, top = 12.dp + LocalGlassTop.current, bottom = 12.dp + LocalDockBottom.current),
            ) {
                if (!value.refreshError.isNullOrBlank()) {
                    item(span = { GridItemSpan(maxLineSpan) }) {
                        app.aniplayer.ui.components.ErrorBanner("刷新失败，显示已缓存内容：${value.refreshError}")
                    }
                }
                if (spotlight != null) {
                    item(span = { GridItemSpan(maxLineSpan) }) {
                        LibraryHeroSpotlight(
                            spotlight = spotlight,
                            onPlayResume = onPlayResume,
                            onOpen = onOpen,
                            modifier = Modifier.padding(bottom = 6.dp),
                        )
                    }
                }
                if (resume.isNotEmpty() && needle.isBlank()) {
                    item(span = { GridItemSpan(maxLineSpan) }) {
                        LibraryResumeRail(resume, onPlayResume, Modifier.padding(bottom = 6.dp))
                    }
                }
                if (collapsed.isNotEmpty()) {
                    item(span = { GridItemSpan(maxLineSpan) }) {
                        Row(
                            Modifier.fillMaxWidth().padding(top = 2.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                if (needle.isBlank() && filter == "all" && !mineOnly) "全部番剧" else "筛选结果",
                                style = MaterialTheme.typography.titleLarge,
                                fontWeight = FontWeight.Bold,
                                modifier = Modifier.weight(1f),
                            )
                            Text(
                                "${collapsed.size} 部",
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier
                                    .clip(RoundedCornerShape(50))
                                    .background(MaterialTheme.colorScheme.surfaceContainerHigh.copy(alpha = 0.72f))
                                    .padding(horizontal = 9.dp, vertical = 3.dp),
                            )
                        }
                    }
                }
                if (collapsed.isEmpty() && !value.refreshing) {
                    item(span = { GridItemSpan(maxLineSpan) }) {
                        EmptyState(
                            if (needle.isBlank()) "没有符合条件的番剧" else "没有找到「" + query.trim() + "」相关的番剧",
                            modifier = Modifier.fillMaxWidth().padding(top = 48.dp),
                            illustrationRes = app.aniplayer.R.drawable.library_empty,
                        )
                    }
                }
                items(collapsed, key = { it.id }) { item ->
                    // 筛选/排序变化时卡片平滑重排。
                    Box(Modifier.animateItem()) {
                        LibraryPosterCard(item, onOpen = onOpen)
                    }
                }
                item(span = { GridItemSpan(maxLineSpan) }) { Spacer(Modifier.navigationBarsPadding().height(4.dp)) }
            }
        }
    }
}

@Composable
internal fun catalogPagePadding() = LocalAdaptiveLayout.current.pageHorizontalPadding

@Composable
internal fun catalogDownloadColor(): Color = if (MaterialTheme.colorScheme.surface.luminance() < 0.3f) Color(0xFF8BDFB7) else Color(0xFF248263)

@Composable
internal fun CatalogFilterButton(
    selected: Boolean,
    onClick: () -> Unit,
    label: String,
    modifier: Modifier = Modifier,
    quiet: Boolean = false,
    leadingIcon: (@Composable () -> Unit)? = null,
) {
    val scheme = MaterialTheme.colorScheme
    val dark = scheme.surface.luminance() < 0.3f
    val interaction = remember { androidx.compose.foundation.interaction.MutableInteractionSource() }
    val chipShape = RoundedCornerShape(14.dp)
    val container = when {
        selected && !quiet -> scheme.primaryContainer
        selected && quiet -> scheme.secondaryContainer
        !quiet -> scheme.surface.copy(alpha = if (dark) 0.72f else 0.88f)
        else -> Color.Transparent
    }
    val content = when {
        selected && !quiet -> scheme.onPrimaryContainer
        selected && quiet -> scheme.secondary
        else -> scheme.onSurfaceVariant
    }
    val border = when {
        selected && !quiet -> BorderStroke(1.dp, scheme.primary.copy(alpha = 0.36f))
        selected && quiet -> BorderStroke(0.75.dp, scheme.secondary.copy(alpha = 0.25f))
        !quiet -> BorderStroke(0.75.dp, scheme.outlineVariant.copy(alpha = if (dark) 0.45f else 0.70f))
        else -> null
    }
    TextButton(
        onClick = onClick,
        interactionSource = interaction,
        modifier = modifier
            .tvFocusHighlight(chipShape, interactionSource = interaction, tvScale = 1.04f, padScale = 1.015f)
            .heightIn(min = if (quiet) 40.dp else 44.dp)
            .semantics { this.selected = selected },
        shape = chipShape,
        border = border,
        contentPadding = PaddingValues(horizontal = if (quiet) 10.dp else 12.dp, vertical = 6.dp),
        colors = ButtonDefaults.textButtonColors(
            containerColor = container,
            contentColor = content,
        ),
    ) {
        leadingIcon?.let { it(); Spacer(Modifier.width(4.dp)) }
        Text(
            label,
            style = if (quiet) MaterialTheme.typography.labelMedium else MaterialTheme.typography.labelLarge,
            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium,
        )
    }
}

@Composable
internal fun ResumeRail(
    entries: List<Pair<WatchProgress, CatalogItem>>,
    onPlayResume: (WatchProgress, CatalogItem) -> Unit,
    modifier: Modifier = Modifier,
) = LibraryResumeRail(entries = entries, onPlayResume = onPlayResume, modifier = modifier)

/** Stable content surface shared by library and discovery; navigation glass stays separate. */
@Composable
internal fun MediaCoverCard(
    title: String,
    coverUrl: String?,
    onClick: () -> Unit,
    fallbackUrl: String? = null,
    coverDecoration: @Composable BoxScope.() -> Unit = {},
    details: @Composable ColumnScope.() -> Unit,
) {
    val interaction = remember { androidx.compose.foundation.interaction.MutableInteractionSource() }
    val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
    val coverShape = RoundedCornerShape(16.dp)
    Column(
        Modifier
            .fillMaxWidth()
            .tvFocusHighlight(RoundedCornerShape(18.dp), interactionSource = interaction)
            .pressScale(interaction)
            .clickable(interactionSource = interaction, onClick = onClick),
    ) {
        Box(
            Modifier
                .fillMaxWidth()
                .shadow(if (dark) 0.dp else 3.dp, coverShape, clip = false)
                .clip(coverShape)
                .border(0.75.dp, MaterialTheme.colorScheme.outlineVariant.copy(alpha = if (dark) 0.45f else 0.55f), coverShape),
        ) {
            AsyncCover(coverUrl, "$title 封面", Modifier.fillMaxWidth().aspectRatio(16 / 10f), fallbackUrl = fallbackUrl)
            Box(Modifier.matchParentSize().coverScrim())
            coverDecoration()
        }
        Text(title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 9.dp, bottom = 4.dp).heightIn(min = 42.dp))
        details()
    }
}

internal fun dayGreeting(): String {
    val hour = java.util.Calendar.getInstance().get(java.util.Calendar.HOUR_OF_DAY)
    return when (hour) {
        in 5..10 -> "早安"
        in 11..12 -> "午安"
        in 13..17 -> "下午好"
        in 18..22 -> "晚上好"
        else -> "夜深了"
    }
}


/** 从 episode_statuses 里找最近一个未播出集的放送日期，格式化为 MM/DD。 */
internal fun nextUnairedDate(item: CatalogItem): String? {
    for (es in item.episodeStatuses) {
        if (es.status !in setOf("upcoming", "not_aired")) continue
        val raw = es.officialAirdate ?: continue
        // 期望 ISO 格式 "2026-09-20" 或类似
        val parts = raw.split("-")
        if (parts.size >= 3) {
            return "${parts[1]}/${parts[2]}"
        }
    }
    return null
}

@Composable
internal fun AsyncCover(url: String?, description: String, modifier: Modifier = Modifier, fallbackUrl: String? = null) {
    // 候选链：主地址失败自动换远程原图，全失败时给出主题自适应占位图，避免出现空白封面。
    val candidates = listOfNotNull(resolveCoverUrl(url), resolveCoverUrl(fallbackUrl)).distinct()
    var index by remember(candidates) { mutableStateOf(0) }
    val scheme = MaterialTheme.colorScheme
    androidx.compose.material3.Surface(color = scheme.surfaceContainerHigh, modifier = modifier) {
        if (index < candidates.size) {
            AsyncImage(
                model = candidates[index],
                contentDescription = description,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
                onError = { result ->
                    // 封面加载失败的唯一观测点（一行一条，带异常类型与原因）。
                    val err = result.result.throwable
                    println("[AsyncCover] fail url=${candidates.getOrNull(index)} err=${err::class.simpleName}: ${err.message}")
                    index = (index + 1).coerceAtMost(candidates.size)
                },
            )
        } else {
            Box(
                Modifier
                    .fillMaxSize()
                    .background(
                        Brush.linearGradient(
                            listOf(
                                scheme.surfaceContainerHigh,
                                scheme.primaryContainer.copy(alpha = 0.65f),
                            ),
                        ),
                    ),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    Icons.Default.VideoLibrary,
                    contentDescription = description,
                    tint = scheme.secondary.copy(alpha = 0.72f),
                    modifier = Modifier.size(30.dp),
                )
            }
        }
    }
}

/** 图片相对路径的解析基准：跟随用户实际配置的服务器地址，而非编译期默认值。 */
internal object ActiveServerBase {
    @Volatile
    var baseUrl: String = app.aniplayer.BuildConfig.API_BASE_URL
}

internal fun resolveCoverUrl(value: String?): String? {
    if (value.isNullOrBlank()) return null
    if (value.startsWith("http://") || value.startsWith("https://")) return value
    return URI(ActiveServerBase.baseUrl).resolve(value).toString()
}

/**
 * 串行低优先级预取选集网格缩略图进 Coil 内存/磁盘缓存（URL 与网格 AsyncImage 完全一致才能命中）。
 * 每张间隔 80ms：同一时间最多一张小图在途，不与视频分段下载抢带宽。
 */
internal suspend fun prefetchEpisodeThumbnails(context: android.content.Context, thumbnails: List<String?>, limit: Int = 24) {
    val loader = coil3.SingletonImageLoader.get(context)
    val urls = thumbnails.asSequence()
        .mapNotNull { app.aniplayer.ui.components.smallThumbnailUrl(it) }
        .mapNotNull { resolveCoverUrl(it) }
        .take(limit)
        .toList()
    for (url in urls) {
        val request = coil3.request.ImageRequest.Builder(context)
            .data(url)
            .memoryCachePolicy(coil3.request.CachePolicy.ENABLED)
            .diskCachePolicy(coil3.request.CachePolicy.ENABLED)
            .build()
        runCatching { loader.execute(request) }
        kotlinx.coroutines.delay(80)
    }
}

internal val Double.compact: String
    get() = if (this % 1.0 == 0.0) toInt().toString() else toString()
