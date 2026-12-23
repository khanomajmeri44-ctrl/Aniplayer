package app.aniplayer.ui.screens

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.ButtonDefaults
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.luminance
import app.aniplayer.ui.components.HeaderCircleButton
import app.aniplayer.ui.components.StatusPillBadge
import app.aniplayer.ui.components.cardHairlineBorder
import app.aniplayer.ui.components.coverScrim
import app.aniplayer.ui.components.tvFocusHighlight
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material3.OutlinedButton
import androidx.compose.material.icons.filled.MoreHoriz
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
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import app.aniplayer.ui.theme.GlassFilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import app.aniplayer.ui.theme.*
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.playback.PlaybackResourcePrewarm
import kotlin.math.roundToInt
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.SeriesEntry
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.store.DetailViewState
import app.aniplayer.shared.store.LibraryViewState
import app.aniplayer.ui.components.EmptyState
import app.aniplayer.ui.components.RatingText
import app.aniplayer.ui.components.StatusChip
import app.aniplayer.ui.components.CenteredProgress
import app.aniplayer.ui.components.LinearProgressLabeled
import app.aniplayer.ui.components.formatBytes
import app.aniplayer.ui.components.pressScale
import app.aniplayer.ui.components.formatTime
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DetailScreen(
    client: AniPlayerClient,
    onBack: () -> Unit,
    onPlay: (EpisodeMedia) -> Unit,
    onInstallment: (Int) -> Unit,
    canManage: Boolean = true,
) {
    val state by client.detailStore.state.collectAsStateWithLifecycle()
    val scope = rememberCoroutineScope()
    val context = androidx.compose.ui.platform.LocalContext.current
    // 预热“继续播放”目标集的媒体信息到 videoMeta 单飞缓存（TTL 60s）：
    // 该缓存只保留最后一次请求，预热多集只有最后一集有效；单集预热选
    // DetailHero 播放按钮实际会打开的那一集，用户点开播放器时直接命中。
    // 键用 (bangumiId, historyReady) 而不是整个 state：下载完成轮询会反复 load()
    // 产生新的 Content 实例，按对象做键会把 meta 预热和 24 张缩略图串行预取
    // 整段重跑一遍（每张间隔 80ms）。
    val detailContent = state as? DetailViewState.Content
    LaunchedEffect(detailContent?.bangumiId, detailContent?.historyReady) {
        val value = detailContent ?: return@LaunchedEffect
        installmentResumeTarget(value.catalog.items, value.watchProgress)?.let { target ->
            if (target.playable) {
                runCatching { client.services.videoMeta(value.bangumiId, target.episode, target.file, target.kind) }
            }
        }
        // 媒体信息预热完成后再串行预取选集缩略图：进播放器打开选集网格时直接命中缓存
        prefetchEpisodeThumbnails(context, value.catalog.items.map { it.thumbnail })
    }
    // Best-effort continuation prewarm; this does not prove cold-at-click startup.
    DetailPlaybackPrewarm(state as? DetailViewState.Content) { target ->
        PlaybackResourcePrewarm.prewarmEpisode(
            services = client.services,
            bangumiId = target.bangumiId,
            episode = target.episode,
            file = target.file,
            episodeKind = target.episodeKind,
            // 与 MainActivity.buildClient 注入协调器的偏好同源，保证预热的
            // VTT 轨道选择与 open() 实际选轨一致。
            languagePref = app.aniplayer.subtitle.loadSubtitlePref(context),
            display = app.aniplayer.shared.playback.SubtitleDisplayPrefs(
                offsetSeconds = app.aniplayer.platform.PlaybackDisplayPrefs.subtitleOffset(context).toDouble(),
                linePercent = app.aniplayer.platform.PlaybackDisplayPrefs.subtitleLine(context).roundToInt(),
                sizePercent = app.aniplayer.platform.PlaybackDisplayPrefs.subtitleSize(context).roundToInt(),
            ),
        )
    }
    var followed by remember { mutableStateOf(false) }
    var catalogItem by remember { mutableStateOf<CatalogItem?>(null) }
    var actionEpisode by remember { mutableStateOf<EpisodeMedia?>(null) }
    var showMetadataSheet by remember { mutableStateOf(false) }
    var catalogRefreshTick by remember { mutableIntStateOf(0) }
    val bangumiId = (state as? DetailViewState.Content)?.bangumiId ?: 0
    LaunchedEffect(bangumiId, catalogRefreshTick) {
        if (bangumiId <= 0) return@LaunchedEffect
        // 先从片库内存状态即时补水（0 网络等待），再网络刷新兜底。
        (client.libraryStore.state.value as? LibraryViewState.Content)?.items
            ?.firstOrNull { it.id == bangumiId }
            ?.let { item ->
                if (catalogItem?.id != bangumiId) {
                    catalogItem = item
                    followed = item.followedByUser
                }
            }
        runCatching { client.services.catalog(catalogRefreshTick > 0) }
            .onSuccess { payload ->
                payload.items.firstOrNull { it.id == bangumiId }?.let { item ->
                    catalogItem = item
                    followed = item.followedByUser
                }
            }
    }
    GlassPage(header = {
        TopAppBar(
            title = { Text(catalogItem?.displayTitle ?: "番剧详情", maxLines = 1, overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.Bold) },
            navigationIcon = {
                HeaderCircleButton(
                    icon = Icons.AutoMirrored.Filled.ArrowBack,
                    contentDescription = "返回",
                    onClick = onBack,
                    modifier = Modifier.padding(start = 6.dp),
                )
            },
            actions = {
                if (canManage && !catalogItem?.libraryKey.isNullOrBlank()) {
                    HeaderCircleButton(
                        icon = Icons.Default.Tune,
                        contentDescription = "编辑番剧信息",
                        onClick = { showMetadataSheet = true },
                        modifier = Modifier.padding(end = 6.dp),
                    )
                }
            },
            colors = TopAppBarDefaults.topAppBarColors(containerColor = Color.Transparent),
        )
    }) {
        val padding = PaddingValues(top = LocalGlassTop.current)
        val adaptive = LocalAdaptiveLayout.current
        // 平板/电视双栏: 左侧海报+简介+操作, 右侧剧集列表; 手机保持单列
        val twoPane = adaptive.twoPaneDetail
        val leftWeight = if (adaptive.isTv) 0.38f else 0.44f
        val rightWeight = 1f - leftWeight
        val hero: @Composable () -> Unit = {
            catalogItem?.let { item ->
                DetailHero(
                    item = item,
                    followed = followed,
                    content = state as? DetailViewState.Content,
                    onFollow = {
                        val next = !followed
                        followed = next
                        scope.launch {
                            val result = runCatching { client.services.follow(item.id, next) }
                            if (result.isFailure) followed = !next
                        }
                    },
                    onResume = { episode -> onPlay(episode) },
                )
            }
        }
        val content: @Composable (Modifier) -> Unit = { m ->
            DetailContent(
                client = client,
                state = state,
                onBack = onBack,
                onInstallment = { entry ->
                    onInstallment(entry.id)
                    client.detailStore.selectInstallment(entry)
                },
                onEpisode = { episode ->
                    client.detailStore.selectEpisode(episode)
                    if (episode.playable) onPlay(episode) else actionEpisode = episode
                },
                modifier = m,
                onEpisodeActions = { actionEpisode = it },
            )
        }
        if (twoPane) {
            Row(Modifier.padding(padding).fillMaxSize()) {
                Column(Modifier.weight(leftWeight).fillMaxSize().verticalScroll(rememberScrollState())) { hero() }
                DetailContent(
                    client = client,
                    state = state,
                    onBack = onBack,
                    onInstallment = { entry ->
                        onInstallment(entry.id)
                        client.detailStore.selectInstallment(entry)
                    },
                    onEpisode = { episode ->
                        client.detailStore.selectEpisode(episode)
                        if (episode.playable) onPlay(episode) else actionEpisode = episode
                    },
                    modifier = Modifier.weight(rightWeight).fillMaxSize(),
                    onEpisodeActions = { actionEpisode = it },
                )
            }
        } else {
            BoxWithConstraints(Modifier.padding(padding).fillMaxSize()) {
                // Expanded metadata scrolls within a bounded hero, keeping episodes reachable.
                val heroMaxHeight = maxHeight * 0.55f
                Column(Modifier.fillMaxSize()) {
                    Column(Modifier.fillMaxWidth().heightIn(max = heroMaxHeight).verticalScroll(rememberScrollState())) { hero() }
                    content(Modifier.weight(1f))
                }
            }
        }
        actionEpisode?.let { selected ->
            EpisodeActionSheet(
                client = client,
                bangumiId = (state as? DetailViewState.Content)?.bangumiId ?: 0,
                episode = selected,
                onDismiss = { actionEpisode = null },
                onDone = {
                    val currentId = (state as? DetailViewState.Content)?.bangumiId
                    if (currentId != null) client.detailStore.load(currentId)
                },
            )
        }
        if (showMetadataSheet) {
            catalogItem?.let { current ->
                LibraryMetadataSheet(
                    client = client,
                    item = current,
                    onDismiss = { showMetadataSheet = false },
                    onUpdated = {
                        catalogRefreshTick += 1
                        client.libraryStore.refresh()
                        if (bangumiId > 0) client.detailStore.load(bangumiId)
                    },
                )
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun DetailHero(
    item: CatalogItem,
    followed: Boolean,
    content: DetailViewState.Content?,
    onFollow: () -> Unit,
    onResume: (EpisodeMedia) -> Unit,
) {
    val scheme = MaterialTheme.colorScheme
    val dark = scheme.surface.luminance() < 0.3f
    val coverShape = RoundedCornerShape(16.dp)
    Column(Modifier.fillMaxWidth().padding(horizontal = catalogPagePadding(), vertical = 12.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
            Box(
                Modifier
                    .width(98.dp)
                    .aspectRatio(0.72f)
                    .shadow(if (dark) 0.dp else 6.dp, coverShape, clip = false)
                    .clip(coverShape)
                    .border(0.75.dp, scheme.outlineVariant.copy(alpha = 0.65f), coverShape),
            ) {
                AsyncCover(item.coverUrl, "${item.displayTitle} 封面", Modifier.fillMaxSize(), fallbackUrl = item.coverFallbackUrl)
            }
            Column(Modifier.padding(start = 14.dp).weight(1f)) {
                Text(item.displayTitle, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    modifier = Modifier.padding(top = 8.dp),
                ) {
                    val rating = item.bangumiTv?.subject?.rating
                    if (rating?.score != null) {
                        Box(
                            Modifier
                                .clip(RoundedCornerShape(8.dp))
                                .background(ScoreOrange.copy(alpha = if (dark) 0.16f else 0.12f))
                                .padding(horizontal = 7.dp, vertical = 2.dp),
                        ) {
                            RatingText(rating.score, rating.total)
                        }
                    }
                    StatusPillBadge(
                        label = if (item.officialCompleted) "已完结" else "未完结",
                        accentColor = if (item.officialCompleted) StatusDownloading else scheme.secondary,
                        textColor = if (item.officialCompleted) catalogDownloadColor() else scheme.secondary,
                    )
                    Text(
                        item.groupName ?: "字幕组未记录",
                        style = MaterialTheme.typography.labelSmall,
                        color = scheme.onSurfaceVariant,
                        modifier = Modifier
                            .clip(RoundedCornerShape(8.dp))
                            .background(scheme.surfaceContainerHigh.copy(alpha = 0.72f))
                            .padding(horizontal = 7.dp, vertical = 3.dp),
                    )
                }
                val subject = item.bangumiTv?.subject
                if (!subject?.summary.isNullOrBlank()) {
                    var expanded by remember(item.id) { mutableStateOf(false) }
                    Column(
                        Modifier
                            .padding(top = 6.dp)
                            .heightIn(min = 48.dp)
                            .animateContentSize()
                            .clickable { expanded = !expanded },
                    ) {
                        Text(
                            subject!!.summary!!,
                            style = MaterialTheme.typography.bodySmall,
                            color = scheme.onSurfaceVariant,
                            maxLines = if (expanded) 12 else 2,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            if (expanded) "收起简介" else "展开简介",
                            style = MaterialTheme.typography.labelSmall,
                            color = scheme.secondary,
                            modifier = Modifier.padding(top = 2.dp),
                        )
                    }
                }
            }
        }
        Row(Modifier.fillMaxWidth().padding(top = 14.dp), horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
            content?.let { value ->
                val resumeTarget = installmentResumeTarget(value.catalog.items, value.watchProgress)
                Button(
                    onClick = { resumeTarget?.let(onResume) },
                    enabled = value.historyReady && resumeTarget != null,
                    elevation = ButtonDefaults.buttonElevation(defaultElevation = if (dark) 0.dp else 2.dp),
                    modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                    shape = RoundedCornerShape(16.dp),
                ) {
                    Icon(Icons.Default.PlayArrow, null, Modifier.size(20.dp))
                    Spacer(Modifier.width(6.dp))
                    Text(when {
                        !value.historyReady -> "读取进度…"
                        resumeTarget == null -> "暂无可播放剧集"
                        value.watchProgress.isEmpty() -> "开始播放"
                        else -> "继续播放 ${resumeTarget.playbackLabel}"
                    }, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold)
                }
            }
            OutlinedButton(
                onClick = onFollow,
                modifier = Modifier.heightIn(min = 48.dp),
                shape = RoundedCornerShape(16.dp),
                colors = ButtonDefaults.outlinedButtonColors(
                    containerColor = if (followed) scheme.primaryContainer.copy(alpha = 0.72f) else scheme.surface,
                    contentColor = if (followed) scheme.onPrimaryContainer else scheme.secondary,
                ),
                border = if (followed) BorderStroke(1.dp, scheme.primary.copy(alpha = 0.4f)) else cardHairlineBorder(0.75f),
            ) {
                val pulse = app.aniplayer.ui.components.rememberHeartPulse(followed)
                Icon(
                    if (followed) Icons.Default.Favorite else Icons.Default.FavoriteBorder,
                    null,
                    Modifier.size(18.dp).graphicsLayer { scaleX = pulse; scaleY = pulse },
                    tint = if (followed) Color(0xFFE85D8A) else scheme.secondary,
                )
                Spacer(Modifier.width(5.dp))
                Text(if (followed) "已追番" else "追番", fontWeight = FontWeight.SemiBold)
            }
        }
    }
}

/**
 * 继续播放目标：最近观看的可播放集优先；该集已看完（completed 标记或播放到
 * 接近结尾，与播放协调器 resumePosition 的余量规则一致）时自动跳到之后的
 * 下一可播集（最后一集看完则保持原集重看）；无观看进度回第一集。
 */
fun installmentResumeTarget(items: List<EpisodeMedia>, progress: List<WatchProgress>): EpisodeMedia? {
    val available = items.filter { it.playable }.sortedBy { it.displayNumber }
    if (available.isEmpty()) return null
    val latest = progress.sortedByDescending { it.updatedAt }
        .firstOrNull { entry -> available.any { it.kind == entry.episodeKind && it.episode == entry.episode } }
        ?: return available.firstOrNull { it.kind == "tv" } ?: available.first()
    val playable = available.filter { it.kind == latest.episodeKind }
    val current = playable.firstOrNull { it.episode == latest.episode && it.file == latest.file }
        ?: playable.firstOrNull { it.episode == latest.episode }
        ?: return playable.first()
    // 已看完 = completed 标记, 或未标记但播放到接近结尾余量（与协调器同规则）
    val nearEnd = latest.duration > 0 &&
        latest.position >= latest.duration - minOf(90.0, latest.duration * 0.2)
    if (!latest.completed && !nearEnd) return current
    return playable.getOrNull(playable.indexOf(current) + 1) ?: current
}

/**
 * 内容级组合（instrumentation 测试直接使用）：季度选择、"已观看 mm:ss / hh:mm" 文案与
 * 剧集名点击行为保持不变。
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun DetailContent(
    client: AniPlayerClient,
    state: DetailViewState,
    onBack: () -> Unit,
    onInstallment: (SeriesEntry) -> Unit,
    onEpisode: (EpisodeMedia) -> Unit,
    modifier: Modifier = Modifier,
    onEpisodeActions: (EpisodeMedia) -> Unit = onEpisode,
) {
    val contentId = (state as? DetailViewState.Content)?.bangumiId
    var downloadStatus by remember(contentId) { mutableStateOf<Map<String, app.aniplayer.shared.model.EpisodeDownloadStatusFull>>(emptyMap()) }
    LaunchedEffect(contentId, (state as? DetailViewState.Content)?.catalog) {
        val content = state as? DetailViewState.Content ?: return@LaunchedEffect
        var active = content.catalog.items.filter { it.waitsForDownload }.map { it.downloadStatusKey }
        var failures = 0
        while (active.isNotEmpty()) {
            try {
                val snapshot = client.services.episodeDownloads(content.bangumiId, active).episodes
                downloadStatus = downloadStatus + snapshot
                failures = 0
                if (active.any { snapshot[it]?.isPlayable == true }) {
                    // Wait for the refreshed catalogue's actual file index before playing.
                    client.detailStore.load(content.bangumiId)
                }
                active = active.filter { key ->
                    snapshot[key]?.let { it.shouldPoll || it.isPlayable } == true
                }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                if (++failures >= 4) return@LaunchedEffect
            }
            if (active.isNotEmpty()) delay(5000)
        }
    }
    when (val value = state) {
        // weight(1f) 只约束高度不约束宽度，必须补 fillMaxWidth 否则加载框收窄贴左。
        DetailViewState.Idle, DetailViewState.Loading -> CenteredProgress("正在加载剧集…", modifier.fillMaxWidth())
        is DetailViewState.Error -> EmptyState(value.message, "返回", onBack, modifier)
        is DetailViewState.Content -> {
            val adaptiveDetail = LocalAdaptiveLayout.current
            val twoColEpisodes = adaptiveDetail.isTv && adaptiveDetail.widthDp >= 1080
            var episodeKind by rememberSaveable(value.bangumiId) { mutableIntStateOf(0) }
            val tvEpisodes = value.catalog.items.filter { it.kind == "tv" }
            val spEpisodes = value.catalog.items.filter { it.kind != "tv" }
            val extras = rememberEpisodeExtras(client.services, value.bangumiId)
            val visible = if (episodeKind == 1) spEpisodes else tvEpisodes
            LazyColumn(
                modifier.fillMaxSize(),
                verticalArrangement = Arrangement.spacedBy(12.dp),
                contentPadding = PaddingValues(horizontal = catalogPagePadding(), vertical = 8.dp),
            ) {
                if (!value.refreshError.isNullOrBlank()) {
                    item { app.aniplayer.ui.components.ErrorBanner("刷新失败，显示已缓存内容：${value.refreshError}") }
                }
                val installments = value.catalog.seriesEntries.distinctBy { it.id }
                val expected = installments.sumOf { it.expectedCount }.takeIf { it > 0 } ?: value.catalog.items.size
                val landed = if (installments.isNotEmpty()) installments.sumOf { it.landedCount } else value.catalog.items.count { it.playable || it.status in setOf("complete", "ok") }
                item {
                    FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text("剧集列表", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                        Text("已落盘 $landed / $expected 集", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                if (value.catalog.seriesEntries.size > 1) {
                    item {
                        LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            items(value.catalog.seriesEntries, key = { it.id }) { entry ->
                                GlassFilterChip(
                                    selected = entry.id == value.bangumiId,
                                    onClick = { onInstallment(entry) },
                                    label = {
                                        Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                            Text(entry.label)
                                            Text(
                                                "${entry.landedCount}/${entry.expectedCount.takeIf { it > 0 } ?: "-"}",
                                                style = MaterialTheme.typography.labelSmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            )
                                        }
                                    },
                                )
                            }
                        }
                    }
                }
                item { app.aniplayer.ui.components.ThinProgress(if (expected > 0) landed.toDouble() / expected else 0.0) }
                if (spEpisodes.isNotEmpty()) {
                    item {
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            CatalogFilterButton(episodeKind == 0, { episodeKind = 0 }, "正片")
                            CatalogFilterButton(episodeKind == 1, { episodeKind = 1 }, "SP ${spEpisodes.size}")
                        }
                    }
                }
                if (twoColEpisodes) {
                    val rows = visible.chunked(2)
                    items(rows.size, key = { idx -> "ep-row-$idx" }) { idx ->
                        val pair = rows[idx]
                        Row(
                            Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            pair.forEach { episode ->
                                val progress = value.watchProgress
                                    .filter { it.episodeKind == episode.kind && it.episode == episode.episode && it.file == episode.file }
                                    .maxByOrNull { it.updatedAt }
                                EpisodeRow(
                                    episode = episode,
                                    progress = progress,
                                    download = downloadStatus[episode.downloadStatusKey],
                                    onActions = { onEpisodeActions(episode) },
                                    modifier = Modifier.weight(1f),
                                ) { onEpisode(episode) }
                            }
                            if (pair.size == 1) Spacer(Modifier.weight(1f))
                        }
                    }
                } else {
                    items(visible, key = { "${it.kind}:${it.episode}:${it.file}" }) { episode ->
                        val progress = value.watchProgress
                            .filter { it.episodeKind == episode.kind && it.episode == episode.episode && it.file == episode.file }
                            .maxByOrNull { it.updatedAt }
                        EpisodeRow(episode, progress, downloadStatus[episode.downloadStatusKey], onActions = { onEpisodeActions(episode) }) { onEpisode(episode) }
                    }
                }
                episodeExtras(extras)
                item { Spacer(Modifier.navigationBarsPadding().height(8.dp)) }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun EpisodeRow(
    episode: EpisodeMedia,
    progress: WatchProgress?,
    download: app.aniplayer.shared.model.EpisodeDownloadStatusFull?,
    onActions: () -> Unit,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    val interaction = remember { androidx.compose.foundation.interaction.MutableInteractionSource() }
    val scheme = MaterialTheme.colorScheme
    val inProgress = progress != null && !progress.completed && progress.position > 0.0
    val cardBorder = if (inProgress) BorderStroke(1.25.dp, scheme.primary.copy(alpha = 0.65f)) else null
    app.aniplayer.ui.theme.GlassCard(
        modifier = modifier
            .fillMaxWidth()
            .tvFocusHighlight(RoundedCornerShape(22.dp), interactionSource = interaction)
            .pressScale(interaction, pressedScale = 0.97f)
            .clickable(interactionSource = interaction, enabled = episode.playable, onClick = onClick),
        border = cardBorder,
    ) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier
                    .width(98.dp)
                    .aspectRatio(16 / 9f)
                    .clip(RoundedCornerShape(13.dp))
                    .border(0.5.dp, scheme.outlineVariant.copy(alpha = 0.55f), RoundedCornerShape(13.dp)),
            ) {
                AsyncCover(app.aniplayer.ui.components.smallThumbnailUrl(episode.thumbnail), "${episode.cardTitle} 缩略图", Modifier.fillMaxSize())
                if (episode.playable) {
                    Box(Modifier.fillMaxSize().coverScrim())
                    Box(
                        Modifier
                            .align(Alignment.Center)
                            .size(30.dp)
                            .clip(CircleShape)
                            .background(Color(0xB8111F2D))
                            .border(0.75.dp, Color.White.copy(alpha = 0.6f), CircleShape),
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(Icons.Default.PlayArrow, "播放", tint = Color.White, modifier = Modifier.size(18.dp))
                    }
                }
            }
            Column(Modifier.padding(start = 12.dp).weight(1f)) {
                val episodeLabel = episode.cardTitle
                Text(episodeLabel, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                    modifier = Modifier.padding(top = 4.dp),
                ) {
                    if (episode.playable) {
                        StatusPillBadge(
                            label = "可播放",
                            accentColor = scheme.secondary,
                            textColor = scheme.secondary,
                        )
                    } else if (download != null && !download.isPlayable) {
                        StatusPillBadge(label = download.displayLabel, accentColor = catalogDownloadColor())
                    } else if (episode.status == "complete") {
                        StatusPillBadge(label = "等待媒体扫描确认", accentColor = catalogDownloadColor())
                    } else {
                        StatusChip(episode.status)
                    }
                    episode.airdate?.let {
                        Text(
                            it,
                            style = MaterialTheme.typography.labelSmall,
                            color = scheme.onSurfaceVariant,
                            modifier = Modifier.padding(top = 2.dp),
                        )
                    }
                }
                // 行内下载进度: 百分比 + 速度 + 预计剩余时间（未完全下载时展示）
                if (!episode.playable && download?.shouldPoll == true) {
                    val p = download.progress
                    val speed = if (download.showDownloadSpeed) {
                        " · ${formatBytes(p.downloadSpeed)}/s · 剩余 ${p.etaSeconds?.let { formatTime(it) } ?: "未知"}"
                    } else ""
                    LinearProgressLabeled(
                        p.ratio,
                        color = catalogDownloadColor(),
                        label = "${p.percent.toInt()}%$speed",
                        modifier = Modifier.padding(top = 6.dp),
                    )
                }
                progress?.let { watched ->
                    val duration = watched.duration.takeIf { it > 0.0 }
                    if (watched.completed) {
                        Text("已看完", style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.Medium, color = scheme.secondary, modifier = Modifier.padding(top = 4.dp))
                    } else if (watched.position > 0.0) {
                        Text(
                            "已观看 ${formatTime(watched.position)}${duration?.let { " / ${formatTime(it)}" }.orEmpty()}",
                            style = MaterialTheme.typography.labelSmall,
                            color = scheme.onSurfaceVariant,
                            modifier = Modifier.padding(top = 4.dp),
                        )
                        duration?.let {
                            app.aniplayer.ui.components.ThinProgress(
                                watched.position / it,
                                Modifier.padding(top = 4.dp),
                            )
                        }
                    }
                }
            }
            if (episode.status !in setOf("upcoming", "not_aired")) {
                Box(Modifier.size(48.dp), contentAlignment = Alignment.Center) {
                    androidx.compose.material3.Surface(
                        onClick = onActions,
                        shape = CircleShape,
                        color = scheme.surfaceContainerHigh.copy(alpha = 0.72f),
                        modifier = Modifier.size(36.dp),
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(Icons.Default.MoreHoriz, "${episode.playbackLabel}资源操作", tint = scheme.secondary, modifier = Modifier.size(20.dp))
                        }
                    }
                }
            }
        }
    }
}
