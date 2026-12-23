package app.aniplayer.ui.screens.player

import app.aniplayer.ui.screens.matches
import app.aniplayer.ui.screens.progressKey
import app.aniplayer.ui.screens.playbackLabel
import android.provider.OpenableColumns
import android.view.KeyEvent as AndroidKeyEvent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusGroup
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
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
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AssistChip
import androidx.compose.material3.AssistChipDefaults
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.ScrollableTabRow
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRowDefaults
import androidx.compose.material3.TabRowDefaults.tabIndicatorOffset
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.DanmakuFontEntry
import app.aniplayer.shared.model.DanmakuPayload
import app.aniplayer.shared.model.DanmakuSettings
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.SubtitlesPayload
import app.aniplayer.shared.model.VideoFileSummary
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.playback.PlaybackAudioOptions
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.shared.playback.isVttConvertibleSubtitle
import app.aniplayer.shared.store.WatchRoomPhase
import app.aniplayer.shared.store.WatchRoomViewState
import app.aniplayer.subtitle.SubtitleStylePreset
import app.aniplayer.ui.components.CenteredProgress
import app.aniplayer.ui.playback.SubtitleFontOption
import app.aniplayer.ui.screens.compact
import app.aniplayer.ui.theme.GlassModalBottomSheet
import app.aniplayer.ui.theme.LightBlue
import app.aniplayer.ui.theme.LightBlueStrong
import app.aniplayer.ui.theme.LocalAdaptiveLayout
import app.aniplayer.ui.theme.ScoreOrange
import coil3.compose.AsyncImage
import coil3.request.ImageRequest
import coil3.request.crossfade
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * 播放器自适应面板容器：
 * - 横屏全屏：Bilibili 风格右侧滑入半透明毛玻璃侧边抽屉（左侧点按自动关闭，不打断播放）
 * - 竖屏模式：底部圆角模态面板（GlassModalBottomSheet）
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun PlayerAdaptiveSheetHost(
    currentSheet: SheetPanel,
    isLandscape: Boolean,
    onDismiss: () -> Unit,
    content: @Composable (dismissWithAnim: (() -> Unit) -> Unit) -> Unit,
) {
    val scope = rememberCoroutineScope()
    val isTv = LocalAdaptiveLayout.current.isTv
    if (isLandscape) {
        AnimatedVisibility(
            visible = currentSheet != SheetPanel.NONE,
            enter = fadeIn(),
            exit = fadeOut(),
        ) {
            Box(Modifier.fillMaxSize()) {
                Box(
                    Modifier
                        .fillMaxSize()
                        .background(Color.Black.copy(alpha = 0.36f))
                        .focusProperties { canFocus = !isTv }
                        .clickable(
                            interactionSource = remember { MutableInteractionSource() },
                            indication = null,
                            onClick = onDismiss,
                        ),
                )
            }
        }
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.CenterEnd) {
            AnimatedVisibility(
                visible = currentSheet != SheetPanel.NONE,
                enter = slideInHorizontally { it } + fadeIn(),
                exit = slideOutHorizontally { it } + fadeOut(),
            ) {
                Surface(
                    color = Color(0xEB12161C),
                    shape = RoundedCornerShape(topStart = 18.dp, bottomStart = 18.dp),
                    border = BorderStroke(0.8.dp, Color.White.copy(alpha = 0.12f)),
                    modifier = Modifier
                        .width(344.dp)
                        .fillMaxHeight()
                        .focusProperties { canFocus = !isTv }
                        .clickable(
                            interactionSource = remember { MutableInteractionSource() },
                            indication = null,
                            onClick = {},
                        ),
                ) {
                    Box(
                        Modifier
                            .fillMaxSize()
                            .statusBarsPadding()
                            .navigationBarsPadding()
                            .padding(top = 18.dp),
                    ) {
                        val drawerContent: @Composable () -> Unit = {
                            content { after ->
                                onDismiss()
                                after()
                            }
                        }
                        if (isTv) {
                            TvPlayerDrawerFocus(
                                active = currentSheet != SheetPanel.NONE,
                                onDismiss = onDismiss,
                                content = drawerContent,
                            )
                        } else {
                            drawerContent()
                        }
                    }
                }
            }
        }
    } else if (currentSheet != SheetPanel.NONE) {
        val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
        GlassModalBottomSheet(
            onDismissRequest = onDismiss,
            sheetState = sheetState,
            containerColor = Color(0xFF161A20),
        ) {
            content { after ->
                scope.launch { sheetState.hide() }.invokeOnCompletion {
                    onDismiss()
                    after()
                }
            }
        }
    }
}

@Composable
private fun TvPlayerDrawerFocus(
    active: Boolean,
    onDismiss: () -> Unit,
    content: @Composable () -> Unit,
) {
    val closeFocus = remember { FocusRequester() }
    LaunchedEffect(active) {
        if (active) {
            withFrameNanos { }
            closeFocus.requestFocus()
        }
    }
    Column(
        Modifier
            .fillMaxSize()
            .onPreviewKeyEvent {
                if (it.type == KeyEventType.KeyDown && it.nativeKeyEvent.keyCode == AndroidKeyEvent.KEYCODE_ESCAPE) {
                    onDismiss()
                    true
                } else {
                    false
                }
            }
            .focusProperties { onExit = { if (active) cancelFocusChange() } }
            .focusGroup(),
    ) {
        ModernGlassIconButton(
            icon = Icons.Default.Close,
            contentDescription = "关闭播放面板",
            onClick = onDismiss,
            modifier = Modifier.padding(start = 16.dp).focusRequester(closeFocus),
        )
        Box(Modifier.weight(1f)) { content() }
    }
}

