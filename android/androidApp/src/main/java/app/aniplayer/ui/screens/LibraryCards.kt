package app.aniplayer.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ChevronLeft
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.progressBarRangeInfo
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.ui.components.ThinProgress
import app.aniplayer.ui.components.coverScrim
import app.aniplayer.ui.components.formatTime
import app.aniplayer.ui.components.pressScale
import app.aniplayer.ui.components.tvFocusHighlight
import app.aniplayer.ui.theme.LightBlue
import app.aniplayer.ui.theme.LocalAdaptiveLayout
import app.aniplayer.ui.theme.ScoreOrange
import app.aniplayer.ui.theme.StatusDownloading
import app.aniplayer.ui.theme.ThemeState
import kotlinx.coroutines.launch

/** Pad / TV 顶部焦点横幅的数据模型：优先取最新在看条目，无在看记录时取当前列表首部番剧。 */
internal data class LibrarySpotlight(
    val item: CatalogItem,
    val progress: WatchProgress?,
)

internal fun resolveFeaturedSpotlight(
    resume: List<Pair<WatchProgress, CatalogItem>>,
    items: List<CatalogItem>,
): LibrarySpotlight? {
    val topResume = resume.firstOrNull()
    if (topResume != null) return LibrarySpotlight(item = topResume.second, progress = topResume.first)
    val first = items.firstOrNull() ?: return null
    return LibrarySpotlight(item = first, progress = null)
}

/** 根据当前屏宽可见卡数准确计算继续观看范围文案（修复旧版在 Pad/TV 硬编码 +1 的显示偏差）。 */
internal fun resumeRangeLabel(firstVisibleIndex: Int, visibleCount: Int, totalCount: Int): String {
    if (totalCount <= 0) return "0 / 0"
    val start = (firstVisibleIndex + 1).coerceIn(1, totalCount)
    val end = (start + visibleCount.coerceAtLeast(1) - 1).coerceAtMost(totalCount)
    return if (start == end) "$start / $totalCount" else "$start–$end / $totalCount"
}

/** 竖版海报卡底部精简集数文案：避免在 0 落盘时宣称「已落盘」。 */
internal fun libraryCardEpisodeSummary(landed: Int, expected: Int): String =
    if (expected > 0) "$landed / $expected 集" else "$landed 集"

internal fun formatCompactScore(score: Double?): String? {
    if (score == null || !score.isFinite() || score <= 0.0) return null
    return if (score % 1.0 == 0.0) "${score.toInt()}.0" else String.format(java.util.Locale.US, "%.1f", score)
}

/**
 * Pad / TV 影院级顶部焦点横幅：
 * 展示最新在看或精选番剧，带沉浸式背景渐暗、右侧竖版海报缩略图、播放进度与直达按钮。
 */
