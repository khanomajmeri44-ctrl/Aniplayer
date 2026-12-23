package app.aniplayer.ui.screens

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.SwapVert
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.ui.components.HeaderCircleButton
import app.aniplayer.ui.components.PolishedSearchField
import app.aniplayer.ui.components.tvFocusHighlight
import app.aniplayer.ui.theme.LocalAdaptiveLayout

/** 片库顶栏聚合统计（按折叠后的系列计数，避免多季重复计数）。 */
internal data class LibraryStats(
    val total: Int,
    val ongoing: Int,
    val following: Int,
    val downloading: Int,
)

internal fun computeLibraryStats(items: List<CatalogItem>): LibraryStats {
    val series = collapseSeries(items)
    val ongoing = series.count { !it.officialCompleted }
    val following = series.count { it.followedByUser }
    val downloading = items.count { (it.qb?.activeCount ?: 0) > 0 }
    return LibraryStats(
        total = series.size,
        ongoing = ongoing,
        following = following,
        downloading = downloading,
    )
}

internal val LIBRARY_FILTER_OPTIONS = listOf(
    "all" to "全部",
    "ongoing" to "未完结",
    "completed" to "已完结",
)

internal val LIBRARY_SORT_OPTIONS = listOf(
    LibraryViewPrefs.SORT_LAST_WATCHED to "上次观看",
    LibraryViewPrefs.SORT_UPDATED to "更新时间",
    "rating" to "评分优先",
    "progress" to "进度优先",
)

internal fun librarySortLabel(sort: String): String =
    LIBRARY_SORT_OPTIONS.firstOrNull { it.first == sort }?.second ?: "上次观看"

internal fun libraryHeaderSummary(greeting: String, username: String, stats: LibraryStats?): String {
    val base = "$greeting，$username"
    if (stats == null || stats.total <= 0) return base
    return buildString {
        append(base)
        append(" · ")
        append(stats.total)
        append(" 部")
        if (stats.downloading > 0) {
            append(" · ")
            append(stats.downloading)
            append(" 下载中")
        }
    }
}

/**
 * 三端自适应片库顶栏：
 * - Phone：紧凑单行标题 + 可折叠搜索 + 排序下拉胶囊 + 单行横滑筛选条，大幅释放首屏海报视区
 * - Pad：宽屏双行布局（顶行标题/内联搜索/刷新，次行筛选条 + 排序下拉）
 * - TV：10-foot 遥控器焦点优先（单行大标题 + 内联搜索 + 直接点选的筛选/排序胶囊条，免下拉弹窗）
 */
@Composable
internal fun LibraryHeader(
    username: String,
    uiState: LibraryUiState,
    stats: LibraryStats?,
    onRefresh: () -> Unit,
) {
    val adaptive = LocalAdaptiveLayout.current
    val pagePadding = catalogPagePadding()
    val summary = remember(username, stats) { libraryHeaderSummary(dayGreeting(), username, stats) }

    when {
        adaptive.isPhone -> PhoneLibraryHeader(
            summary = summary,
            uiState = uiState,
            pagePadding = pagePadding,
            onRefresh = onRefresh,
        )
        adaptive.isTv -> TvLibraryHeader(
            summary = summary,
            stats = stats,
            uiState = uiState,
            pagePadding = pagePadding,
            onRefresh = onRefresh,
        )
        else -> PadLibraryHeader(
            summary = summary,
            uiState = uiState,
            pagePadding = pagePadding,
            onRefresh = onRefresh,
        )
    }
}