@Composable
internal fun EpisodesPanelContent(
    client: AniPlayerClient,
    catalog: EpisodeCatalog?,
    progressMap: Map<String, WatchProgress>,
    current: PlaybackRequest?,
    guestLocked: Boolean,
    onSelect: (Pair<Int, EpisodeMedia>) -> Unit,
) {
    var installment by rememberSaveable(catalog?.seriesKey) { mutableIntStateOf(0) }
    var extraEpisodes by remember { mutableStateOf<Map<Int, List<EpisodeMedia>>>(emptyMap()) }

    Column(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 20.dp)
            .padding(bottom = 28.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("选集播放", color = Color.White, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
            if (guestLocked) {
                Text("一起看中仅房主可切集", color = ScoreOrange, style = MaterialTheme.typography.labelSmall)
            }
        }

        Spacer(Modifier.height(14.dp))

        if (catalog == null) {
            CenteredProgress("正在读取剧集列表…", Modifier.fillMaxWidth().height(260.dp))
            return@Column
        }

        if (catalog.seriesEntries.size > 1) {
            LazyRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                modifier = Modifier.padding(bottom = 12.dp),
            ) {
                items(catalog.seriesEntries.indices.toList()) { index ->
                    val entry = catalog.seriesEntries[index]
                    val isSelected = installment == index
                    Surface(
                        onClick = { installment = index },
                        shape = RoundedCornerShape(12.dp),
                        color = if (isSelected) LightBlue else Color(0xFF242A32),
                    ) {
                        Text(
                            entry.label,
                            color = Color.White,
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = if (isSelected) FontWeight.Bold else FontWeight.Normal,
                            modifier = Modifier.padding(horizontal = 14.dp, vertical = 7.dp),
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
            CenteredProgress("正在解析分季…", Modifier.fillMaxWidth().height(200.dp))
            return@Column
        }

        LazyVerticalGrid(
            columns = GridCells.Adaptive(minSize = 68.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
            modifier = Modifier.height(340.dp),
            contentPadding = PaddingValues(vertical = 6.dp),
        ) {
            items(episodes, key = { "${it.kind}:${it.episode}:${it.file}" }) { ep ->
                val owner = targetEntry?.id ?: current?.bangumiId ?: 0
                val progress = progressMap[ep.progressKey(owner)]
                val ratio = if ((progress?.duration ?: 0.0) > 0) progress!!.position / progress.duration else 0.0
                val isSelected = current?.bangumiId == owner && ep.matches(current)

                Surface(
                    onClick = { if (ep.playable && !guestLocked) onSelect(owner to ep) },
                    shape = RoundedCornerShape(12.dp),
                    color = when {
                        isSelected -> LightBlue
                        ep.playable -> Color(0xFF222831)
                        else -> Color(0xFF191D24)
                    },
                    modifier = Modifier
                        .height(60.dp)
                        .border(
                            1.dp,
                            if (isSelected) LightBlueStrong else Color.White.copy(alpha = 0.08f),
                            RoundedCornerShape(12.dp),
                        ),
                ) {
                    Column(
                        modifier = Modifier.fillMaxSize(),
                        verticalArrangement = Arrangement.SpaceBetween,
                        horizontalAlignment = Alignment.CenterHorizontally,
                    ) {
                        Spacer(Modifier.height(4.dp))
                        Text(
                            if (ep.kind == "sp") ep.playbackLabel else ep.displayNumber.compact,
                            color = if (isSelected) Color.White else if (ep.playable) Color(0xFFE4E9ED) else Color(0xFF6B7280),
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = if (isSelected) FontWeight.Bold else FontWeight.Medium,
                        )
                        if (ratio > 0.0) {
                            Box(
                                Modifier
                                    .fillMaxWidth()
                                    .height(3.5.dp)
                                    .background(Color.Black.copy(alpha = 0.3f)),
                            ) {
                                Box(
                                    Modifier
                                        .fillMaxWidth(ratio.coerceIn(0.0, 1.0).toFloat())
                                        .fillMaxHeight()
                                        .background(if (isSelected) Color.White else LightBlue),
                                )
                            }
                        } else {
                            Spacer(Modifier.height(3.5.dp))
                        }
                    }
                }
            }
        }
    }
}

/** Bilibili 风格独立清晰度与流来源快捷选择面板。 */
@Composable
internal fun QualityPanelContent(
    meta: VideoMeta?,
    ready: PlaybackViewState.Ready?,
    onSelectQuality: (height: Int?, original: Boolean) -> Unit,
    clientTranscodeSetting: @Composable () -> Unit,
    onSelectSource: (VideoFileSummary) -> Unit,
) {
    Column(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 20.dp)
            .verticalScroll(rememberScrollState())
            .padding(bottom = 28.dp),
    ) {
        Text("清晰度", color = Color.White, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(12.dp))
        val selectedRequest = ready?.request
        ModernSelectionRow(
            title = "自动",
            selected = selectedRequest != null && selectedRequest.qualityHeight == null && !selectedRequest.originalQuality,
            onClick = { onSelectQuality(null, false) },
        )
        ModernSelectionRow(
            title = "原画",
            selected = selectedRequest?.originalQuality == true,
            onClick = { onSelectQuality(null, true) },
        )
        meta?.qualityOptions.orEmpty().filterNot { it.original }.forEach { opt ->
            val selected = ready?.request?.qualityHeight == opt.height
            ModernSelectionRow(
                title = opt.label.ifBlank { "${opt.height}P 超清" },
                selected = selected,
                onClick = { onSelectQuality(opt.height, false) },
            )
        }
        clientTranscodeSetting()
        if ((meta?.files?.size ?: 0) > 1) {
            Spacer(Modifier.height(18.dp))
            Text("视频流来源", color = Color.White, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(8.dp))
            meta?.files?.forEach { file ->
                PlaybackSourceRow(file, ready?.request?.file == file.index, onSelectSource)
            }
        }
    }
}

@Composable
private fun PlaybackSourceRow(
    file: VideoFileSummary,
    selected: Boolean,
    onSelectSource: (VideoFileSummary) -> Unit,
) {
    val filename = file.name?.takeIf { it.isNotBlank() }
    val label = file.sourceLabel.takeIf { it.isNotBlank() }
    val detail = listOfNotNull(
        label?.takeIf { filename != null && filename != it },
        file.mediaInfo?.height?.let { "${it}P" },
        file.mediaInfo?.codecName?.takeIf { it.isNotBlank() }?.uppercase(),
        file.mediaInfo?.audioCodec?.takeIf { it.isNotBlank() }?.uppercase(),
    ).joinToString(" · ")
    ModernSelectionRow(
        title = filename ?: label ?: "媒体源 #${file.index}",
        subtitle = detail,
        selected = selected,
        onClick = { onSelectSource(file) },
    )
}

/** Bilibili 风格独立倍速快捷选择面板。 */
@Composable
internal fun SpeedPanelContent(
    currentRate: Float?,
    onSelectSpeed: (Float) -> Unit,
) {
    Column(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 20.dp)
            .padding(bottom = 28.dp),
    ) {
        Text("播放倍速", color = Color.White, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(14.dp))
        LazyVerticalGrid(
            columns = GridCells.Fixed(3),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            items(SPEEDS) { sp ->
                val selected = currentRate == sp
                Surface(
                    onClick = { onSelectSpeed(sp) },
                    shape = RoundedCornerShape(12.dp),
                    color = if (selected) LightBlue else Color(0xFF222831),
                    modifier = Modifier
                        .height(48.dp)
                        .border(
                            1.dp,
                            if (selected) LightBlueStrong else Color.White.copy(alpha = 0.08f),
                            RoundedCornerShape(12.dp),
                        ),
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        Text(
                            "${sp}x",
                            color = if (selected) MaterialTheme.colorScheme.onPrimary else Color.White,
                            style = MaterialTheme.typography.labelLarge,
                            fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal,
                        )
                    }
                }
            }
        }
    }
}

@Composable
internal fun QuickSettingsPanelContent(
    meta: VideoMeta?,
    ready: PlaybackViewState.Ready?,
    subtitles: SubtitlesPayload?,
    subtitleId: String?,
    subtitleOffset: Float,
    subtitleLine: Float,
    subtitleSize: Float,
    subtitleFontOptions: List<SubtitleFontOption> = emptyList(),
    subtitleFontId: String = "",
    subtitleFontLoading: Boolean = false,
    subtitleStylePreset: SubtitleStylePreset = SubtitleStylePreset.CLASSIC,
    subtitleStyleSettings: app.aniplayer.shared.model.SubtitleStyleSettings? = null,
    preferHighFidelity: Boolean = false,
    onSelectSubtitleFont: (String) -> Unit = {},
    onSelectSubtitleStyle: (SubtitleStylePreset) -> Unit = {},
    onChangeSubtitleStyleSettings: (app.aniplayer.shared.model.SubtitleStyleSettings) -> Unit = {},
    onResetSubtitleStyleSettings: () -> Unit = {},
    onTogglePreferHighFidelity: (Boolean) -> Unit = {},
    onSelectSubtitleWithMode: (String?, Boolean?) -> Unit = { id, _ -> },
    aspectMode: VideoAspectMode = VideoAspectMode.FIT,
    onSelectAspectMode: (VideoAspectMode) -> Unit = {},
    onSelectQuality: (Int) -> Unit,
    onSelectSource: (VideoFileSummary) -> Unit,
    onSelectSpeed: (Float) -> Unit,
    onSelectAudio: ((PlaybackAudioOptions, Int?) -> Unit)? = null,
    onSelectSubtitle: (String?) -> Unit,
    onAdjustSubtitle: (Float, Float, Float) -> Unit,
    onSearchSubtitle: () -> Unit,
    onUploadSubtitle: (String, ByteArray) -> Unit,
    onSubtitleImportFailed: () -> Unit = {},
    onOpenDanmaku: () -> Unit = {},
    onOpenAiSubs: (() -> Unit)? = null,
    onOpenHardsub: (() -> Unit)? = null,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var selectedTab by rememberSaveable { mutableIntStateOf(0) }
    val audioOptions = ready?.audioOptions?.takeIf { onSelectAudio != null && it.canSelect }
    val tabs = if (audioOptions == null) listOf("清晰度与画面", "播放倍速", "字幕管理")
        else listOf("清晰度与画面", "播放倍速", "字幕管理", "音轨")
    val visibleTab = selectedTab.takeIf { it in tabs.indices } ?: 0

    Column(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 20.dp)
            .padding(bottom = 28.dp),
    ) {
        Text("播放设置", color = Color.White, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
        ModernSelectionRow(title = "弹幕设置", subtitle = "开启、匹配、显示与字体", selected = false, onClick = onOpenDanmaku)
        Spacer(Modifier.height(8.dp))
        ScrollableTabRow(
            selectedTabIndex = visibleTab,
            edgePadding = 0.dp,
            containerColor = Color.Transparent,
            contentColor = LightBlue,
            divider = { HorizontalDivider(color = Color.White.copy(alpha = 0.1f)) },
            indicator = { tabPositions ->
                TabRowDefaults.SecondaryIndicator(
                    modifier = Modifier.tabIndicatorOffset(tabPositions[visibleTab]),
                    color = LightBlue,
                )
            },
        ) {
            tabs.forEachIndexed { idx, title ->
                Tab(
                    selected = visibleTab == idx,
                    onClick = { selectedTab = idx },
                    text = {
                        Text(
                            title,
                            color = if (visibleTab == idx) LightBlue else Color.White.copy(alpha = 0.7f),
                            fontWeight = if (visibleTab == idx) FontWeight.Bold else FontWeight.Normal,
                        )
                    },
                )
            }
        }

        Spacer(Modifier.height(14.dp))

        when (visibleTab) {
            3 -> audioOptions?.let { options ->
                AudioTrackPanel(options) { index -> onSelectAudio?.invoke(options, index) }
            }
            0 -> {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    Text("画面比例", color = Color.White, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    Spacer(Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        VideoAspectMode.entries.forEach { mode ->
                            ModernToggleChip(mode.label, aspectMode == mode) {
                                onSelectAspectMode(mode)
                            }
                        }
                    }

                    Spacer(Modifier.height(16.dp))
                    Text("画面分辨率", color = Color.White, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                    Spacer(Modifier.height(8.dp))
                    val options = meta?.qualityOptions.orEmpty()
                    options.forEach { opt ->
                        val selected = ready?.request?.qualityHeight == opt.height
                        ModernSelectionRow(
                            title = opt.label.ifBlank { "${opt.height}P 超清" },
                            selected = selected,
                            onClick = { onSelectQuality(opt.height) },
                        )
                    }

                    if ((meta?.files?.size ?: 0) > 1) {
                        Spacer(Modifier.height(18.dp))
                        Text("多媒体视频流来源", color = Color.White, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                        Spacer(Modifier.height(8.dp))
                        meta?.files?.forEach { file ->
                            PlaybackSourceRow(file, ready?.request?.file == file.index, onSelectSource)
                        }
                    }
                }
            }
            1 -> {
                Column {
                    Text("选择播放速率", color = Color.White, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                    Spacer(Modifier.height(12.dp))
                    LazyVerticalGrid(
                        columns = GridCells.Fixed(3),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        items(SPEEDS) { sp ->
                            val selected = ready?.playbackRate == sp
                            Surface(
                                onClick = { onSelectSpeed(sp) },
                                shape = RoundedCornerShape(12.dp),
                                color = if (selected) LightBlue else Color(0xFF222831),
                                modifier = Modifier
                                    .height(48.dp)
                                    .border(
                                        1.dp,
                                        if (selected) LightBlueStrong else Color.White.copy(alpha = 0.08f),
                                        RoundedCornerShape(12.dp),
                                    ),
                            ) {
                                Box(contentAlignment = Alignment.Center) {
                                    Text(
                                        "${sp}x",
                                        color = if (selected) MaterialTheme.colorScheme.onPrimary else Color.White,
                                        style = MaterialTheme.typography.labelLarge,
                                        fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal,
                                    )
                                }
                            }
                        }
                    }
                }
            }
            2 -> {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        AssistChip(
                            onClick = onSearchSubtitle,
                            label = { Text("智能中文字幕搜索", color = LightBlue) },
                            leadingIcon = { Icon(Icons.Default.Refresh, null, tint = LightBlue, modifier = Modifier.size(16.dp)) },
                            colors = AssistChipDefaults.assistChipColors(containerColor = Color(0xFF222831)),
                        )
                        val uploadLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
                            if (uri != null) {
                                scope.launch {
                                    // 已撤销授权/云端 provider 的读取会抛 FileNotFoundException/IOException,
                                    // 不兜底会穿透 rememberCoroutineScope 导致应用崩溃。
                                    val picked = runCatching {
                                        withContext(Dispatchers.IO) {
                                            val res = context.contentResolver
                                            val bytes = res.openInputStream(uri)?.use { it.readBytes() }
                                            val name = res.query(uri, null, null, null, null)?.use { cur ->
                                                val idx = cur.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                                                if (idx >= 0 && cur.moveToFirst()) cur.getString(idx) else "subtitle.ass"
                                            } ?: "subtitle.ass"
                                            bytes?.let { name to it }
                                        }
                                    }.onFailure {
                                        onSubtitleImportFailed()
                                    }.getOrNull()
                                    picked?.let { (name, bytes) -> onUploadSubtitle(name, bytes) }
                                }
                            }
                        }
                        AssistChip(
                            onClick = { uploadLauncher.launch(arrayOf("application/x-subrip", "text/*", "*/*")) },
                            label = { Text("导入外挂字幕") },
                            colors = AssistChipDefaults.assistChipColors(containerColor = Color(0xFF222831)),
                        )
                    }
                    if (onOpenAiSubs != null || onOpenHardsub != null) {
                        Row(
                            modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            onOpenAiSubs?.let { openAi ->
                                AssistChip(
                                    onClick = openAi,
                                    label = { Text("AI 双语字幕", color = LightBlue) },
                                    colors = AssistChipDefaults.assistChipColors(containerColor = Color(0xFF222831)),
                                )
                            }
                            onOpenHardsub?.let { openHard ->
                                AssistChip(
                                    onClick = openHard,
                                    label = { Text("画面文字翻译", color = Color.White) },
                                    colors = AssistChipDefaults.assistChipColors(containerColor = Color(0xFF222831)),
                                )
                            }
                        }
                    }

                    Spacer(Modifier.height(14.dp))
                    ModernSelectionRow(
                        title = "关闭字幕",
                        selected = subtitleId == null,
                        onClick = { onSelectSubtitle(null) },
                    )

                    val isBurningNow = ready?.request?.subtitleId != null
                    subtitles?.subtitles?.forEach { sub ->
                        val isSelected = subtitleId == sub.id
                        val fmt = sub.format?.uppercase()?.takeIf { it.isNotBlank() }
                        val fontHint = if (sub.embeddedFontCount > 0) "含 ${sub.embeddedFontCount} 个内嵌字体" else null
                        val modeHint = when {
                            sub.renderMode == "burn" && !isVttConvertibleSubtitle(sub) -> "图像位图字幕"
                            sub.renderMode == "burn" && isSelected && isBurningNow -> "高保真特效渲染 (libass)"
                            sub.renderMode == "burn" -> "支持高保真特效 / 软挂双模"
                            else -> null
                        }
                        ModernSelectionRow(
                            title = sub.language ?: "中文字幕",
                            subtitle = listOfNotNull(sub.name, fmt, fontHint, modeHint).joinToString(" · "),
                            selected = isSelected,
                            onClick = { onSelectSubtitle(sub.id) },
                        )
                        if (isSelected && sub.renderMode == "burn" && isVttConvertibleSubtitle(sub)) {
                            Row(
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                modifier = Modifier.padding(start = 6.dp, top = 2.dp, bottom = 6.dp),
                            ) {
                                ModernToggleChip("极速软挂 (本机字体)", !isBurningNow) {
                                    onSelectSubtitleWithMode(sub.id, false)
                                }
                                ModernToggleChip("高保真特效 (libass)", isBurningNow) {
                                    onSelectSubtitleWithMode(sub.id, true)
                                }
                            }
                        }
                    }

                    Spacer(Modifier.height(14.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f).padding(end = 8.dp)) {
                            Text("特殊字幕自动高保真", color = Color.White, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                            Text(
                                "开启后，含特效/内嵌字体的 ASS 字幕默认走服务端 libass 渲染",
                                color = Color.White.copy(alpha = 0.6f),
                                style = MaterialTheme.typography.labelSmall,
                            )
                        }
                        Switch(
                            checked = preferHighFidelity,
                            onCheckedChange = onTogglePreferHighFidelity,
                            colors = SwitchDefaults.colors(checkedThumbColor = Color.White, checkedTrackColor = LightBlue),
                        )
                    }

                    val selectedSubItem = subtitles?.subtitles?.firstOrNull { it.id == subtitleId }
                    val selectedIsAi = selectedSubItem?.isAniPlayerAiSubtitle == true
                    if (selectedIsAi) {
                        Spacer(Modifier.height(12.dp))
                        Text(
                            "当前为本项目 AI 生成字幕，样式可在「账户 → 个性化」中自定义；其他外挂与内嵌字幕均按原样式完整渲染。",
                            color = Color.White.copy(alpha = 0.72f),
                            style = MaterialTheme.typography.labelSmall,
                        )
                    }

                    if (subtitleId != null && !isBurningNow) {
                        Spacer(Modifier.height(14.dp))
                        Text("字幕时间同步", color = Color.White, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                        ModernAdjustmentSlider("时间同步微调", subtitleOffset, -5f..5f, "秒") {
                            onAdjustSubtitle(it, subtitleLine, subtitleSize)
                        }
                    }
                }
            }
        }
    }
}

@Composable
internal fun DanmakuPanelContent(
    payload: DanmakuPayload?,
    enabled: Boolean,
    settings: DanmakuSettings,
    fonts: List<DanmakuFontEntry>,
    whiteStroke: Boolean,
    onWhiteStroke: (Boolean) -> Unit,
    onToggle: () -> Unit,
    onSettings: (DanmakuSettings) -> Unit,
    onRefresh: () -> Unit,
    onSelectCandidate: (Long) -> Unit,
) {
    Column(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 20.dp)
            .verticalScroll(rememberScrollState())
            .padding(bottom = 28.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text("弹幕配置", color = Color.White, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                Text(
                    when {
                        payload == null -> "未装载弹幕"
                        payload.state == "ready" -> "共 ${payload.count} 条观众互动弹幕"
                        payload.state == "needs_selection" -> "发现多部作品匹配项，请在下方手动选择"
                        else -> payload.message ?: payload.state
                    },
                    color = Color.White.copy(alpha = 0.65f),
                    style = MaterialTheme.typography.labelSmall,
                )
            }
            Switch(
                checked = enabled,
                onCheckedChange = { onToggle() },
                colors = SwitchDefaults.colors(checkedThumbColor = Color.White, checkedTrackColor = LightBlue),
            )
        }

        if (payload?.state == "needs_selection" && payload.candidates.isNotEmpty()) {
            Spacer(Modifier.height(14.dp))
            Text("匹配番剧版本选择", color = ScoreOrange, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            payload.candidates.forEach { cand ->
                ModernSelectionRow(
                    title = "${cand.animeTitle} · ${cand.episodeTitle}",
                    selected = false,
                    onClick = { onSelectCandidate(cand.episodeId) },
                )
            }
        }

        Spacer(Modifier.height(12.dp))

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            AssistChip(
                onClick = onRefresh,
                label = { Text("重拉匹配并刷新弹幕", color = LightBlue) },
                leadingIcon = { Icon(Icons.Default.Refresh, null, tint = LightBlue, modifier = Modifier.size(16.dp)) },
                colors = AssistChipDefaults.assistChipColors(containerColor = Color(0xFF222831)),
            )
        }

        Spacer(Modifier.height(14.dp))
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f).padding(end = 8.dp)) {
                Text("白色字体描边", color = Color.White, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                Text(
                    "为彩色弹幕加白色轮廓，提升亮色画面下的可读性（本机生效）",
                    color = Color.White.copy(alpha = 0.6f),
                    style = MaterialTheme.typography.labelSmall,
                )
            }
            Switch(
                checked = whiteStroke,
                onCheckedChange = onWhiteStroke,
                colors = SwitchDefaults.colors(checkedThumbColor = Color.White, checkedTrackColor = LightBlue),
            )
        }

        Spacer(Modifier.height(10.dp))

        Text("弹幕显示类型", color = Color.White, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 6.dp)) {
            ModernToggleChip("滚动", settings.showScrolling) { onSettings(settings.copy(showScrolling = !settings.showScrolling)) }
            ModernToggleChip("顶部/底部固定", settings.showFixed) { onSettings(settings.copy(showFixed = !settings.showFixed)) }
            ModernToggleChip("色彩弹幕", settings.showColored) { onSettings(settings.copy(showColored = !settings.showColored)) }
        }

        Spacer(Modifier.height(14.dp))
        Text("弹幕同屏密度", color = Color.White, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 6.dp)) {
            listOf("sparse" to "极简", "normal" to "标准", "more" to "热闹", "dense" to "满屏").forEach { (valKey, text) ->
                ModernToggleChip(text, settings.density == valKey) { onSettings(settings.copy(density = valKey)) }
            }
        }

        Spacer(Modifier.height(10.dp))
        ModernAdjustmentSlider("不透明度", settings.opacity.toFloat(), 0.2f..1f, "%", isPercent = true) {
            onSettings(settings.copy(opacity = it.toDouble()))
        }
        ModernAdjustmentSlider("显示区域占用", settings.displayArea.toFloat(), 0.25f..1f, "%", isPercent = true) {
            onSettings(settings.copy(displayArea = it.toDouble()))
        }
        ModernAdjustmentSlider("弹幕大小", settings.fontScale.toFloat(), 0.6f..1.6f, "%", isPercent = true) {
            onSettings(settings.copy(fontScale = it.toDouble()))
        }
        ModernAdjustmentSlider("飞行速度", settings.speed.toFloat(), 0.5f..2.0f, "x") {
            onSettings(settings.copy(speed = it.toDouble()))
        }

        Spacer(Modifier.height(14.dp))
        Text("弹幕字体（与字幕字体库共用）", color = Color.White, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        val orderedFonts = remember(fonts) {
            fonts.distinctBy { it.id }.sortedWith(
                compareBy<DanmakuFontEntry>({ if (it.source == "uploaded") 0 else 1 }, { it.family.ifBlank { it.name }.lowercase() }),
            )
        }
        LazyRow(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
        ) {
            item(key = "__default__") {
                ModernToggleChip("系统默认", settings.fontId.isBlank()) { onSettings(settings.copy(fontId = "")) }
            }
            items(orderedFonts, key = { it.id }) { font ->
                ModernToggleChip(font.family.ifBlank { font.name }, settings.fontId == font.id) {
                    onSettings(settings.copy(fontId = font.id))
                }
            }
        }
    }
}

