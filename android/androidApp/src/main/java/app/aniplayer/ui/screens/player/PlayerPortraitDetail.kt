package app.aniplayer.ui.screens.player

import app.aniplayer.ui.screens.matches
import app.aniplayer.ui.screens.progressKey
import app.aniplayer.ui.screens.playbackLabel
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.filled.Groups
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.StarBorder
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.ProductionStaff
import app.aniplayer.shared.model.VoiceActor
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.ui.components.CenteredProgress
import app.aniplayer.ui.components.StatusChip
import app.aniplayer.ui.components.smallThumbnailUrl
import app.aniplayer.ui.screens.PortraitComments
import app.aniplayer.ui.screens.currentBangumiOwner
import app.aniplayer.ui.screens.compact
import app.aniplayer.ui.screens.prefetchEpisodeThumbnails
import app.aniplayer.ui.screens.resolveCoverUrl
import app.aniplayer.ui.theme.GlassFilterChip
import app.aniplayer.ui.theme.LightBlue
import app.aniplayer.ui.theme.LightBlueSoft
import app.aniplayer.ui.theme.ScoreOrange
import coil3.compose.AsyncImage
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlin.math.abs

private enum class PortraitTab(val label: String) {
    INTRO("简介"),
    EPISODES("选集"),
    COMMENT("评论"),
}

/**
 * Bilibili 风格竖屏下方番剧详情页：
 * - 顶部页签栏：简介 | 选集 | 评论 · N（滑动连续指示条）
 * - 简介页：番剧标题卡（可展开简介）+ B 站四连式快捷操作栏 + 内嵌横向选集条 + 声优列表
 */