@Composable
private fun PhoneLibraryHeader(
    summary: String,
    uiState: LibraryUiState,
    pagePadding: androidx.compose.ui.unit.Dp,
    onRefresh: () -> Unit,
) {
    var searchExpanded by remember { mutableStateOf(uiState.query.isNotEmpty()) }
    val showSearch = searchExpanded || uiState.query.isNotEmpty()

    Column(Modifier.fillMaxWidth().statusBarsPadding()) {
        Row(
            Modifier
                .fillMaxWidth()
                .padding(horizontal = pagePadding)
                .padding(top = 8.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Column(Modifier.weight(1f)) {
                Text(
                    "片库",
                    style = MaterialTheme.typography.headlineMedium,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                )
                Text(
                    summary,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(top = 1.dp),
                )
            }
            HeaderCircleButton(
                icon = if (showSearch) Icons.Default.Close else Icons.Default.Search,
                contentDescription = if (showSearch) "收起搜索" else "搜索片库",
                onClick = {
                    if (showSearch) {
                        uiState.query = ""
                        searchExpanded = false
                    } else {
                        searchExpanded = true
                    }
                },
                tint = if (showSearch) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface,
            )
            HeaderCircleButton(
                icon = Icons.Default.Refresh,
                contentDescription = "刷新片库",
                onClick = onRefresh,
                tint = MaterialTheme.colorScheme.secondary,
            )
        }

        AnimatedVisibility(
            visible = showSearch,
            enter = expandVertically() + fadeIn(),
            exit = shrinkVertically() + fadeOut(),
        ) {
            PolishedSearchField(
                value = uiState.query,
                onValueChange = { uiState.query = it },
                placeholder = "搜索番剧名、原名或字幕组",
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = pagePadding)
                    .padding(top = 4.dp, bottom = 6.dp),
            )
        }

        Row(
            Modifier
                .fillMaxWidth()
                .padding(bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            LazyRow(
                modifier = Modifier.weight(1f),
                contentPadding = PaddingValues(start = pagePadding, end = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                items(LIBRARY_FILTER_OPTIONS.size) { index ->
                    val (value, label) = LIBRARY_FILTER_OPTIONS[index]
                    CatalogFilterButton(
                        selected = uiState.filter == value,
                        onClick = { uiState.filter = value },
                        label = label,
                    )
                }
                item {
                    CatalogFilterButton(
                        selected = uiState.mineOnly,
                        onClick = { uiState.mineOnly = !uiState.mineOnly },
                        label = "只看追番",
                        leadingIcon = {
                            Icon(
                                if (uiState.mineOnly) Icons.Default.Favorite else Icons.Default.FavoriteBorder,
                                null,
                                Modifier.size(14.dp),
                            )
                        },
                    )
                }
            }
            LibrarySortMenuButton(
                currentSort = uiState.sort,
                onSelect = { uiState.sort = it },
                modifier = Modifier.padding(end = pagePadding),
            )
        }
    }
}

@Composable
private fun PadLibraryHeader(
    summary: String,
    uiState: LibraryUiState,
    pagePadding: androidx.compose.ui.unit.Dp,
    onRefresh: () -> Unit,
) {
    Column(Modifier.fillMaxWidth().statusBarsPadding()) {
        Row(
            Modifier
                .fillMaxWidth()
                .padding(horizontal = pagePadding)
                .padding(top = 10.dp, bottom = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Column(Modifier.weight(1f)) {
                Text(
                    "片库",
                    style = MaterialTheme.typography.headlineLarge,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                )
                Text(
                    summary,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(top = 2.dp),
                )
            }
            PolishedSearchField(
                value = uiState.query,
                onValueChange = { uiState.query = it },
                placeholder = "搜索片库",
                modifier = Modifier.width(280.dp),
            )
            HeaderCircleButton(
                icon = Icons.Default.Refresh,
                contentDescription = "刷新片库",
                onClick = onRefresh,
                tint = MaterialTheme.colorScheme.secondary,
            )
        }
        Row(
            Modifier
                .fillMaxWidth()
                .padding(horizontal = pagePadding)
                .padding(bottom = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            LazyRow(
                modifier = Modifier.weight(1f),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                items(LIBRARY_FILTER_OPTIONS.size) { index ->
                    val (value, label) = LIBRARY_FILTER_OPTIONS[index]
                    CatalogFilterButton(
                        selected = uiState.filter == value,
                        onClick = { uiState.filter = value },
                        label = label,
                    )
                }
                item {
                    CatalogFilterButton(
                        selected = uiState.mineOnly,
                        onClick = { uiState.mineOnly = !uiState.mineOnly },
                        label = "只看追番",
                        leadingIcon = {
                            Icon(
                                if (uiState.mineOnly) Icons.Default.Favorite else Icons.Default.FavoriteBorder,
                                null,
                                Modifier.size(15.dp),
                            )
                        },
                    )
                }
            }
            LibrarySortMenuButton(
                currentSort = uiState.sort,
                onSelect = { uiState.sort = it },
            )
        }
    }
}

@Composable
private fun TvLibraryHeader(
    summary: String,
    stats: LibraryStats?,
    uiState: LibraryUiState,
    pagePadding: androidx.compose.ui.unit.Dp,
    onRefresh: () -> Unit,
) {
    val scheme = MaterialTheme.colorScheme
    Column(Modifier.fillMaxWidth().statusBarsPadding()) {
        Row(
            Modifier
                .fillMaxWidth()
                .padding(horizontal = pagePadding)
                .padding(top = 12.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Column(Modifier.weight(1f)) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Text(
                        "片库",
                        style = MaterialTheme.typography.headlineLarge,
                        fontWeight = FontWeight.Bold,
                    )
                    if (stats != null && stats.total > 0) {
                        Text(
                            "${stats.total} 部",
                            style = MaterialTheme.typography.labelLarge,
                            color = scheme.primary,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier
                                .clip(RoundedCornerShape(50))
                                .background(scheme.primaryContainer.copy(alpha = 0.72f))
                                .padding(horizontal = 10.dp, vertical = 3.dp),
                        )
                    }
                }
                Text(
                    summary,
                    style = MaterialTheme.typography.bodySmall,
                    color = scheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(top = 2.dp),
                )
            }
            PolishedSearchField(
                value = uiState.query,
                onValueChange = { uiState.query = it },
                placeholder = "搜索片库",
                modifier = Modifier.width(320.dp),
            )
            HeaderCircleButton(
                icon = Icons.Default.Refresh,
                contentDescription = "刷新片库",
                onClick = onRefresh,
                tint = scheme.secondary,
            )
        }
        // TV 遥控器直达胶囊条：单行横滑，方向键左右即可切换筛选与排序，无需弹窗菜单。
        LazyRow(
            modifier = Modifier
                .fillMaxWidth()
                .padding(bottom = 10.dp),
            contentPadding = PaddingValues(horizontal = pagePadding),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            items(LIBRARY_FILTER_OPTIONS.size) { index ->
                val (value, label) = LIBRARY_FILTER_OPTIONS[index]
                CatalogFilterButton(
                    selected = uiState.filter == value,
                    onClick = { uiState.filter = value },
                    label = label,
                )
            }
            item {
                CatalogFilterButton(
                    selected = uiState.mineOnly,
                    onClick = { uiState.mineOnly = !uiState.mineOnly },
                    label = "只看追番",
                    leadingIcon = {
                        Icon(
                            if (uiState.mineOnly) Icons.Default.Favorite else Icons.Default.FavoriteBorder,
                            null,
                            Modifier.size(15.dp),
                        )
                    },
                )
            }
            item {
                Box(
                    Modifier
                        .padding(horizontal = 4.dp)
                        .width(1.dp)
                        .height(22.dp)
                        .background(scheme.outlineVariant.copy(alpha = 0.5f)),
                )
            }
            items(LIBRARY_SORT_OPTIONS.size) { index ->
                val (value, label) = LIBRARY_SORT_OPTIONS[index]
                CatalogFilterButton(
                    selected = uiState.sort == value,
                    onClick = { uiState.sort = value },
                    label = label,
                    quiet = true,
                )
            }
        }
    }
}

@Composable
private fun LibrarySortMenuButton(
    currentSort: String,
    onSelect: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    var expanded by remember { mutableStateOf(false) }
    val scheme = MaterialTheme.colorScheme
    val dark = scheme.surface.luminance() < 0.3f
    val interaction = remember { MutableInteractionSource() }
    val shape = RoundedCornerShape(14.dp)

    Box(modifier = modifier) {
        TextButton(
            onClick = { expanded = true },
            interactionSource = interaction,
            modifier = Modifier
                .tvFocusHighlight(shape, interactionSource = interaction, tvScale = 1.04f, padScale = 1.015f)
                .heightIn(min = 40.dp),
            shape = shape,
            border = BorderStroke(0.75.dp, scheme.outlineVariant.copy(alpha = if (dark) 0.50f else 0.72f)),
            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
            colors = ButtonDefaults.textButtonColors(
                containerColor = scheme.surface.copy(alpha = if (dark) 0.72f else 0.90f),
                contentColor = scheme.secondary,
            ),
        ) {
            Icon(Icons.Default.SwapVert, contentDescription = "排序方式", modifier = Modifier.size(16.dp))
            Spacer(Modifier.width(4.dp))
            Text(
                librarySortLabel(currentSort),
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
            )
        }
        DropdownMenu(
            expanded = expanded,
            onDismissRequest = { expanded = false },
            shape = RoundedCornerShape(16.dp),
        ) {
            LIBRARY_SORT_OPTIONS.forEach { (value, label) ->
                val selected = value == currentSort
                DropdownMenuItem(
                    text = {
                        Text(
                            label,
                            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                            color = if (selected) scheme.primary else scheme.onSurface,
                        )
                    },
                    trailingIcon = if (selected) {
                        { Icon(Icons.Default.Check, null, Modifier.size(16.dp), tint = scheme.primary) }
                    } else {
                        null
                    },
                    onClick = {
                        onSelect(value)
                        expanded = false
                    },
                )
            }
        }
    }
}