@Composable
internal fun LibraryHeroSpotlight(
    spotlight: LibrarySpotlight,
    onPlayResume: (WatchProgress, CatalogItem) -> Unit,
    onOpen: (Int) -> Unit,
    modifier: Modifier = Modifier,
) {
    val adaptive = LocalAdaptiveLayout.current
    val palette = ThemeState.palette
    val item = spotlight.item
    val progress = spotlight.progress
    val heroHeight = if (adaptive.isTv) 244.dp else 196.dp
    val shape = RoundedCornerShape(ThemeState.cardRadius(24f))
    val scrimBase = palette.tvHeroScrim ?: Color(0xFF0E1C2A)
    val heroBorderWidth = ThemeState.borderWidth(1f)
    val primaryInteraction = remember { MutableInteractionSource() }
    val detailInteraction = remember { MutableInteractionSource() }
    val scoreText = remember(item.bangumiTv?.subject?.rating?.score) {
        formatCompactScore(item.bangumiTv?.subject?.rating?.score)
    }

    Box(
        modifier = modifier
            .fillMaxWidth()
            .height(heroHeight)
            .shadow(
                elevation = ((if (adaptive.isTv) 10f else 6f) * ThemeState.shadowScale()).dp,
                shape = shape,
                clip = false,
            )
            .clip(shape)
            .then(
                if (heroBorderWidth.value > 0f) {
                    Modifier.border(heroBorderWidth, palette.border ?: Color.White.copy(alpha = 0.22f), shape)
                } else Modifier,
            ),
    ) {
        AsyncCover(
            url = item.coverUrl,
            description = "${item.displayTitle} 精选背景",
            modifier = Modifier.fillMaxSize(),
            fallbackUrl = item.coverFallbackUrl,
        )
        // 左侧深色渐变遮罩：保障 10-foot TV 与 Pad 明暗主题下的高对比可读性，支持 tvHeroScrim 定制色调。
        Box(
            Modifier
                .fillMaxSize()
                .background(
                    Brush.horizontalGradient(
                        0.0f to scrimBase.copy(alpha = 0.92f),
                        0.55f to scrimBase.copy(alpha = 0.80f),
                        1.0f to scrimBase.copy(alpha = 0.34f),
                    ),
                ),
        )
        Box(
            Modifier
                .fillMaxSize()
                .background(
                    Brush.verticalGradient(
                        0.0f to Color.Transparent,
                        0.68f to Color(0x33000000),
                        1.0f to Color(0x8808111A),
                    ),
                ),
        )
        Row(
            modifier = Modifier
                .fillMaxSize()
                .padding(horizontal = if (adaptive.isTv) 28.dp else 22.dp, vertical = if (adaptive.isTv) 22.dp else 18.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(20.dp),
        ) {
            Column(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.Center,
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Row(
                        modifier = Modifier
                            .clip(RoundedCornerShape(50))
                            .background(Color.White.copy(alpha = 0.16f))
                            .border(0.5.dp, Color.White.copy(alpha = 0.28f), RoundedCornerShape(50))
                            .padding(horizontal = 10.dp, vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Box(
                            Modifier
                                .size(6.dp)
                                .clip(CircleShape)
                                .background(if (progress != null) LightBlue else if (item.officialCompleted) StatusDownloading else LightBlue),
                        )
                        Text(
                            if (progress != null) "继续观看" else if (item.officialCompleted) "已完结精选" else "正在连载",
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = Color.White,
                        )
                    }
                    if (scoreText != null) {
                        Text(
                            "★ $scoreText",
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.Bold,
                            color = ScoreOrange,
                            modifier = Modifier
                                .clip(RoundedCornerShape(50))
                                .background(Color(0x99101C28))
                                .padding(horizontal = 8.dp, vertical = 4.dp),
                        )
                    }
                    if (!item.groupName.isNullOrBlank()) {
                        Text(
                            item.groupName!!,
                            style = MaterialTheme.typography.labelSmall,
                            color = Color.White.copy(alpha = 0.78f),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                Spacer(Modifier.height(if (adaptive.isTv) 10.dp else 8.dp))
                Text(
                    item.displayTitle,
                    style = if (adaptive.isTv) MaterialTheme.typography.headlineMedium else MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.Bold,
                    color = Color.White,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                Spacer(Modifier.height(6.dp))
                if (progress != null) {
                    val episodeLabel = item.progressLabel(progress)
                    val ratio = (progress.position / progress.duration).coerceIn(0.0, 1.0)
                    Text(
                        "$episodeLabel · 已看 ${formatTime(progress.position)} / ${formatTime(progress.duration)}",
                        style = MaterialTheme.typography.bodySmall,
                        color = Color.White.copy(alpha = 0.85f),
                        maxLines = 1,
                    )
                    ThinProgress(
                        ratio = ratio,
                        modifier = Modifier
                            .padding(top = 8.dp)
                            .width(if (adaptive.isTv) 320.dp else 240.dp),
                    )
                } else {
                    val landed = item.summary?.landedCount ?: 0
                    val expected = item.summary?.expectedCount ?: 0
                    val nextAir = if (!item.officialCompleted) nextUnairedDate(item) else null
                    Text(
                        buildString {
                            append(libraryCardEpisodeSummary(landed, expected))
                            if (nextAir != null) append(" · 下次更新 $nextAir")
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = Color.White.copy(alpha = 0.84f),
                        maxLines = 1,
                    )
                }
                Spacer(Modifier.height(if (adaptive.isTv) 16.dp else 12.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                    val pillShape = RoundedCornerShape(50)
                    Button(
                        onClick = {
                            if (progress != null) onPlayResume(progress, item) else onOpen(item.id)
                        },
                        interactionSource = primaryInteraction,
                        shape = pillShape,
                        colors = ButtonDefaults.buttonColors(
                            containerColor = MaterialTheme.colorScheme.primary,
                            contentColor = MaterialTheme.colorScheme.onPrimary,
                        ),
                        contentPadding = PaddingValues(horizontal = 18.dp, vertical = 10.dp),
                        modifier = Modifier.tvFocusHighlight(pillShape, interactionSource = primaryInteraction, tvScale = 1.05f),
                    ) {
                        Icon(Icons.Default.PlayArrow, null, Modifier.size(18.dp))
                        Spacer(Modifier.width(6.dp))
                        Text(
                            if (progress != null) "立即续播" else "查看详情",
                            style = MaterialTheme.typography.labelLarge,
                            fontWeight = FontWeight.SemiBold,
                        )
                    }
                    if (progress != null) {
                        OutlinedButton(
                            onClick = { onOpen(item.id) },
                            interactionSource = detailInteraction,
                            shape = pillShape,
                            border = BorderStroke(1.dp, Color.White.copy(alpha = 0.42f)),
                            colors = ButtonDefaults.outlinedButtonColors(
                                containerColor = Color.White.copy(alpha = 0.12f),
                                contentColor = Color.White,
                            ),
                            contentPadding = PaddingValues(horizontal = 16.dp, vertical = 10.dp),
                            modifier = Modifier.tvFocusHighlight(pillShape, interactionSource = detailInteraction, tvScale = 1.05f),
                        ) {
                            Icon(Icons.Default.Info, null, Modifier.size(16.dp))
                            Spacer(Modifier.width(6.dp))
                            Text("作品详情", style = MaterialTheme.typography.labelLarge)
                        }
                    }
                }
            }
            // 右侧竖版海报主视觉框，保留番剧完整构图不裁头。
            Box(
                Modifier
                    .fillMaxHeight()
                    .aspectRatio(0.72f)
                    .shadow(8.dp, RoundedCornerShape(16.dp), clip = false)
                    .clip(RoundedCornerShape(16.dp))
                    .border(1.dp, Color.White.copy(alpha = 0.32f), RoundedCornerShape(16.dp)),
            ) {
                AsyncCover(
                    url = item.coverUrl,
                    description = "${item.displayTitle} 海报",
                    modifier = Modifier.fillMaxSize(),
                    fallbackUrl = item.coverFallbackUrl,
                )
            }
        }
    }
}

/**
 * 继续观看横向轨道：
 * - 精简标题行 + 数量徽章 + 方向翻页按钮（适配 Phone 触控与 TV/Pad 遥控器）
 * - 16:9 宽幅卡片：内置集数胶囊、右下播放钮、贴底进度条与简洁标题行
 */
@Composable
internal fun LibraryResumeRail(
    entries: List<Pair<WatchProgress, CatalogItem>>,
    onPlayResume: (WatchProgress, CatalogItem) -> Unit,
    modifier: Modifier = Modifier,
) {
    val railState = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val adaptive = LocalAdaptiveLayout.current
    val scheme = MaterialTheme.colorScheme
    val firstVisible by remember(railState) { derivedStateOf { railState.firstVisibleItemIndex } }

    Column(modifier.fillMaxWidth()) {
        BoxWithConstraints(Modifier.fillMaxWidth()) {
            val visibleCount = when {
                adaptive.isTv -> if (maxWidth >= 1000.dp) 4 else 3
                adaptive.isPad -> if (maxWidth >= 760.dp) 3 else 2
                else -> 2
            }
            val gap = adaptive.cardSpacing
            val cardWidth = (maxWidth - gap * (visibleCount - 1)) / visibleCount
            Column(Modifier.fillMaxWidth()) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(bottom = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "继续观看",
                        style = MaterialTheme.typography.titleLarge,
                        fontWeight = FontWeight.Bold,
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(
                        resumeRangeLabel(firstVisible, visibleCount, entries.size),
                        style = MaterialTheme.typography.labelSmall,
                        color = scheme.onSurfaceVariant,
                        modifier = Modifier
                            .clip(RoundedCornerShape(50))
                            .background(scheme.surfaceContainerHigh.copy(alpha = 0.72f))
                            .padding(horizontal = 8.dp, vertical = 3.dp),
                    )
                    Spacer(Modifier.weight(1f))
                    val prevInteraction = remember { MutableInteractionSource() }
                    val nextInteraction = remember { MutableInteractionSource() }
                    IconButton(
                        onClick = { scope.launch { railState.animateScrollToItem((railState.firstVisibleItemIndex - 1).coerceAtLeast(0)) } },
                        enabled = railState.canScrollBackward,
                        interactionSource = prevInteraction,
                        modifier = Modifier
                            .size(44.dp)
                            .tvFocusHighlight(CircleShape, interactionSource = prevInteraction, tvScale = 1.08f),
                    ) {
                        Icon(
                            Icons.Default.ChevronLeft,
                            "上一条观看记录",
                            Modifier.size(20.dp),
                            tint = if (railState.canScrollBackward) scheme.secondary else scheme.onSurfaceVariant.copy(alpha = 0.35f),
                        )
                    }
                    IconButton(
                        onClick = { scope.launch { railState.animateScrollToItem((railState.firstVisibleItemIndex + 1).coerceAtMost(entries.lastIndex)) } },
                        enabled = railState.canScrollForward,
                        interactionSource = nextInteraction,
                        modifier = Modifier
                            .size(44.dp)
                            .tvFocusHighlight(CircleShape, interactionSource = nextInteraction, tvScale = 1.08f),
                    ) {
                        Icon(
                            Icons.Default.ChevronRight,
                            "下一条观看记录",
                            Modifier.size(20.dp),
                            tint = if (railState.canScrollForward) scheme.secondary else scheme.onSurfaceVariant.copy(alpha = 0.35f),
                        )
                    }
                }
                LazyRow(
                    state = railState,
                    horizontalArrangement = Arrangement.spacedBy(gap),
                    contentPadding = PaddingValues(vertical = 2.dp),
                ) {
                    items(entries, key = { "${it.first.bangumiId}:${it.first.episode}:${it.first.file}" }) { (progress, item) ->
                        LibraryResumeCard(progress, item, Modifier.width(cardWidth)) { onPlayResume(progress, item) }
                    }
                }
            }
        }
    }
}

@Composable
private fun LibraryResumeCard(
    progress: WatchProgress,
    item: CatalogItem,
    modifier: Modifier,
    onClick: () -> Unit,
) {
    val episodeLabel = item.progressLabel(progress)
    val ratio = (progress.position / progress.duration).coerceIn(0.0, 1.0)
    val interaction = remember { MutableInteractionSource() }
    val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
    val cardShape = RoundedCornerShape(18.dp)

    Column(
        modifier = modifier
            .tvFocusHighlight(cardShape, interactionSource = interaction)
            .pressScale(interaction, pressedScale = 0.97f)
            .clip(cardShape)
            .background(MaterialTheme.colorScheme.surfaceContainerLow.copy(alpha = if (dark) 0.72f else 0.92f))
            .border(0.75.dp, MaterialTheme.colorScheme.outlineVariant.copy(alpha = if (dark) 0.42f else 0.55f), cardShape)
            .clickable(interactionSource = interaction, onClick = onClick)
            .semantics {
                contentDescription = "${item.displayTitle} $episodeLabel，从 ${formatTime(progress.position)} 继续观看"
            },
    ) {
        Box(
            Modifier
                .fillMaxWidth()
                .aspectRatio(16 / 9f),
        ) {
            AsyncCover(item.coverUrl, "${item.displayTitle} 封面", Modifier.fillMaxSize(), fallbackUrl = item.coverFallbackUrl)
            Box(Modifier.fillMaxSize().coverScrim())
            Text(
                episodeLabel,
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.SemiBold,
                color = Color.White,
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(7.dp)
                    .clip(RoundedCornerShape(50))
                    .background(Color(0xB80E1B27))
                    .border(0.5.dp, Color.White.copy(alpha = 0.24f), RoundedCornerShape(50))
                    .padding(horizontal = 8.dp, vertical = 2.dp),
            )
            Box(
                Modifier
                    .align(Alignment.BottomEnd)
                    .padding(end = 7.dp, bottom = 10.dp)
                    .size(28.dp)
                    .clip(CircleShape)
                    .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.94f))
                    .border(1.dp, Color.White.copy(alpha = 0.72f), CircleShape),
                contentAlignment = Alignment.Center,
            ) {
                Icon(Icons.Default.PlayArrow, null, Modifier.size(16.dp), tint = MaterialTheme.colorScheme.onPrimary)
            }
            ThinProgress(
                ratio = ratio,
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .fillMaxWidth()
                    .padding(horizontal = 7.dp, vertical = 4.dp)
                    .semantics { progressBarRangeInfo = ProgressBarRangeInfo(ratio.toFloat(), 0f..1f) },
            )
        }
        Column(Modifier.padding(horizontal = 10.dp, vertical = 8.dp)) {
            Text(
                item.displayTitle,
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                "${formatTime(progress.position)} / ${formatTime(progress.duration)}",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(top = 2.dp),
            )
        }
    }
}

/**
 * 重构后的竖版海报番剧卡（0.72 黄金海报比例）：
 * - 完整呈现动漫竖版主视觉，不再裁切人物头部
 * - 状态胶囊、评分徽章、追番心标与落盘进度条收拢在封面四角与底边
 * - 封面下方保持严格等高的 2 行标题 + 1 行精简集数/下次更新，确保整排卡片底线对齐
 */
@Composable
internal fun LibraryPosterCard(
    item: CatalogItem,
    onOpen: (Int) -> Unit,
    modifier: Modifier = Modifier,
) {
    val adaptive = LocalAdaptiveLayout.current
    val palette = ThemeState.palette
    val interaction = remember { MutableInteractionSource() }
    val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
    val coverRadius = ThemeState.cardRadius(if (adaptive.isTv) 18f else 16f)
    val coverShape = RoundedCornerShape(coverRadius)
    val focusShape = RoundedCornerShape(coverRadius + 2.dp)
    val posterBorderW = ThemeState.borderWidth(0.75f)
    val landed = item.summary?.landedCount ?: 0
    val expected = item.summary?.expectedCount ?: 0
    val activeDownloads = item.qb?.activeCount ?: 0
    val scoreText = remember(item.bangumiTv?.subject?.rating?.score) {
        formatCompactScore(item.bangumiTv?.subject?.rating?.score)
    }
    val nextAir = remember(item.officialCompleted, item.episodeStatuses) {
        if (!item.officialCompleted) nextUnairedDate(item) else null
    }

    Column(
        modifier = modifier
            .fillMaxWidth()
            .tvFocusHighlight(focusShape, interactionSource = interaction)
            .pressScale(interaction)
            .clickable(interactionSource = interaction, onClick = { onOpen(item.id) }),
    ) {
        Box(
            Modifier
                .fillMaxWidth()
                .aspectRatio(0.72f)
                .shadow(if (dark) 0.dp else (4f * ThemeState.shadowScale()).dp, coverShape, clip = false)
                .clip(coverShape)
                .then(
                    if (posterBorderW.value > 0f) {
                        Modifier.border(
                            posterBorderW,
                            palette.border ?: MaterialTheme.colorScheme.outlineVariant.copy(alpha = if (dark) 0.45f else 0.55f),
                            coverShape,
                        )
                    } else Modifier,
                ),
        ) {
            AsyncCover(
                url = item.coverUrl,
                description = "${item.displayTitle} 封面",
                modifier = Modifier.fillMaxSize(),
                fallbackUrl = item.coverFallbackUrl,
            )
            Box(Modifier.fillMaxSize().coverScrim())

            // 左上：完结状态胶囊
            Row(
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(7.dp)
                    .clip(RoundedCornerShape(50))
                    .background(Color(0xBF101D2A))
                    .border(0.5.dp, Color.White.copy(alpha = 0.22f), RoundedCornerShape(50))
                    .padding(horizontal = 7.dp, vertical = 3.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Box(
                    Modifier
                        .size(5.dp)
                        .clip(CircleShape)
                        .background(if (item.officialCompleted) StatusDownloading else LightBlue),
                )
                Text(
                    if (item.officialCompleted) "已完结" else "未完结",
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = Color.White,
                )
            }

            // 右上：Bangumi 评分徽章
            if (scoreText != null) {
                Text(
                    "★ $scoreText",
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.Bold,
                    color = ScoreOrange,
                    modifier = Modifier
                        .align(Alignment.TopEnd)
                        .padding(7.dp)
                        .clip(RoundedCornerShape(50))
                        .background(Color(0xBF101D2A))
                        .border(0.5.dp, Color.White.copy(alpha = 0.18f), RoundedCornerShape(50))
                        .padding(horizontal = 7.dp, vertical = 3.dp),
                )
            }

            // 左下：活动下载角标（仅下载中显示）
            if (activeDownloads > 0) {
                Text(
                    "下载中 · $activeDownloads",
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = Color(0xFF8BDFB7),
                    modifier = Modifier
                        .align(Alignment.BottomStart)
                        .padding(start = 7.dp, bottom = if (expected > 0) 13.dp else 7.dp)
                        .clip(RoundedCornerShape(50))
                        .background(Color(0xCC0D231B))
                        .border(0.5.dp, Color(0x668BDFB7), RoundedCornerShape(50))
                        .padding(horizontal = 7.dp, vertical = 2.dp),
                )
            }

            // 右下：追番心标
            if (item.followedByUser) {
                Box(
                    Modifier
                        .align(Alignment.BottomEnd)
                        .padding(end = 7.dp, bottom = if (expected > 0) 13.dp else 7.dp)
                        .size(26.dp)
                        .clip(CircleShape)
                        .background(Color(0xCC183952))
                        .border(0.75.dp, Color.White.copy(alpha = 0.45f), CircleShape),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(Icons.Default.Favorite, null, Modifier.size(13.dp), tint = Color(0xFFFF88A8))
                }
            }

            // 封面底边贴合进度条（仅已知总集数时展示）
            if (expected > 0) {
                ThinProgress(
                    ratio = landed.toDouble() / expected,
                    modifier = Modifier
                        .align(Alignment.BottomCenter)
                        .fillMaxWidth()
                        .padding(horizontal = 7.dp, vertical = 5.dp),
                )
            }
        }

        Text(
            item.displayTitle,
            style = if (adaptive.isTv) MaterialTheme.typography.titleMedium else MaterialTheme.typography.titleSmall,
            fontWeight = FontWeight.SemiBold,
            maxLines = 2,
            minLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = 8.dp),
        )
        Row(
            modifier = Modifier.fillMaxWidth().padding(top = 3.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(
                libraryCardEpisodeSummary(landed, expected),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
            )
            val tail = when {
                activeDownloads > 0 -> "下载中"
                nextAir != null -> "下次 $nextAir"
                !item.groupName.isNullOrBlank() -> item.groupName!!
                else -> null
            }
            if (tail != null) {
                Text(
                    "· $tail",
                    style = MaterialTheme.typography.labelSmall,
                    color = if (activeDownloads > 0) catalogDownloadColor() else MaterialTheme.colorScheme.onSurfaceVariant,
                    fontWeight = if (activeDownloads > 0) FontWeight.Medium else FontWeight.Normal,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
            }
        }
    }
}