@Composable
internal fun BiliPortraitDetailSection(
    client: AniPlayerClient,
    state: PlaybackViewState.Ready,
    catalog: EpisodeCatalog?,
    progressMap: Map<String, WatchProgress>,
    catalogItem: CatalogItem?,
    followed: Boolean,
    followBusy: Boolean,
    voiceCast: List<VoiceActor>,
    castLoaded: Boolean,
    guestLocked: Boolean,
    onToggleFollow: () -> Unit,
    onOpenSheet: (SheetPanel) -> Unit,
    onSelectEpisode: (Pair<Int, EpisodeMedia>) -> Unit,
    productionStaff: List<ProductionStaff> = emptyList(),
    staffLoaded: Boolean = false,
    onPersonClick: (Int) -> Unit = {},
) {
    val prefetchContext = LocalContext.current
    var tab by rememberSaveable { mutableIntStateOf(PortraitTab.INTRO.ordinal) }
    LaunchedEffect(catalog, tab) {
        if (tab != PortraitTab.EPISODES.ordinal || catalog == null) return@LaunchedEffect
        delay(3000)
        prefetchEpisodeThumbnails(prefetchContext, catalog.items.map { it.thumbnail })
    }
    var commentCount by remember(state.request.mediaKey) { mutableStateOf<Int?>(null) }
    val item = catalogItem
    val scope = rememberCoroutineScope()
    val pagerState = rememberPagerState(initialPage = tab) { PortraitTab.entries.size }
    LaunchedEffect(pagerState) {
        snapshotFlow { pagerState.currentPage }.collect { page -> if (tab != page) tab = page }
    }

    Column(
        Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background),
    ) {
        val pageFloat = remember(pagerState) {
            derivedStateOf { pagerState.currentPage + pagerState.currentPageOffsetFraction }
        }
        Row(
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            PortraitTab.entries.forEach { entry ->
                val selectedTab = tab == entry.ordinal
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .clip(RoundedCornerShape(topStart = 12.dp, topEnd = 12.dp))
                        .background(if (selectedTab) MaterialTheme.colorScheme.surface else Color.Transparent)
                        .selectable(selected = selectedTab, role = Role.Tab) {
                            tab = entry.ordinal
                            scope.launch { pagerState.animateScrollToPage(entry.ordinal) }
                        }
                        .heightIn(min = 46.dp)
                        .padding(horizontal = 6.dp, vertical = 8.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text(
                            if (entry == PortraitTab.COMMENT && commentCount != null) "评论 · $commentCount" else entry.label,
                            color = if (selectedTab) MaterialTheme.colorScheme.secondary else MaterialTheme.colorScheme.onSurfaceVariant,
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = if (selectedTab) FontWeight.SemiBold else FontWeight.Normal,
                        )
                        Box(
                            Modifier
                                .padding(top = 3.dp)
                                .fillMaxWidth()
                                .height(3.dp)
                                .drawBehind {
                                    val distance = abs(pageFloat.value - entry.ordinal).coerceIn(0f, 1f)
                                    val indicatorWidth = 22.dp.toPx() * (1f - distance)
                                    if (indicatorWidth > 0f) {
                                        drawRoundRect(
                                            color = LightBlue,
                                            topLeft = Offset((size.width - indicatorWidth) / 2f, 0f),
                                            size = Size(indicatorWidth, size.height),
                                            cornerRadius = CornerRadius(2.dp.toPx()),
                                        )
                                    }
                                },
                        )
                    }
                }
            }
        }

        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant, thickness = 0.7.dp)

        HorizontalPager(
            state = pagerState,
            modifier = Modifier.fillMaxSize(),
            beyondViewportPageCount = PortraitTab.entries.size - 1,
            verticalAlignment = Alignment.Top,
        ) { page ->
            when (page) {
                PortraitTab.INTRO.ordinal -> BiliPortraitIntroTab(
                    client = client,
                    state = state,
                    item = item,
                    catalog = catalog,
                    progressMap = progressMap,
                    followed = followed,
                    followBusy = followBusy,
                    voiceCast = voiceCast,
                    castLoaded = castLoaded,
                    productionStaff = productionStaff,
                    staffLoaded = staffLoaded,
                    guestLocked = guestLocked,
                    onToggleFollow = onToggleFollow,
                    onOpenSheet = onOpenSheet,
                    onJumpToEpisodesTab = {
                        tab = PortraitTab.EPISODES.ordinal
                        scope.launch { pagerState.animateScrollToPage(PortraitTab.EPISODES.ordinal) }
                    },
                    onSelectEpisode = onSelectEpisode,
                    onPersonClick = onPersonClick,
                )

                PortraitTab.EPISODES.ordinal -> PortraitEpisodeGrid(
                    client = client,
                    catalog = catalog,
                    progressMap = progressMap,
                    current = state.request,
                    guestLocked = guestLocked,
                    onSelect = onSelectEpisode,
                )

                PortraitTab.COMMENT.ordinal -> {
                    val currentEpisode = catalog?.items?.firstOrNull {
                        it.matches(state.request)
                    }
                    PortraitComments(
                        client = client,
                        bangumiId = state.request.bangumiId,
                        episode = currentEpisode?.officialEpisode ?: state.request.episode,
                        catalogItem = item,
                        episodeOriginalName = currentEpisode?.originalName,
                        episodeName = currentEpisode?.name,
                        displayEpisode = currentEpisode?.displayNumber ?: state.request.episode,
                        episodeKind = state.request.episodeKind,
                        onCommentCount = { commentCount = it },
                        active = tab == PortraitTab.COMMENT.ordinal,
                    )
                }
            }
        }
    }
}