@Composable
internal fun WatchPartyPanelContent(
    roomState: WatchRoomViewState,
    busy: Boolean,
    name: String,
    error: String,
    onNameChange: (String) -> Unit,
    onCreate: () -> Unit,
    onLeave: () -> Unit,
    onCloseRoom: () -> Unit,
    libraryItems: List<CatalogItem> = emptyList(),
    currentBangumiId: Int = 0,
    onLoadEpisodes: (suspend (Int) -> EpisodeCatalog)? = null,
    onSwitchAnime: ((bangumiId: Int, episode: Double, file: Int, title: String, roomTitle: String, episodeKind: String) -> Unit)? = null,
) {
    Column(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 20.dp)
            .verticalScroll(rememberScrollState())
            .padding(bottom = 28.dp),
    ) {
        Text("一起看·协同同步观影", color = Color.White, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(12.dp))

        var artReady by remember { mutableStateOf(false) }
        AsyncImage(
            model = ImageRequest.Builder(LocalContext.current)
                .data(artUrl("/static/player-ambient-art.png"))
                .crossfade(true)
                .build(),
            contentDescription = null,
            onSuccess = { artReady = true },
            onError = { artReady = false },
            modifier = Modifier
                .fillMaxWidth()
                .height(if (artReady) 130.dp else 0.dp)
                .clip(RoundedCornerShape(16.dp)),
            contentScale = ContentScale.Crop,
        )

        if (artReady) Spacer(Modifier.height(14.dp))

        val room = roomState.room
        if (room == null) {
            Text(
                "开辟一个实时观影房间，其他手机或网页端只需在「发现」-「一起看」加入，即可毫秒级同步进度、倍速与暂停状态。",
                style = MaterialTheme.typography.bodyMedium,
                color = Color.White.copy(alpha = 0.75f),
                lineHeight = 20.sp,
            )
            Spacer(Modifier.height(16.dp))
            OutlinedTextField(
                value = name,
                onValueChange = onNameChange,
                label = { Text("房间名 (如: 动漫深夜放映室)") },
                singleLine = true,
                enabled = !busy,
                modifier = Modifier.fillMaxWidth().testTag("room-name"),
            )
            if (error.isNotBlank()) {
                Text(error, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 6.dp))
            }
            Spacer(Modifier.height(14.dp))
            Button(
                onClick = onCreate,
                enabled = !busy && name.isNotBlank(),
                colors = ButtonDefaults.buttonColors(containerColor = LightBlue),
                shape = RoundedCornerShape(14.dp),
                modifier = Modifier
                    .fillMaxWidth()
                    .height(48.dp)
                    .testTag("room-create"),
            ) {
                if (busy) CircularProgressIndicator(color = Color.White, modifier = Modifier.size(20.dp), strokeWidth = 2.dp) else Text("创建并开始连线")
            }
        } else {
            val isHost = roomState.role == "host"
            Surface(
                shape = RoundedCornerShape(16.dp),
                color = Color(0xFF222831),
                modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp),
            ) {
                Column(Modifier.padding(16.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(room.name, color = Color.White, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                        Surface(
                            shape = CircleShape,
                            color = LightBlue.copy(alpha = 0.2f),
                        ) {
                            Text(
                                if (isHost) "房主主机" else "跟播成员",
                                color = LightBlue,
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = FontWeight.Bold,
                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                            )
                        }
                    }

                    Spacer(Modifier.height(6.dp))
                    Text(
                        listOfNotNull(room.title.ifBlank { null }, "房主: ${room.hostUsername}", "${roomState.members} 人在线同看").joinToString(" · "),
                        style = MaterialTheme.typography.labelMedium,
                        color = Color.White.copy(alpha = 0.65f),
                    )

                    Spacer(Modifier.height(8.dp))
                    Text(
                        when {
                            roomState.phase == WatchRoomPhase.RECONNECTING -> "连接闪断，正在尝试重新握手..."
                            roomState.phase == WatchRoomPhase.CONNECTING -> "正在建立同步管道..."
                            isHost -> "本机为房主，所有成员将跟随本机的播放/暂停/快进"
                            else -> "跟随房主同频观看中，进度将自动校准"
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = LightBlue,
                    )
                }
            }

            if (roomState.notice.isNotBlank()) {
                Text(roomState.notice, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 4.dp))
            }

            Spacer(Modifier.height(12.dp))
            if (isHost) {
                var switcherOpen by remember { mutableStateOf(false) }
                var searchQuery by remember { mutableStateOf("") }
                var pickedAnime by remember { mutableStateOf<CatalogItem?>(null) }
                var pickedEpisodes by remember { mutableStateOf<List<EpisodeMedia>>(emptyList()) }
                var loadingEpisodes by remember { mutableStateOf(false) }
                var switchError by remember { mutableStateOf("") }
                val switcherScope = rememberCoroutineScope()

                if (onLoadEpisodes != null && onSwitchAnime != null) {
                    if (!switcherOpen) {
                        Button(
                            onClick = { switcherOpen = true },
                            enabled = !busy,
                            colors = ButtonDefaults.buttonColors(containerColor = LightBlue),
                            shape = RoundedCornerShape(14.dp),
                            modifier = Modifier.fillMaxWidth().height(46.dp).testTag("room-switch-anime"),
                        ) {
                            Text("换其他番剧一起看")
                        }
                        Spacer(Modifier.height(10.dp))
                    } else {
                        Surface(
                            shape = RoundedCornerShape(16.dp),
                            color = Color(0xFF1B212A),
                            modifier = Modifier.fillMaxWidth().padding(bottom = 12.dp),
                        ) {
                            Column(Modifier.padding(14.dp)) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Text(
                                        pickedAnime?.displayTitle ?: "选择其他番剧",
                                        color = Color.White,
                                        style = MaterialTheme.typography.titleSmall,
                                        fontWeight = FontWeight.Bold,
                                    )
                                    AssistChip(
                                        onClick = {
                                            if (pickedAnime != null) {
                                                pickedAnime = null
                                                switchError = ""
                                            } else {
                                                switcherOpen = false
                                            }
                                        },
                                        label = { Text(if (pickedAnime != null) "返回列表" else "收起") },
                                    )
                                }
                                Spacer(Modifier.height(8.dp))
                                if (pickedAnime == null) {
                                    OutlinedTextField(
                                        value = searchQuery,
                                        onValueChange = { searchQuery = it },
                                        label = { Text("搜索片库番剧名") },
                                        singleLine = true,
                                        modifier = Modifier.fillMaxWidth(),
                                    )
                                    Spacer(Modifier.height(8.dp))
                                    val filtered = remember(libraryItems, searchQuery) {
                                        val q = searchQuery.trim().lowercase()
                                        libraryItems.filter { item ->
                                            val playable = (item.summary?.landedCount ?: 0) > 0 ||
                                                item.episodeStatuses.any { it.status == "complete" }
                                            playable && (q.isEmpty() ||
                                                item.displayTitle.lowercase().contains(q) ||
                                                item.title.lowercase().contains(q) ||
                                                (item.rawTitle?.lowercase()?.contains(q) == true))
                                        }.take(24)
                                    }
                                    if (filtered.isEmpty()) {
                                        Text("未找到可播放的番剧", color = Color.White.copy(alpha = 0.6f), style = MaterialTheme.typography.bodySmall)
                                    } else {
                                        filtered.forEach { item ->
                                            val isCurrent = item.id == currentBangumiId
                                            Surface(
                                                shape = RoundedCornerShape(10.dp),
                                                color = if (isCurrent) LightBlue.copy(alpha = 0.2f) else Color.White.copy(alpha = 0.05f),
                                                modifier = Modifier
                                                    .fillMaxWidth()
                                                    .padding(vertical = 3.dp)
                                                    .clickable {
                                                        pickedAnime = item
                                                        pickedEpisodes = emptyList()
                                                        switchError = ""
                                                        loadingEpisodes = true
                                                        switcherScope.launch {
                                                            runCatching { onLoadEpisodes(item.id) }
                                                                .onSuccess { cat ->
                                                                    val playable = cat.items.filter { it.playable }
                                                                    pickedEpisodes = playable
                                                                    if (playable.isEmpty()) switchError = "该番剧暂无可直接播放的剧集"
                                                                }
                                                                .onFailure { err -> switchError = err.message ?: "读取剧集失败" }
                                                            loadingEpisodes = false
                                                        }
                                                    },
                                            ) {
                                                Row(
                                                    Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 10.dp),
                                                    horizontalArrangement = Arrangement.SpaceBetween,
                                                    verticalAlignment = Alignment.CenterVertically,
                                                ) {
                                                    Text(
                                                        item.displayTitle,
                                                        color = Color.White,
                                                        style = MaterialTheme.typography.bodyMedium,
                                                        modifier = Modifier.weight(1f),
                                                    )
                                                    val done = item.summary?.landedCount ?: item.episodeStatuses.count { it.status == "complete" }
                                                    Text(
                                                        if (isCurrent) "当前 · ${done}集" else "${done}集",
                                                        color = LightBlue,
                                                        style = MaterialTheme.typography.labelSmall,
                                                    )
                                                }
                                            }
                                        }
                                    }
                                } else {
                                    if (loadingEpisodes) {
                                        CenteredProgress("正在加载可播剧集…")
                                    } else {
                                        LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                            items(pickedEpisodes, key = { "${it.kind}:${it.episode}:${it.file}" }) { ep ->
                                                val epLabel = ep.playbackLabel
                                                AssistChip(
                                                    onClick = {
                                                        val anime = pickedAnime ?: return@AssistChip
                                                        val roomTitle = "${anime.displayTitle.ifBlank { "一起看" }} · $epLabel"
                                                        onSwitchAnime(anime.id, ep.episode, ep.file, anime.displayTitle, roomTitle, ep.kind)
                                                        switcherOpen = false
                                                        pickedAnime = null
                                                    },
                                                    label = { Text(epLabel, color = Color.White) },
                                                    colors = AssistChipDefaults.assistChipColors(containerColor = LightBlue.copy(alpha = 0.22f)),
                                                )
                                            }
                                        }
                                    }
                                }
                                if (switchError.isNotBlank()) {
                                    Text(switchError, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 6.dp))
                                }
                            }
                        }
                    }
                }
                OutlinedButton(
                    onClick = onCloseRoom,
                    enabled = !busy,
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error),
                    shape = RoundedCornerShape(14.dp),
                    modifier = Modifier.fillMaxWidth().height(48.dp).testTag("room-close"),
                ) {
                    Text("结束并解散房间")
                }
            } else {
                OutlinedButton(
                    onClick = onLeave,
                    enabled = !busy,
                    shape = RoundedCornerShape(14.dp),
                    modifier = Modifier.fillMaxWidth().height(48.dp).testTag("room-leave"),
                ) {
                    Text("退出当前房间")
                }
            }
        }
    }
}