@Composable
private fun BiliPortraitIntroTab(
    client: AniPlayerClient,
    state: PlaybackViewState.Ready,
    item: CatalogItem?,
    catalog: EpisodeCatalog?,
    progressMap: Map<String, WatchProgress>,
    followed: Boolean,
    followBusy: Boolean,
    voiceCast: List<VoiceActor>,
    castLoaded: Boolean,
    productionStaff: List<ProductionStaff>,
    staffLoaded: Boolean,
    guestLocked: Boolean,
    onToggleFollow: () -> Unit,
    onOpenSheet: (SheetPanel) -> Unit,
    onJumpToEpisodesTab: () -> Unit,
    onSelectEpisode: (Pair<Int, EpisodeMedia>) -> Unit,
    onPersonClick: (Int) -> Unit,
) {
    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState()),
    ) {
        if (item == null) {
            Spacer(Modifier.height(28.dp))
            CenteredProgress("正在载入番剧资料…", Modifier.fillMaxWidth())
            return@Column
        }

        var summaryExpanded by rememberSaveable(item.id) { mutableStateOf(false) }
        val bgmSubject = item.bangumiTv?.subject
        val bgmSubjectId = bgmSubject?.id ?: 0
        val owner = currentBangumiOwner(client)
        val canRate = owner != null && bgmSubjectId > 0
        var showBgmRateDialog by remember(client, owner, bgmSubjectId) { mutableStateOf(false) }
        val summary = bgmSubject?.summary

        Column(Modifier.padding(horizontal = 16.dp)) {
            Spacer(Modifier.height(14.dp))
            // 标题行 + 展开箭头（B 站经典可展开标题区）
            Row(
                verticalAlignment = Alignment.Top,
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .clickable(enabled = !summary.isNullOrBlank()) { summaryExpanded = !summaryExpanded },
            ) {
                Surface(
                    shape = RoundedCornerShape(6.dp),
                    color = LightBlueSoft,
                    modifier = Modifier.padding(top = 3.dp),
                ) {
                    Text(
                        "番剧",
                        color = MaterialTheme.colorScheme.secondary,
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp),
                    )
                }
                Spacer(Modifier.width(8.dp))
                Text(
                    item.displayTitle,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    maxLines = if (summaryExpanded) 4 else 2,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                if (!summary.isNullOrBlank()) {
                    Icon(
                        if (summaryExpanded) Icons.Default.KeyboardArrowUp else Icons.Default.KeyboardArrowDown,
                        contentDescription = if (summaryExpanded) "收起简介" else "展开简介",
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier
                            .padding(start = 6.dp, top = 2.dp)
                            .size(20.dp),
                    )
                }
            }

            Spacer(Modifier.height(8.dp))

            // 评分 · 状态 · 字幕组信息行
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                val rating = bgmSubject?.rating
                if (rating?.score != null) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = if (canRate) Modifier.clickable { showBgmRateDialog = true } else Modifier,
                    ) {
                        Text(
                            "${rating.score}",
                            color = ScoreOrange,
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            "分",
                            color = ScoreOrange,
                            style = MaterialTheme.typography.labelSmall,
                            modifier = Modifier.padding(start = 1.dp),
                        )
                        if (bgmSubjectId > 0) {
                            Icon(
                                Icons.Default.Edit,
                                contentDescription = "去评分",
                                tint = ScoreOrange.copy(alpha = 0.85f),
                                modifier = Modifier
                                    .padding(start = 4.dp)
                                    .size(12.dp),
                            )
                        }
                    }
                }
                StatusChip(item.status)
                item.groupName?.let {
                    Text(
                        it,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }

            // 可折叠简介正文
            if (summaryExpanded && !summary.isNullOrBlank()) {
                Spacer(Modifier.height(10.dp))
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        summary,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        lineHeight = 19.sp,
                        modifier = Modifier.padding(12.dp),
                    )
                }
            }

            if (showBgmRateDialog && bgmSubjectId > 0 && owner != null) {
                BgmRateDialog(
                    owner = owner,
                    subjectId = bgmSubjectId,
                    title = item.displayTitle,
                    client = client,
                    onDismiss = { showBgmRateDialog = false },
                )
            }

            Spacer(Modifier.height(14.dp))

            // B 站四连式快捷操作栏（追番 / 评分 / 一起看 / 播放设置）
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceEvenly,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                BiliActionItem(
                    icon = if (followed) Icons.Default.Favorite else Icons.Default.FavoriteBorder,
                    label = if (followed) "已追番" else "追番",
                    active = followed,
                    enabled = !followBusy,
                    onClick = onToggleFollow,
                    modifier = Modifier.weight(1f),
                )
                BiliActionItem(
                    icon = if (bgmSubjectId > 0) Icons.Default.Star else Icons.Default.StarBorder,
                    label = bgmSubject?.rating?.score?.let { "${it}分评价" } ?: "评分",
                    active = false,
                    enabled = canRate,
                    onClick = { if (canRate) showBgmRateDialog = true },
                    modifier = Modifier.weight(1f),
                )
                BiliActionItem(
                    icon = Icons.Default.Groups,
                    label = "一起看",
                    active = false,
                    enabled = true,
                    onClick = { onOpenSheet(SheetPanel.WATCH_PARTY) },
                    modifier = Modifier.weight(1f),
                )
                BiliActionItem(
                    icon = Icons.Default.Tune,
                    label = "播放设置",
                    active = false,
                    enabled = true,
                    onClick = { onOpenSheet(SheetPanel.QUICK_SETTINGS) },
                    modifier = Modifier.weight(1f),
                )
            }
        }

        // B 站标志性：简介页内嵌横向选集条
        if (catalog != null && catalog.items.isNotEmpty()) {
            Spacer(Modifier.height(12.dp))
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.6f), thickness = 0.6.dp)
            InlineEpisodeStrip(
                catalog = catalog,
                progressMap = progressMap,
                current = state.request,
                guestLocked = guestLocked,
                onViewAll = onJumpToEpisodesTab,
                onSelectEpisode = onSelectEpisode,
            )
        }

        // 默认简短简介预览（未展开时显示 2 行，点击可展开）
        if (!summaryExpanded && !summary.isNullOrBlank()) {
            Column(Modifier.padding(horizontal = 16.dp)) {
                Spacer(Modifier.height(10.dp))
                Text("简介", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                Spacer(Modifier.height(4.dp))
                Text(
                    summary,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis,
                    lineHeight = 19.sp,
                    modifier = Modifier.clickable { summaryExpanded = true },
                )
            }
        }

        // 主创 / 制作列表（位于声优列表上方，点击可查看关联作品）
        if (staffLoaded && productionStaff.isNotEmpty()) {
            Column(Modifier.padding(horizontal = 16.dp)) {
                Spacer(Modifier.height(12.dp))
                StaffSection(productionStaff, onPersonClick = onPersonClick)
            }
        }

        // 声优列表
        if (castLoaded && voiceCast.isNotEmpty()) {
            Column(Modifier.padding(horizontal = 16.dp)) {
                Spacer(Modifier.height(12.dp))
                CastSection(voiceCast, onPersonClick = onPersonClick)
            }
        }

        Spacer(Modifier.height(24.dp))
    }
}

@Composable
private fun BiliActionItem(
    icon: ImageVector,
    label: String,
    active: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val tint = when {
        !enabled -> MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.4f)
        active -> LightBlue
        else -> MaterialTheme.colorScheme.onSurface
    }
    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .clickable(enabled = enabled, onClick = onClick)
            .padding(vertical = 8.dp),
    ) {
        Icon(icon, contentDescription = label, tint = tint, modifier = Modifier.size(22.dp))
        Spacer(Modifier.height(4.dp))
        Text(
            label,
            color = if (active) LightBlue else MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.labelSmall,
            fontWeight = if (active) FontWeight.Bold else FontWeight.Medium,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/** Bilibili 风格横向选集快捷条：支持直接点选集数 + 一键跳转完整选集页。 */
@Composable
private fun InlineEpisodeStrip(
    catalog: EpisodeCatalog,
    progressMap: Map<String, WatchProgress>,
    current: PlaybackRequest,
    guestLocked: Boolean,
    onViewAll: () -> Unit,
    onSelectEpisode: (Pair<Int, EpisodeMedia>) -> Unit,
) {
    val episodes = catalog.items
    val currentIndex = episodes.indexOfFirst { it.matches(current) }.coerceAtLeast(0)
    val listState = rememberLazyListState(initialFirstVisibleItemIndex = currentIndex)

    LaunchedEffect(currentIndex) {
        if (currentIndex in episodes.indices) {
            listState.animateScrollToItem((currentIndex - 1).coerceAtLeast(0))
        }
    }

    Column(Modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clickable(onClick = onViewAll)
                .padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text("选集", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    "全 ${episodes.size} 集",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Icon(
                    Icons.AutoMirrored.Filled.KeyboardArrowRight,
                    contentDescription = "查看全部选集",
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(16.dp),
                )
            }
        }

        LazyRow(
            state = listState,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 2.dp),
        ) {
            items(episodes, key = { "${it.kind}:${it.episode}:${it.file}" }) { ep ->
                val owner = current.bangumiId
                val progress = progressMap[ep.progressKey(owner)]
                val ratio = if ((progress?.duration ?: 0.0) > 0) progress!!.position / progress.duration else 0.0
                val isSelected = ep.matches(current)

                Surface(
                    onClick = { if (ep.playable && !guestLocked) onSelectEpisode(owner to ep) },
                    shape = RoundedCornerShape(12.dp),
                    color = if (isSelected) LightBlueSoft else MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f),
                    border = BorderStroke(
                        1.dp,
                        if (isSelected) LightBlue else MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.6f),
                    ),
                    modifier = Modifier.width(118.dp),
                ) {
                    Column {
                        Column(Modifier.padding(horizontal = 10.dp, vertical = 9.dp)) {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Text(
                                    ep.playbackLabel,
                                    style = MaterialTheme.typography.labelMedium,
                                    fontWeight = if (isSelected) FontWeight.Bold else FontWeight.SemiBold,
                                    color = when {
                                        isSelected -> LightBlue
                                        ep.playable -> MaterialTheme.colorScheme.onSurface
                                        else -> MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.5f)
                                    },
                                    maxLines = 1,
                                )
                                if (isSelected) {
                                    Box(
                                        Modifier
                                            .size(6.dp)
                                            .clip(CircleShape)
                                            .background(LightBlue),
                                    )
                                }
                            }
                            val sub = ep.name.takeIf { it.isNotBlank() && it != ep.playbackLabel }
                                ?: if (!ep.playable) "未播出" else "点击播放"
                            Text(
                                sub,
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.padding(top = 2.dp),
                            )
                        }
                        if (ratio > 0.0) {
                            Box(
                                Modifier
                                    .fillMaxWidth()
                                    .height(2.5.dp)
                                    .background(MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.35f)),
                            ) {
                                Box(
                                    Modifier
                                        .fillMaxWidth(ratio.coerceIn(0.0, 1.0).toFloat())
                                        .fillMaxHeight()
                                        .background(LightBlue),
                                )
                            }
                        } else {
                            Spacer(Modifier.height(2.5.dp))
                        }
                    }
                }
            }
        }
        Spacer(Modifier.height(10.dp))
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.6f), thickness = 0.6.dp)
    }
}

/** 竖屏选集网格：分季 Tab + 剧集卡片（含观看进度细线）。 */
@Composable
internal fun PortraitEpisodeGrid(
    client: AniPlayerClient,
    catalog: EpisodeCatalog?,
    progressMap: Map<String, WatchProgress>,
    current: PlaybackRequest?,
    guestLocked: Boolean,
    onSelect: (Pair<Int, EpisodeMedia>) -> Unit,
) {
    var installment by rememberSaveable(catalog?.seriesKey) { mutableIntStateOf(0) }
    var extraEpisodes by remember { mutableStateOf<Map<Int, List<EpisodeMedia>>>(emptyMap()) }

    Column(Modifier.fillMaxSize()) {
        if (catalog == null) {
            CenteredProgress("正在读取选集…", Modifier.fillMaxSize())
            return@Column
        }

        if (catalog.seriesEntries.size > 1) {
            LazyRow(
                horizontalArrangement = Arrangement.spacedBy(14.dp),
                contentPadding = PaddingValues(horizontal = 16.dp),
                modifier = Modifier.padding(vertical = 10.dp),
            ) {
                items(catalog.seriesEntries.indices.toList()) { index ->
                    val entry = catalog.seriesEntries[index]
                    val isSelected = installment == index
                    Column(
                        horizontalAlignment = Alignment.CenterHorizontally,
                        modifier = Modifier
                            .clip(RoundedCornerShape(8.dp))
                            .clickable { installment = index }
                            .padding(vertical = 2.dp),
                    ) {
                        Text(
                            entry.label,
                            color = if (isSelected) MaterialTheme.colorScheme.secondary else MaterialTheme.colorScheme.onSurface,
                            style = MaterialTheme.typography.bodyMedium,
                            fontWeight = if (isSelected) FontWeight.Bold else FontWeight.Normal,
                        )
                        Box(
                            Modifier
                                .padding(top = 4.dp)
                                .width(if (isSelected) 26.dp else 0.dp)
                                .height(3.dp)
                                .clip(RoundedCornerShape(2.dp))
                                .background(LightBlue),
                        )
                    }
                }
            }
        }

        val targetEntry = catalog.seriesEntries.getOrNull(installment)
        if (targetEntry != null && targetEntry.id != current?.bangumiId) {
            LaunchedEffect(targetEntry.id) {
                if (extraEpisodes[targetEntry.id] == null) {
                    runCatching { client.services.episodes(targetEntry.id) }
                        .onSuccess { payload -> extraEpisodes = extraEpisodes + (targetEntry.id to payload.items) }
                }
            }
        }

        val episodes = if (targetEntry != null && targetEntry.id != current?.bangumiId) {
            extraEpisodes[targetEntry.id].orEmpty()
        } else {
            catalog.items
        }

        if (episodes.isEmpty()) {
            CenteredProgress("正在解析剧集…", Modifier.fillMaxSize())
            return@Column
        }

        LazyVerticalGrid(
            columns = GridCells.Fixed(2),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 24.dp),
            modifier = Modifier.fillMaxSize(),
        ) {
            items(episodes, key = { "${it.kind}:${it.episode}:${it.file}" }) { ep ->
                val owner = targetEntry?.id ?: current?.bangumiId ?: 0
                val progress = progressMap[ep.progressKey(owner)]
                val ratio = if ((progress?.duration ?: 0.0) > 0) progress!!.position / progress.duration else 0.0
                val isSelected = current?.bangumiId == owner && ep.matches(current)

                Surface(
                    onClick = { if (ep.playable && !guestLocked) onSelect(owner to ep) },
                    shape = RoundedCornerShape(14.dp),
                    color = MaterialTheme.colorScheme.surface,
                    border = BorderStroke(
                        1.dp,
                        if (isSelected) LightBlue else MaterialTheme.colorScheme.outlineVariant,
                    ),
                ) {
                    Column {
                        Box(
                            Modifier
                                .fillMaxWidth()
                                .aspectRatio(16 / 9f),
                        ) {
                            if (ep.thumbnail != null) {
                                AsyncImage(
                                    model = resolveCoverUrl(smallThumbnailUrl(ep.thumbnail)),
                                    contentDescription = ep.name,
                                    contentScale = ContentScale.Crop,
                                    modifier = Modifier.fillMaxSize(),
                                )
                            } else {
                                Box(
                                    Modifier
                                        .fillMaxSize()
                                        .background(
                                            Brush.verticalGradient(
                                                listOf(LightBlue.copy(alpha = 0.18f), LightBlue.copy(alpha = 0.05f)),
                                            ),
                                        ),
                                    contentAlignment = Alignment.Center,
                                ) {
                                    Text(
                                        ep.playbackLabel,
                                        color = MaterialTheme.colorScheme.secondary,
                                        style = MaterialTheme.typography.titleMedium,
                                        fontWeight = FontWeight.Bold,
                                    )
                                }
                            }
                            if (isSelected) {
                                Surface(
                                    color = LightBlue,
                                    shape = RoundedCornerShape(bottomEnd = 10.dp),
                                    modifier = Modifier.align(Alignment.TopStart),
                                ) {
                                    Text(
                                        "正在播放",
                                        color = MaterialTheme.colorScheme.onPrimary,
                                        style = MaterialTheme.typography.labelSmall,
                                        fontWeight = FontWeight.Bold,
                                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                                    )
                                }
                            }
                            if (!ep.playable) {
                                Box(
                                    Modifier
                                        .fillMaxSize()
                                        .background(Color.Black.copy(alpha = 0.45f)),
                                    contentAlignment = Alignment.Center,
                                ) {
                                    Text("未播出", color = Color.White, style = MaterialTheme.typography.labelMedium)
                                }
                            }
                            if (ratio > 0.0) {
                                Box(
                                    Modifier
                                        .fillMaxWidth()
                                        .height(3.dp)
                                        .align(Alignment.BottomStart)
                                        .background(Color.Black.copy(alpha = 0.35f)),
                                ) {
                                    Box(
                                        Modifier
                                            .fillMaxWidth(ratio.coerceIn(0.0, 1.0).toFloat())
                                            .fillMaxHeight()
                                            .background(LightBlue),
                                    )
                                }
                            }
                        }
                        Column(Modifier.padding(horizontal = 10.dp, vertical = 8.dp)) {
                            Text(
                                ep.playbackLabel,
                                style = MaterialTheme.typography.labelMedium,
                                fontWeight = if (isSelected) FontWeight.Bold else FontWeight.SemiBold,
                                color = if (isSelected) MaterialTheme.colorScheme.secondary else MaterialTheme.colorScheme.onSurface,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            if (ep.name.isNotBlank() && ep.name != ep.playbackLabel) {
                                Text(
                                    ep.name,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.padding(top = 2.dp),
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun CastSection(
    voiceCast: List<VoiceActor>,
    onPersonClick: (Int) -> Unit = {},
) {
    var expanded by remember { mutableStateOf(false) }
    val displayCount = if (expanded) voiceCast.size else minOf(2, voiceCast.size)
    val visibleCast = voiceCast.take(displayCount)

    Column {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("声优", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            TextButton(
                onClick = { expanded = !expanded },
                colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
            ) {
                Text(
                    if (expanded) "收起" else "展开",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.secondary,
                )
                Icon(
                    if (expanded) Icons.Default.KeyboardArrowUp else Icons.Default.KeyboardArrowDown,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.secondary,
                    modifier = Modifier.size(16.dp),
                )
            }
        }
        visibleCast.forEach { actor ->
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .clickable(enabled = actor.id > 0) { onPersonClick(actor.id) }
                    .padding(vertical = 6.dp, horizontal = 2.dp),
            ) {
                Surface(
                    shape = CircleShape,
                    color = LightBlueSoft,
                    modifier = Modifier.size(38.dp),
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        if (actor.avatar != null) {
                            AsyncImage(
                                model = resolveCoverUrl(actor.avatar),
                                contentDescription = actor.name,
                                contentScale = ContentScale.Crop,
                                modifier = Modifier.fillMaxSize(),
                            )
                        } else {
                            Text(actor.name.take(1), color = MaterialTheme.colorScheme.secondary, fontWeight = FontWeight.Bold)
                        }
                    }
                }
                Spacer(Modifier.width(12.dp))
                Column {
                    Text(actor.name, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
                    actor.roles.firstOrNull()?.let {
                        Text(it.name, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }
        if (!expanded && voiceCast.size > displayCount) {
            Text(
                "展开全部 ${voiceCast.size} 位声优",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.secondary,
                modifier = Modifier
                    .padding(top = 4.dp)
                    .clickable { expanded = true },
            )
        }
    }
}

@Composable
private fun BgmRateDialog(
    owner: String,
    subjectId: Int,
    title: String,
    client: AniPlayerClient,
    onDismiss: () -> Unit,
) {
    var rating by remember { mutableIntStateOf(0) }
    var interest by remember { mutableStateOf("collect") }
    var comment by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text("为番剧评分", fontWeight = FontWeight.Bold) },
        text = {
            Column {
                Text(
                    "将以你的 Bangumi 账号发表到「${title.take(12)}${if (title.length > 12) "…" else ""}」",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(12.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    (1..10).forEach { index ->
                        Icon(
                            if (index <= rating) Icons.Filled.Star else Icons.Filled.StarBorder,
                            contentDescription = "$index 分",
                            tint = if (index <= rating) {
                                Color(0xFFF5A623)
                            } else {
                                MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.35f)
                            },
                            modifier = Modifier
                                .clip(CircleShape)
                                .clickable(enabled = !busy) { rating = index }
                                .padding(1.dp)
                                .size(24.dp),
                        )
                    }
                }
                Spacer(Modifier.height(4.dp))
                Text(
                    if (rating > 0) "你的评分：${rating} 分（发表后可在 bangumi 修改）" else "点星评分（1-10 分）",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(12.dp))
                Text("收藏状态", style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold)
                Spacer(Modifier.height(4.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf("wish" to "想看", "do" to "在看", "collect" to "看过").forEach { (value, label) ->
                        GlassFilterChip(
                            selected = interest == value,
                            onClick = { interest = value },
                            label = { Text(label, style = MaterialTheme.typography.labelSmall) },
                        )
                    }
                }
                Spacer(Modifier.height(10.dp))
                OutlinedTextField(
                    value = comment,
                    onValueChange = { if (it.length <= 500) comment = it },
                    placeholder = { Text("写下短评（可选）") },
                    enabled = !busy,
                    minLines = 2,
                    maxLines = 3,
                    modifier = Modifier.fillMaxWidth(),
                )
                message?.let {
                    Spacer(Modifier.height(6.dp))
                    Text(
                        it,
                        style = MaterialTheme.typography.labelMedium,
                        color = if (it.startsWith("已")) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error,
                    )
                }
            }
        },
        confirmButton = {
            Button(
                enabled = !busy && rating > 0,
                onClick = {
                    busy = true
                    message = null
                    scope.launch {
                        runCatching { client.services.bgmRateSubject(subjectId, rating, comment.trim(), interest, owner) }
                            .onSuccess {
                                message = "已发表 ✓"
                                delay(700)
                                onDismiss()
                            }
                            .onFailure {
                                if (it is kotlinx.coroutines.CancellationException) throw it
                                message = it.message?.ifBlank { "发表失败" } ?: "发表失败"
                            }
                        busy = false
                    }
                },
            ) {
                if (busy) {
                    CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
                } else {
                    Text("发表评分")
                }
            }
        },
        dismissButton = {
            TextButton(
                enabled = !busy,
                onClick = onDismiss,
                colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
            ) { Text("取消") }
        },
    )
}
