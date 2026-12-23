package app.aniplayer.ui.screens

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.layout.boundsInRoot
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.unit.IntOffset
import kotlin.math.roundToInt
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Logout
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Palette
import androidx.compose.material.icons.filled.Wallpaper
import androidx.compose.material.icons.filled.Forum
import androidx.compose.material.icons.filled.ClosedCaption
import androidx.compose.material.icons.filled.NotificationsNone
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Build
import androidx.compose.material.icons.filled.FolderOpen
import androidx.compose.material.icons.filled.Group
import androidx.compose.material.icons.filled.MailOutline
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.Update
import androidx.compose.material.icons.filled.VideoLibrary
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import app.aniplayer.ui.theme.GlassFilterChip
import app.aniplayer.ui.theme.LightBlueSoft
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.animation.core.tween
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.animateContentSize
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import app.aniplayer.ui.theme.GlassModalBottomSheet as ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.vector.ImageVector
import app.aniplayer.ui.components.SegmentedTabBar
import app.aniplayer.ui.components.SoftIconBadge
import app.aniplayer.ui.components.TonalActionPill
import app.aniplayer.ui.components.cardHairlineBorder
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.coerceAtLeast
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.aniplayer.BuildConfig
import app.aniplayer.platform.AppUpdater
import app.aniplayer.platform.ManualCheckResult
import app.aniplayer.platform.UpdateState
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.AppRelease
import app.aniplayer.shared.model.AuditEvent
import app.aniplayer.shared.model.DanmakuSettings
import app.aniplayer.shared.model.PreferencesPatch
import app.aniplayer.shared.model.User
import app.aniplayer.ui.components.ErrorBanner
import app.aniplayer.ui.theme.*
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.launch


private enum class AccountTab { PROFILE, SETTINGS }

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AccountScreen(client: AniPlayerClient, user: User, updater: AppUpdater, onScanApprove: () -> Unit, onLogout: () -> Unit) {
    val pagePadding = app.aniplayer.ui.theme.LocalAdaptiveLayout.current.pageHorizontalPadding
    val density = LocalDensity.current
    val bottomInsets = WindowInsets.navigationBars.union(WindowInsets.ime).only(WindowInsetsSides.Bottom)
    val insetBottom = with(density) { bottomInsets.getBottom(density).toDp() }
    // 滚动区域避开导航栏与 IME 的并集；已消费的 inset 从 Dock 留白扣除，
    // 保留未弹键盘时的安全区，避免键盘上方重复叠加 Dock 高度。
    val dockRemainder = (LocalDockBottom.current - insetBottom).coerceAtLeast(0.dp)
    var tab by rememberSaveable { mutableStateOf(AccountTab.PROFILE.name) }
    // 旧版本保存过 DANMAKU/DIAGNOSTICS/ABOUT 等已合并的 tab 名, valueOf 会直接抛异常
    val currentTab = AccountTab.entries.firstOrNull { it.name == tab } ?: AccountTab.PROFILE
    Box(Modifier.fillMaxSize().windowInsetsPadding(bottomInsets)) {
        CompositionLocalProvider(LocalDockBottom provides dockRemainder) {
            GlassPage(header = {
                Column(Modifier.statusBarsPadding().padding(horizontal = pagePadding)) {
                    Column(Modifier.padding(top = 10.dp, bottom = 10.dp)) {
                        Text(
                            "我的",
                            style = MaterialTheme.typography.headlineLarge,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            "让每一次观看，都更合心意",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(top = 2.dp),
                        )
                    }
                    SegmentedTabBar(
                        labels = listOf("账户", "设置"),
                        selectedIndex = currentTab.ordinal,
                        onSelect = { tab = AccountTab.entries[it].name },
                        modifier = Modifier.padding(bottom = 10.dp),
                    )
                }
            }) {
                when (currentTab) {
                    AccountTab.PROFILE -> ProfileTab(client, user, onScanApprove, onLogout)
                    AccountTab.SETTINGS -> SettingsTab(client, updater, user)
                }
            }
        }
    }
}

/**
 * 可折叠玻璃设置卡：标题行(点击切换展开/折叠, 展开态箭头旋转) + 折叠时不组合内容
 * (诊断/启动图预览等重内容收起时不加载)。默认折叠。
 */
@Composable
private fun CollapsibleSettingsCard(
    title: String,
    defaultExpanded: Boolean = false,
    onExpandedChange: ((Boolean) -> Unit)? = null,
    content: @Composable androidx.compose.foundation.layout.ColumnScope.() -> Unit,
) {
    var expanded by rememberSaveable { mutableStateOf(defaultExpanded) }
    androidx.compose.runtime.LaunchedEffect(expanded) { onExpandedChange?.invoke(expanded) }
    val chevron by animateFloatAsState(
        targetValue = if (expanded) 180f else 0f,
        animationSpec = tween(200),
        label = "settings-chevron",
    )
    app.aniplayer.ui.theme.GlassCard(modifier = Modifier.fillMaxWidth()) {
        Column {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier
                    .fillMaxWidth()
                    .testTag("settings-group-$title")
                    .heightIn(min = 56.dp)
                    .clickable { expanded = !expanded }
                    .padding(horizontal = 16.dp, vertical = 14.dp),
            ) {
                val (icon, subtitle) = when (title) {
                    "主题外观" -> Icons.Default.Palette to "配色、玻璃材质与界面字体"
                    "启动图" -> Icons.Default.Wallpaper to "主题插画与自定义启动图"
                    "弹幕设置" -> Icons.Default.Forum to "显示、字体、速度与区域"
                    "字幕设置" -> Icons.Default.ClosedCaption to "时间、位置与字号预览"
                    "追番提示词" -> Icons.Default.Tune to "自动追番时的资源偏好"
                    "追番更新提醒" -> Icons.Default.NotificationsNone to "新集通知与后台运行"
                    "关于" -> Icons.Default.Info to "版本、更新与应用信息"
                    "媒体库管理" -> Icons.Default.FolderOpen to "媒体目录扫描与全库重新刮削"
                    "用户与邀请码" -> Icons.Default.Group to "访客浏览、成员与邀请码管理"
                    else -> Icons.Default.Build to "管理员运行诊断"
                }
                SoftIconBadge(
                    icon = icon,
                    size = 40.dp,
                    iconSize = 20.dp,
                    cornerRadius = 12.dp,
                )
                Column(Modifier.weight(1f).padding(start = 12.dp)) {
                    Text(title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    Text(subtitle, style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 2.dp))
                }
                Icon(
                    Icons.Default.KeyboardArrowDown,
                    contentDescription = if (expanded) "收起$title" else "展开$title",
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier
                        .size(20.dp)
                        .graphicsLayer { rotationZ = chevron },
                )
            }
            if (expanded) {
                HorizontalDivider(
                    modifier = Modifier.padding(horizontal = 16.dp),
                    thickness = 0.75.dp,
                    color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.55f),
                )
                Column(
                    Modifier
                        .padding(16.dp)
                        .animateContentSize(tween(200)),
                    content = content,
                )
            }
        }
    }
}

@Composable
private fun SettingsTab(client: AniPlayerClient, updater: AppUpdater, user: User) {
    val adaptive = app.aniplayer.ui.theme.LocalAdaptiveLayout.current
    val pagePadding = adaptive.pageHorizontalPadding
    val context = androidx.compose.ui.platform.LocalContext.current
    // 预热弹幕设置镜像：用户展开「弹幕设置」前就把服务端真值落进本机镜像，
    // 首次展开也能同步显示真值（否则无镜像时首开仍会从默认值闪到设置值）。
    LaunchedEffect(client) {
        runCatching { client.services.preferences() }.onSuccess { payload ->
            val s = payload.preferences.danmakuSettings
            if (s != null) {
                app.aniplayer.platform.PlaybackDisplayPrefs.saveDanmakuMirror(
                    context, s, payload.preferences.danmakuEnabled ?: true,
                )
            }
        }
    }
    // 字幕样式实时预览（横屏+竖屏双画面）：仅在拖动滑条时显示, 浮层不拦截触摸
    // （可透过浮层直接操作滑条）, 松手后停留片刻自动隐藏; 收起卡片立即隐藏。
    var subtitlePreview by remember { mutableStateOf<SubtitlePreviewState?>(null) }
    var hideJob by remember { mutableStateOf<kotlinx.coroutines.Job?>(null) }
    val previewScope = rememberCoroutineScope()
    Box(Modifier.fillMaxSize()) {
        val appearanceGroup: @Composable () -> Unit = {
            SettingsSectionHeading("外观与个性化")
            CollapsibleSettingsCard("主题外观") {
                ThemePaletteCard(context, client, user.isAdmin || user.permissions.contains("settings.manage"))
            }
            CollapsibleSettingsCard("启动图") {
                SplashImageCard(context, client)
            }
            SettingsSectionHeading("追番偏好")
            CollapsibleSettingsCard("追番提示词") {
                FollowRequirementsPrefsCard(context)
            }
            CollapsibleSettingsCard("追番更新提醒") {
                NotificationPrefsCard(context, client)
            }
        }
        val playbackAndAdminGroup: @Composable () -> Unit = {
            SettingsSectionHeading("播放与追番")
            CollapsibleSettingsCard("弹幕设置") {
                DanmakuPrefsCard(client)
            }
            CollapsibleSettingsCard(
                "字幕设置",
                onExpandedChange = { expanded ->
                    if (!expanded) {
                        hideJob?.cancel()
                        subtitlePreview = null
                    }
                },
            ) {
                SubtitlePrefsCard(
                    context = context,
                    client = client,
                    scope = previewScope,
                    onPreview = { st ->
                        hideJob?.cancel()
                        subtitlePreview = st
                    },
                    onDragEnd = {
                        hideJob = previewScope.launch {
                            kotlinx.coroutines.delay(900)
                            subtitlePreview = null
                        }
                    },
                )
            }
            SettingsSectionHeading("应用信息")
            CollapsibleSettingsCard("关于") {
                AboutSection(client, updater)
            }
            if (user.isAdmin || user.permissions.contains("settings.manage")) {
                SettingsSectionHeading("系统管理")
                CollapsibleSettingsCard("媒体库管理") {
                    MediaRootsAdminSection(client)
                }
                if (user.isAdmin || user.permissions.contains("users.manage")) {
                    CollapsibleSettingsCard("用户与邀请码") {
                        UsersAndInvitesAdminSection(client, user.id)
                    }
                }
                CollapsibleSettingsCard("诊断") {
                    DiagnosticsSection(client)
                }
            }
        }
        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(start = pagePadding, end = pagePadding, top = LocalGlassTop.current),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (adaptive.twoPaneAccount) {
                Row(
                    modifier = Modifier.fillMaxWidth().testTag("settings-two-pane"),
                    horizontalArrangement = Arrangement.spacedBy(adaptive.cardSpacing),
                    verticalAlignment = Alignment.Top,
                ) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        appearanceGroup()
                    }
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        playbackAndAdminGroup()
                    }
                }
            } else {
                appearanceGroup()
                playbackAndAdminGroup()
            }
            Spacer(Modifier.height(app.aniplayer.ui.theme.LocalDockBottom.current + 16.dp))
        }
        // 字幕预览浮层：固定在页面顶部（玻璃头部之下）, 不注册任何指针处理,
        // 触摸穿透到下层滑条, 边拖边看。仅拖动时显示, 松手后短暂停留。
        subtitlePreview?.let { st ->
            SubtitleStylePreviewOverlay(
                sizePercent = st.sizePercent,
                linePercent = st.linePercent,
                settings = st.settings,
                modifier = Modifier
                    .align(Alignment.TopCenter)
                    .statusBarsPadding()
                    .padding(top = LocalGlassTop.current + 6.dp, start = 20.dp, end = 20.dp),
            )
        }
    }
}

@Composable
private fun SettingsSectionHeading(title: String) {
    Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold,
        color = MaterialTheme.colorScheme.onSurface, modifier = Modifier.padding(top = 12.dp, bottom = 2.dp))
}

@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
private fun ThemePaletteCard(
    context: android.content.Context,
    client: app.aniplayer.shared.AniPlayerClient,
    isAdmin: Boolean,
) {
    val scope = rememberCoroutineScope()
    val current = app.aniplayer.ui.theme.ThemeState.palette
    val custom = remember(current) { app.aniplayer.ui.theme.ThemeState.loadCustom(context) }
    val specs = buildList {
        addAll(app.aniplayer.ui.theme.ThemePalette.entries.map { it.spec })
        custom?.let { add(it) }
    }
    var splashPromptSpec by remember { mutableStateOf<app.aniplayer.ui.theme.ThemePaletteSpec?>(null) }
    val dismissedSplashPrompts = remember { mutableStateListOf<String>() }
    Text(
        "选择应用的主题色，全局即时生效并记住选择。",
        style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
    Spacer(Modifier.height(10.dp))
    androidx.compose.foundation.layout.FlowRow(
        horizontalArrangement = Arrangement.spacedBy(14.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
        maxItemsInEachRow = 3,
        modifier = Modifier.fillMaxWidth(),
    ) {
        specs.forEach { spec ->
            val selected = spec == current
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                modifier = Modifier
                    .clip(RoundedCornerShape(12.dp))
                    .clickable {
                        val preset = app.aniplayer.ui.theme.ThemePalette.entries.firstOrNull { it.spec == spec }
                        if (preset != null) {
                            app.aniplayer.ui.theme.ThemeState.select(preset, context)
                        } else {
                            app.aniplayer.ui.theme.ThemeState.applyCustom(
                                spec, context, splashKey = app.aniplayer.ui.theme.ThemeState.customSplashKey.ifBlank { null },
                            )
                        }
                        // 主题启动图联动：有自定义且激活中 → 询问；否则按需下载（进度见启动图卡）。
                        val key = app.aniplayer.ui.theme.ThemeState.paletteKey
                        if (key.isNotEmpty()) {
                            if (app.aniplayer.platform.SplashImageStore.isCustomActive(context) &&
                                app.aniplayer.platform.SplashImageStore.hasCustom(context) &&
                                key !in dismissedSplashPrompts
                            ) {
                                splashPromptSpec = spec
                            } else if (!app.aniplayer.platform.SplashImageStore.hasTheme(context, key)) {
                                app.aniplayer.platform.SplashThemeSync.download(context, client.baseUrl, key)
                            }
                        }
                    }
                    .padding(horizontal = 6.dp, vertical = 4.dp),
            ) {
                androidx.compose.foundation.layout.Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .size(44.dp)
                        .clip(androidx.compose.foundation.shape.CircleShape)
                        .background(spec.primary)
                        .border(
                            width = if (selected) 2.5.dp else 1.dp,
                            color = if (selected) MaterialTheme.colorScheme.onSurface
                            else MaterialTheme.colorScheme.outline,
                            shape = androidx.compose.foundation.shape.CircleShape,
                        ),
                ) {
                    if (selected) {
                        Icon(
                            Icons.Default.Check,
                            contentDescription = "已选择",
                            tint = spec.onPrimary,
                            modifier = Modifier.size(20.dp),
                        )
                    }
                }
                Text(
                    spec.name,
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal,
                    color = if (selected) MaterialTheme.colorScheme.secondary else MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(top = 4.dp),
                )
            }
        }
    }
    Spacer(Modifier.height(14.dp))
    // 液态玻璃：材质开关, 与任意调色板叠加。整行做成主色浅底的功能卡——
    // 关闭态也要显眼（此前灰色小开关毫无存在感, 用户发现不了这个功能）。
    val glassOn = app.aniplayer.ui.theme.ThemeState.liquidGlass
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(app.aniplayer.ui.theme.LightBlueSoft)
            .border(1.dp, app.aniplayer.ui.theme.LightBlue.copy(alpha = 0.35f), RoundedCornerShape(14.dp))
            .clickable { app.aniplayer.ui.theme.ThemeState.setLiquidGlass(!glassOn, context) }
            .padding(horizontal = 14.dp, vertical = 12.dp),
    ) {
        Icon(
            androidx.compose.material.icons.Icons.Filled.AutoAwesome,
            contentDescription = null,
            tint = MaterialTheme.colorScheme.secondary,
            modifier = Modifier.size(22.dp),
        )
        Column(Modifier.weight(1f).padding(start = 12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("液态玻璃", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold)
                Text(
                    if (glassOn) "已开启" else "未开启",
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.Bold,
                    color = if (glassOn) MaterialTheme.colorScheme.secondary else MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier
                        .clip(RoundedCornerShape(6.dp))
                        .background(
                            if (glassOn) MaterialTheme.colorScheme.primary.copy(alpha = 0.14f)
                            else MaterialTheme.colorScheme.surfaceVariant,
                        )
                        .padding(horizontal = 6.dp, vertical = 2.dp),
                )
            }
            Text(
                if (glassOn) "导航与操作层通透呈现，内容清晰易读" else "点击体验 Apple 风格玻璃质感，可随时关闭",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(top = 2.dp),
            )
        }
        androidx.compose.material3.Switch(
            checked = glassOn,
            onCheckedChange = { app.aniplayer.ui.theme.ThemeState.setLiquidGlass(it, context) },
            colors = androidx.compose.material3.SwitchDefaults.colors(
                uncheckedThumbColor = Color.White,
                uncheckedTrackColor = app.aniplayer.ui.theme.LightBlue.copy(alpha = 0.35f),
                uncheckedBorderColor = app.aniplayer.ui.theme.LightBlue.copy(alpha = 0.6f),
            ),
        )
    }
        Spacer(Modifier.height(14.dp))
        UiFontSection(client, scope, isAdmin)
        Spacer(Modifier.height(14.dp))
        app.aniplayer.ui.components.LayoutModeSelectorSection(context)
    splashPromptSpec?.let { promptSpec ->
        val promptKey = app.aniplayer.ui.theme.ThemePalette.entries.firstOrNull { it.spec.name == promptSpec.name }?.name?.lowercase().orEmpty()
        app.aniplayer.ui.theme.GlassAlertDialog(
            onDismissRequest = {
                dismissedSplashPrompts.add(promptKey)
                splashPromptSpec = null
            },
            shape = if (app.aniplayer.ui.theme.ThemeState.liquidGlass) RoundedCornerShape(24.dp) else androidx.compose.material3.AlertDialogDefaults.shape,
            containerColor = if (app.aniplayer.ui.theme.ThemeState.liquidGlass) Color.Transparent else androidx.compose.material3.AlertDialogDefaults.containerColor,
            title = { Text("主题启动图") },
            text = {
                Text("已切换到「${promptSpec.name}」主题。是否将该主题的新版启动图应用为启动图？你的自定义启动图会保留，可随时在启动图设置中恢复。")
            },
            confirmButton = {
                androidx.compose.material3.TextButton(colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary), onClick = {
                    app.aniplayer.platform.SplashImageStore.setCustomActive(context, false)
                    if (promptKey.isNotEmpty()) {
                        app.aniplayer.platform.SplashThemeSync.download(context, client.baseUrl, promptKey)
                    }
                    splashPromptSpec = null
                }) { Text("应用主题启动图") }
            },
            dismissButton = {
                androidx.compose.material3.TextButton(colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary), onClick = {
                    dismissedSplashPrompts.add(promptKey)
                    splashPromptSpec = null
                }) { Text("保留自定义") }
            },
        )
    }
}

@Composable
private fun AboutSection(client: AniPlayerClient, updater: AppUpdater) {
    val scope = rememberCoroutineScope()
    var checking by remember { mutableStateOf(false) }
    var checkMessage by remember { mutableStateOf("") }
    var logOpen by remember { mutableStateOf(false) }
    val updateState by updater.state.collectAsStateWithLifecycle()

    Column {
        Spacer(Modifier.height(8.dp))
        // 版本信息卡
        app.aniplayer.ui.theme.GlassCard(modifier = Modifier.fillMaxWidth()) {
            Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Default.Star, null, tint = MaterialTheme.colorScheme.secondary, modifier = Modifier.size(24.dp))
                Column(Modifier.weight(1f).padding(start = 12.dp)) {
                    Text("AniPlayer", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    Text(
                        "当前版本 ${BuildConfig.VERSION_NAME}",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
        Spacer(Modifier.height(10.dp))
        // 检查更新入口
        app.aniplayer.ui.theme.GlassCard(
            modifier = Modifier.fillMaxWidth().clickable(enabled = !checking) {
                checking = true
                checkMessage = ""
                scope.launch {
                    checkMessage = when (val result = updater.manualCheck(BuildConfig.VERSION_NAME)) {
                        is ManualCheckResult.UpToDate -> "当前已是最新版本"
                        is ManualCheckResult.Ready -> ""
                        is ManualCheckResult.Error -> result.message
                    }
                    checking = false
                }
            },
        ) {
            Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Default.Update, null, tint = MaterialTheme.colorScheme.secondary, modifier = Modifier.size(24.dp))
                Column(Modifier.weight(1f).padding(start = 12.dp)) {
                    Text("检查更新", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    Text(
                        if (checking) "正在检查…" else "自动检查在每次登录后进行",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                if (checking) {
                    CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
                }
            }
        }
        checkMessage.let { message ->
            if (message.isNotBlank()) {
                Text(
                    message,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(horizontal = 4.dp, vertical = 8.dp),
                )
            }
        }
        // 已就绪的新版本（自动检查弹过弹窗、「以后再说」之后也可在这里安装）
        val ready = updateState as? UpdateState.ReadyToInstall
        if (ready != null) {
            app.aniplayer.ui.theme.GlassCard(modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp)) {
                    Text(
                        "新版本 ${ready.version} 已就绪",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold,
                        color = MaterialTheme.colorScheme.secondary,
                    )
                    if (ready.notes.isNotBlank()) {
                        Text(
                            ready.notes,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(top = 4.dp),
                        )
                    }
                    Button(
                        onClick = { updater.tryInstallCurrent() },
                        modifier = Modifier.fillMaxWidth().padding(top = 10.dp),
                    ) { Text("立即安装") }
                }
            }
            Spacer(Modifier.height(10.dp))
        }
        // 更新日志入口
        app.aniplayer.ui.theme.GlassCard(modifier = Modifier.fillMaxWidth().clickable { logOpen = true }) {
            Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Default.History, null, tint = MaterialTheme.colorScheme.secondary, modifier = Modifier.size(24.dp))
                Column(Modifier.weight(1f).padding(start = 12.dp)) {
                    Text("更新日志", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    Text(
                        "查看各版本的具体更新内容",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
        Spacer(Modifier.navigationBarsPadding().height(12.dp))
    }

    if (logOpen) {
        UpdateLogSheet(client = client, onDismiss = { logOpen = false })
    }
}

/** 更新日志：列出版本通道里全部安装包及其更新内容（服务端 app-releases 侧车 md）。 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun UpdateLogSheet(client: AniPlayerClient, onDismiss: () -> Unit) {
    var releases by remember { mutableStateOf<List<AppRelease>?>(null) }
    var error by remember { mutableStateOf("") }
    LaunchedEffect(Unit) {
        runCatching { client.services.appLatest() }
            .onSuccess { releases = it.releases }
            .onFailure { error = it.message ?: "无法获取更新日志" }
    }
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = if (app.aniplayer.ui.theme.ThemeState.liquidGlass) Color.Transparent else MaterialTheme.colorScheme.surfaceContainerLow,
    ) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp).padding(bottom = 24.dp)) {
            Text("更新日志", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(8.dp))
            when {
                releases == null && error.isBlank() -> {
                    Row(
                        Modifier.fillMaxWidth().padding(vertical = 20.dp),
                        horizontalArrangement = Arrangement.Center,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        CircularProgressIndicator(modifier = Modifier.size(20.dp), strokeWidth = 2.dp)
                        Text(
                            "正在读取…",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(start = 10.dp),
                        )
                    }
                }
                error.isNotBlank() -> Text(
                    error,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.padding(vertical = 16.dp),
                )
                releases?.isEmpty() == true -> Text(
                    "暂无版本记录",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(vertical = 16.dp),
                )
                else -> LazyColumn(
                    modifier = Modifier.heightIn(max = 480.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                    contentPadding = PaddingValues(vertical = 8.dp),
                ) {
                    items(releases.orEmpty(), key = { it.file }) { release ->
                        Column {
                            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Text(
                                    "v${release.version}",
                                    style = MaterialTheme.typography.titleSmall,
                                    fontWeight = FontWeight.Bold,
                                    color = MaterialTheme.colorScheme.secondary,
                                )
                                if (release.variant == "debug") {
                                    Surface(shape = RoundedCornerShape(50), color = MaterialTheme.colorScheme.surfaceVariant) {
                                        Text(
                                            "Debug",
                                            style = MaterialTheme.typography.labelSmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                        )
                                    }
                                }
                            }
                            Text(
                                release.notes.ifBlank { "暂无更新内容记录" },
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(top = 2.dp),
                            )
                        }
                        if (release != releases.orEmpty().last()) {
                            HorizontalDivider(
                                color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.4f),
                                thickness = 0.5.dp,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ProfileTab(client: AniPlayerClient, user: User, onScanApprove: () -> Unit, onLogout: () -> Unit) {
    val pagePadding = app.aniplayer.ui.theme.LocalAdaptiveLayout.current.pageHorizontalPadding
    // 片库统计条（自片库页迁来）：追番中 / 更新中 / 已落盘集数，取自全库。
    val libraryItems = (client.libraryStore.state.collectAsStateWithLifecycle().value
        as? app.aniplayer.shared.store.LibraryViewState.Content)?.items.orEmpty()
    LazyColumn(
        verticalArrangement = Arrangement.spacedBy(12.dp),
        contentPadding = PaddingValues(start = pagePadding, end = pagePadding, top = 8.dp + LocalGlassTop.current, bottom = 8.dp + app.aniplayer.ui.theme.LocalDockBottom.current),
    ) {
        item {
            // 素材：profile_banner.jpg（用户提供的插画, 打包进 APK 离线可用）——我的页横幅。
            val bannerShape = RoundedCornerShape(20.dp)
            val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
            Box(
                Modifier
                    .fillMaxWidth()
                    // 沿用账户插画，浅横幅裁切为统计与账户信息留下首屏空间
                    .aspectRatio(2.45f)
                    .shadow(if (dark) 0.dp else 4.dp, bannerShape, clip = false)
                    .clip(bannerShape)
                    .border(0.75.dp, MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.6f), bannerShape),
            ) {
                Image(
                    painter = painterResource(app.aniplayer.R.drawable.profile_banner),
                    contentDescription = null,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.fillMaxSize(),
                )
            }
        }
        if (libraryItems.isNotEmpty()) {
            item { LibraryStatsStrip(libraryItems) }
        }
        item {
            val scheme = MaterialTheme.colorScheme
            val compactLayout = app.aniplayer.ui.theme.LocalAdaptiveLayout.current.widthDp < 360 ||
                LocalDensity.current.fontScale > 1.15f ||
                ThemeState.uiFontScale > 1.15f
            app.aniplayer.ui.theme.GlassCard(modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                        Box(
                            modifier = Modifier
                                .size(54.dp)
                                .clip(RoundedCornerShape(16.dp))
                                .background(
                                    Brush.linearGradient(
                                        listOf(scheme.primary, scheme.primaryContainer),
                                    ),
                                )
                                .border(1.dp, scheme.primary.copy(alpha = 0.45f), RoundedCornerShape(16.dp)),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                user.username.take(1).uppercase(),
                                color = scheme.onPrimary,
                                style = MaterialTheme.typography.titleLarge,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                        Column(Modifier.weight(1f).padding(start = 12.dp)) {
                            Text(user.username, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                            Text(
                                if (user.isAdmin) "管理员 · ${user.permissions.size} 项权限" else "普通用户 · ${user.permissions.size} 项权限",
                                style = MaterialTheme.typography.labelMedium,
                                color = scheme.onSurfaceVariant,
                                modifier = Modifier.padding(top = 2.dp),
                            )
                        }
                        if (!compactLayout) {
                            TonalActionPill(
                                label = "退出登录",
                                onClick = onLogout,
                                leadingIcon = Icons.AutoMirrored.Filled.Logout,
                            )
                        }
                    }
                    if (compactLayout) {
                        TonalActionPill(
                            label = "退出登录",
                            onClick = onLogout,
                            leadingIcon = Icons.AutoMirrored.Filled.Logout,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                }
            }
        }
        item {
            Text("账号绑定", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold,
                modifier = Modifier.padding(top = 6.dp))
        }
        item { BangumiAccountCard(client, user) }
        item { EmailBindingCard(client) }
        item {
            app.aniplayer.ui.theme.GlassCard(modifier = Modifier.fillMaxWidth()) {
                Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                    SoftIconBadge(
                        icon = Icons.Default.QrCodeScanner,
                        size = 42.dp,
                        iconSize = 21.dp,
                        cornerRadius = 13.dp,
                    )
                    Column(Modifier.weight(1f).padding(start = 12.dp, end = 8.dp)) {
                        Text("扫码授权其他设备", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                        Text(
                            "扫描登录页二维码，为其他设备授权登录。",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(top = 2.dp),
                        )
                    }
                    TonalActionPill(label = "去扫码", onClick = onScanApprove, emphasized = true)
                }
            }
        }
        item {
            app.aniplayer.ui.theme.GlassCard(modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp)) {
                    Text("当前权限", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    androidx.compose.foundation.layout.FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                        modifier = Modifier.padding(top = 10.dp).fillMaxWidth(),
                    ) {
                        user.permissions.take(8).forEach { permission ->
                            Surface(
                                shape = RoundedCornerShape(10.dp),
                                color = MaterialTheme.colorScheme.secondaryContainer.copy(alpha = 0.8f),
                                border = cardHairlineBorder(0.45f),
                            ) {
                                Text(
                                    permission,
                                    style = MaterialTheme.typography.labelSmall,
                                    fontWeight = FontWeight.Medium,
                                    color = MaterialTheme.colorScheme.secondary,
                                    modifier = Modifier.padding(horizontal = 9.dp, vertical = 5.dp),
                                )
                            }
                        }
                    }
                    if (user.permissions.size > 8) {
                        Text(
                            "…共 ${user.permissions.size} 项",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(top = 6.dp),
                        )
                    }
                }
            }
        }
        item { Spacer(Modifier.navigationBarsPadding().height(4.dp)) }
    }
}

@Composable
private fun DanmakuPrefsCard(client: AniPlayerClient) {
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val context = androidx.compose.ui.platform.LocalContext.current
    val mirror = app.aniplayer.platform.PlaybackDisplayPrefs
    // 折叠卡内容离开组合即丢 remember 状态：初值必须同步取本机镜像（上次加载/保存的
    // 服务端真值），否则每次展开都从默认值起步、等网络回填后跳变（闪 100% 的根因）。
    var enabled by rememberSaveable { mutableStateOf(mirror.danmakuEnabledMirror(context) ?: true) }
    var songBadgeEnabled by rememberSaveable { mutableStateOf(true) }
    var settings by remember { mutableStateOf(mirror.danmakuMirror(context) ?: DanmakuSettings()) }
    var loaded by rememberSaveable { mutableStateOf(false) }
    var message by remember { mutableStateOf("") }
    var whiteStroke by remember { mutableStateOf(app.aniplayer.platform.PlaybackDisplayPrefs.danmakuWhiteStroke(context)) }
    LaunchedEffect(Unit) {
        if (loaded) return@LaunchedEffect
        runCatching { client.services.preferences() }.onSuccess { payload ->
            payload.preferences.danmakuEnabled?.let { enabled = it }
            payload.preferences.songBadgeEnabled?.let { songBadgeEnabled = it }
            payload.preferences.danmakuSettings?.let {
                settings = it
                mirror.saveDanmakuMirror(context, it, payload.preferences.danmakuEnabled ?: enabled)
            }
            loaded = true
        }
    }
    fun persist(next: DanmakuSettings) {
        settings = next
        mirror.saveDanmakuMirror(context, next, enabled)
        scope.launch {
            runCatching { client.services.patchPreferences(PreferencesPatch(danmakuEnabled = enabled, danmakuSettings = next)) }
                .onSuccess { message = "已保存" }
        }
    }
    Column {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.fillMaxWidth().padding(top = 8.dp)) {
            Text("弹幕默认开启", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            androidx.compose.material3.Switch(checked = enabled, onCheckedChange = {
                enabled = it
                mirror.saveDanmakuMirror(context, settings, it)
                scope.launch {
                    runCatching { client.services.patchPreferences(PreferencesPatch(danmakuEnabled = it)) }
                }
            })
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
            GlassFilterChip(selected = settings.showScrolling, onClick = { persist(settings.copy(showScrolling = !settings.showScrolling)) }, label = { Text("滚动") })
            GlassFilterChip(selected = settings.showFixed, onClick = { persist(settings.copy(showFixed = !settings.showFixed)) }, label = { Text("固定") })
            GlassFilterChip(selected = settings.showColored, onClick = { persist(settings.copy(showColored = !settings.showColored)) }, label = { Text("彩色") })
        }
        PrefSlider("不透明度", settings.opacity.toFloat(), 0.2f..1f) { persist(settings.copy(opacity = it.toDouble())) }
        PrefSlider("显示区域", settings.displayArea.toFloat(), 0.25f..1f) { persist(settings.copy(displayArea = it.toDouble())) }
        PrefSlider("字号", settings.fontScale.toFloat(), 0.6f..1.6f) { persist(settings.copy(fontScale = it.toDouble())) }
        PrefSlider("速度", settings.speed.toFloat(), 0.5f..2f) { persist(settings.copy(speed = it.toDouble())) }
        // 白色字体描边: 本机显示偏好（后端 danmaku_settings 为严格模型, 不做服务端同步）
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth().padding(top = 10.dp)) {
            Column(Modifier.weight(1f)) {
                Text("白色字体描边", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                Text(
                    "为弹幕加白色轮廓, 提升亮色画面下的可读性（仅本机生效）",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            androidx.compose.material3.Switch(
                checked = whiteStroke,
                onCheckedChange = {
                    whiteStroke = it
                    app.aniplayer.platform.PlaybackDisplayPrefs.saveDanmakuWhiteStroke(context, it)
                },
            )
        }
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth().padding(top = 10.dp)) {
            Column(Modifier.weight(1f)) {
                Text("播放时显示识曲词条", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                Text(
                    "遇到 OP / ED / 插入曲时在右上角弹幕上层弹出液态玻璃词条与网易云直达链接",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            androidx.compose.material3.Switch(
                checked = songBadgeEnabled,
                onCheckedChange = { next ->
                    songBadgeEnabled = next
                    scope.launch {
                        runCatching { client.services.patchPreferences(PreferencesPatch(songBadgeEnabled = next)) }
                            .onSuccess { message = "已保存" }
                    }
                },
            )
        }
        if (message.isNotBlank()) {
            Text(message, color = MaterialTheme.colorScheme.secondary, style = MaterialTheme.typography.labelMedium, modifier = Modifier.padding(top = 6.dp))
        }
    }
}

/** 字幕预览浮层状态：字号% / 垂直位置% / 完整样式参数。 */
private data class SubtitlePreviewState(
    val sizePercent: Int,
    val linePercent: Int,
    val settings: app.aniplayer.shared.model.SubtitleStyleSettings,
)

/** 字幕设置卡：字号/垂直位置/时间偏移 + 完整颜色/透明/字重/描边/底框自由定制，本机持久化并随账号跨端同步。 */
@Composable
private fun SubtitlePrefsCard(
    context: android.content.Context,
    client: app.aniplayer.shared.AniPlayerClient,
    scope: kotlinx.coroutines.CoroutineScope,
    onPreview: (SubtitlePreviewState) -> Unit = {},
    onDragEnd: () -> Unit = {},
) {
    var offset by remember { mutableFloatStateOf(app.aniplayer.platform.PlaybackDisplayPrefs.subtitleOffset(context)) }
    var style by remember { mutableStateOf(app.aniplayer.platform.PlaybackDisplayPrefs.subtitleStyleSettings(context)) }
    var serverFonts by remember { mutableStateOf<List<app.aniplayer.shared.model.DanmakuFontEntry>>(emptyList()) }
    var syncJob by remember { mutableStateOf<kotlinx.coroutines.Job?>(null) }

    LaunchedEffect(Unit) {
        runCatching { client.services.danmakuFonts().fonts }
            .getOrNull()
            ?.let { serverFonts = it }
        runCatching { client.services.preferences().preferences.subtitleStyle }
            .getOrNull()
            ?.let { remote ->
                val normalized = app.aniplayer.subtitle.normalizeSubtitleStyleSettings(remote)
                style = normalized
                app.aniplayer.platform.PlaybackDisplayPrefs.saveSubtitleStyleSettings(context, normalized)
                app.aniplayer.platform.PlaybackDisplayPrefs.saveSubtitleFontId(context, normalized.fontId)
            }
    }

    val subtitleFontState = app.aniplayer.ui.playback.rememberPlayerSubtitleFontState(
        client = client,
        context = context,
        selectedFontId = style.fontId,
        serverFonts = serverFonts,
    )

    fun persist(next: app.aniplayer.shared.model.SubtitleStyleSettings, previewNow: Boolean = true) {
        val normalized = app.aniplayer.subtitle.normalizeSubtitleStyleSettings(next)
        style = normalized
        app.aniplayer.platform.PlaybackDisplayPrefs.saveSubtitleDisplay(
            context, offset, normalized.linePercent.toFloat(), normalized.sizePercent.toFloat(),
        )
        app.aniplayer.platform.PlaybackDisplayPrefs.saveSubtitleStyleSettings(context, normalized)
        app.aniplayer.platform.PlaybackDisplayPrefs.saveSubtitleFontId(context, normalized.fontId)
        if (previewNow) {
            onPreview(SubtitlePreviewState(normalized.sizePercent.roundToInt(), normalized.linePercent.roundToInt(), normalized))
            onDragEnd()
        }
        syncJob?.cancel()
        syncJob = scope.launch {
            kotlinx.coroutines.delay(500)
            runCatching {
                client.services.patchPreferences(
                    app.aniplayer.shared.model.PreferencesPatch(subtitleStyle = normalized),
                )
            }
        }
    }

    Column {
        app.aniplayer.ui.components.SubtitleStyleCustomizerContent(
            settings = style,
            onChange = { persist(it) },
            onReset = {
                offset = 0f
                persist(app.aniplayer.shared.model.SubtitleStyleSettings())
            },
            darkSurface = false,
            initiallyExpanded = false,
            typeface = subtitleFontState.typeface,
            fontOptions = subtitleFontState.options,
            selectedFontId = style.fontId,
            fontLoading = subtitleFontState.loading,
            onSelectFont = { fontId -> persist(style.copy(fontId = fontId)) },
        )
        SubtitleSlider(
            "字号比例", style.sizePercent.toFloat(), 55f..200f, "%",
            onLive = { nextSize ->
                val live = style.copy(sizePercent = nextSize.toDouble())
                style = live
                onPreview(SubtitlePreviewState(nextSize.roundToInt(), live.linePercent.roundToInt(), live))
            },
        ) { nextSize ->
            persist(style.copy(sizePercent = nextSize.toDouble()), previewNow = true)
        }
        SubtitleSlider(
            "垂直位置", style.linePercent.toFloat(), 10f..95f, "%",
            onLive = { nextLine ->
                val live = style.copy(linePercent = nextLine.toDouble())
                style = live
                onPreview(SubtitlePreviewState(live.sizePercent.roundToInt(), nextLine.roundToInt(), live))
            },
        ) { nextLine ->
            persist(style.copy(linePercent = nextLine.toDouble()), previewNow = true)
        }
        Column(Modifier.padding(top = 8.dp)) {
            Text("时间同步微调  ${"%.1f".format(offset)} 秒", style = MaterialTheme.typography.labelMedium)
            Slider(
                value = offset,
                onValueChange = { offset = it },
                onValueChangeFinished = {
                    app.aniplayer.platform.PlaybackDisplayPrefs.saveSubtitleDisplay(
                        context, offset, style.linePercent.toFloat(), style.sizePercent.toFloat(),
                    )
                },
                valueRange = -5f..5f,
            )
        }
        Text(
            "仅对本项目 AI 生成的字幕生效，其他外挂与内嵌字幕均按原样式完整渲染；预览与播放器 1:1 一致并自动随账号同步。",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(top = 6.dp),
        )
    }
}

@Composable
private fun SubtitleSlider(
    label: String,
    value: Float,
    range: ClosedFloatingPointRange<Float>,
    unit: String,
    onLive: (Float) -> Unit = {},
    onCommit: (Float) -> Unit,
) {
    var draft by remember(value) { mutableFloatStateOf(value) }
    Column(Modifier.padding(top = 8.dp)) {
        // 字幕的字号/位置本身已是百分数值(55..180/10..95), 不再乘 100
        Text("$label  ${draft.toInt()}$unit", style = MaterialTheme.typography.labelMedium)
        Slider(
            value = draft,
            onValueChange = { draft = it; onLive(it) },
            onValueChangeFinished = { onCommit(draft) },
            valueRange = range,
        )
    }
}

/** 字幕样式实时预览浮层：横屏 + 竖屏 两个 16:9 视频画面, 还原播放器真实渲染 —
 *  文字尺寸 = 0.0533×画面高(media3 SubtitleView 默认) , 短评框宽 = 字号%×画面宽(cue size),
 *  垂直位置% = 字幕块中心在画面中的纵向占比。浮层不注册任何指针处理, 触摸穿透。 */
@Composable
private fun SubtitleStylePreviewOverlay(
    sizePercent: Int,
    linePercent: Int,
    settings: app.aniplayer.shared.model.SubtitleStyleSettings,
    modifier: Modifier = Modifier,
) {
    Box(
        modifier
            .fillMaxWidth()
            .background(Color(0xE6141417), RoundedCornerShape(16.dp))
            .padding(horizontal = 14.dp, vertical = 10.dp),
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            SubtitlePreviewFrame(
                landscape = true,
                sizePercent = sizePercent,
                linePercent = linePercent,
                settings = settings,
                label = "横屏播放",
                modifier = Modifier.weight(1.6f),
            )
            SubtitlePreviewFrame(
                landscape = false,
                sizePercent = sizePercent,
                linePercent = linePercent,
                settings = settings,
                label = "竖屏播放",
                modifier = Modifier.weight(1f),
            )
        }
    }
}

/** 单个画面框: landscape=true 整框即视频区(横屏播放); false 为竖屏手机的
 *  播放器形态——上部 16:9 视频区 + 下方页面区域, 字幕只出现在视频区内。 */
@Composable
private fun SubtitlePreviewFrame(
    landscape: Boolean,
    sizePercent: Int,
    linePercent: Int,
    settings: app.aniplayer.shared.model.SubtitleStyleSettings,
    label: String,
    modifier: Modifier = Modifier,
) {
    Column(modifier) {
        Text(
            label,
            style = MaterialTheme.typography.labelSmall,
            color = Color.White.copy(alpha = 0.85f),
            modifier = Modifier.padding(bottom = 4.dp),
        )
        if (landscape) {
            SubtitlePreviewVideoArea(
                sizePercent = sizePercent,
                linePercent = linePercent,
                settings = settings,
                modifier = Modifier
                    .fillMaxWidth()
                    .aspectRatio(16 / 9f)
                    .clip(RoundedCornerShape(10.dp))
                    .border(1.dp, Color.White.copy(alpha = 0.22f), RoundedCornerShape(10.dp)),
            )
        } else {
            // 竖屏手机: 视频区 16:9 置顶, 下方是页面区(浅色示意)
            Column(
                Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .border(1.dp, Color.White.copy(alpha = 0.22f), RoundedCornerShape(10.dp)),
            ) {
                SubtitlePreviewVideoArea(
                    sizePercent = sizePercent,
                    linePercent = linePercent,
                    settings = settings,
                    modifier = Modifier
                        .fillMaxWidth()
                        .aspectRatio(16 / 9f),
                )
                Column(
                    Modifier
                        .fillMaxWidth()
                        .background(Color(0xFFF2F4F7))
                        .padding(horizontal = 8.dp, vertical = 6.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Box(
                        Modifier
                            .fillMaxWidth(0.55f)
                            .height(6.dp)
                            .background(Color(0xFFC6CBD4), RoundedCornerShape(3.dp)),
                    )
                    Box(
                        Modifier
                            .fillMaxWidth(0.4f)
                            .height(6.dp)
                            .background(Color(0xFFD8DCE2), RoundedCornerShape(3.dp)),
                    )
                }
            }
        }
    }
}

/** 视频区: media3 SubtitleView 真实渲染还原 —
 *  文字高度 = 0.0533×区域高×(字号%/100) ; 完整映射文字颜色/透明/字重/描边/底框/垂直位置。 */
@Composable
private fun SubtitlePreviewVideoArea(
    sizePercent: Int,
    linePercent: Int,
    settings: app.aniplayer.shared.model.SubtitleStyleSettings,
    modifier: Modifier = Modifier,
) {
    val sampleCues = remember {
        listOf(
            app.aniplayer.subtitle.AiSubtitleCue(
                id = "overlay-preview",
                startSec = 0.0,
                endSec = 10.0,
                track = app.aniplayer.subtitle.AiSubtitleTrackRole.DIALOGUE,
                speaker = app.aniplayer.subtitle.AiSubtitleSpeakerVariant.PRIMARY,
                zh = "这正是我们寻找的星空",
                src = "これこそ私たちが探していた星空だ",
            ),
        )
    }
    Box(
        modifier
            .background(androidx.compose.ui.graphics.Brush.verticalGradient(listOf(Color(0xFF22314A), Color(0xFF0D1420)))),
    ) {
        app.aniplayer.ui.components.AiSubtitleStage(
            cues = sampleCues,
            settings = settings.copy(sizePercent = sizePercent.toDouble(), linePercent = linePercent.toDouble()),
            modifier = Modifier.fillMaxSize(),
        )
    }
}

/** 追番更新提醒卡：在追番剧有新剧集时发系统通知, 本机开关(默认开)。 */
@Composable
private fun NotificationPrefsCard(context: android.content.Context, client: app.aniplayer.shared.AniPlayerClient) {
    var enabled by remember { mutableStateOf(app.aniplayer.platform.NotificationPrefs.enabled(context)) }
    var granted by remember { mutableStateOf(app.aniplayer.platform.EpisodeReleaseNotifier.hasPermission(context)) }
    // 服务端厂商推送通道状态: 已配置任一家密钥=厂商推送可用, 免后台白名单引导。
    var serverReady by remember { mutableStateOf<Boolean?>(null) }
    LaunchedEffect(Unit) {
        serverReady = runCatching { client.services.pushStatus().serverReady }.getOrNull()
    }

    val permissionLauncher = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.RequestPermission(),
    ) { granted = it }
    Column {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("新剧集系统通知", style = MaterialTheme.typography.bodyMedium)
            androidx.compose.material3.Switch(
                checked = enabled,
                onCheckedChange = { on ->
                    enabled = on
                    app.aniplayer.platform.NotificationPrefs.setEnabled(context, on)
                    if (on) {
                        app.aniplayer.platform.EpisodeReleaseWorker.schedule(context)
                        if (!granted && android.os.Build.VERSION.SDK_INT >= 33) {
                            permissionLauncher.launch(android.Manifest.permission.POST_NOTIFICATIONS)
                        }
                    }
                },
            )
        }
        Text(
            "在追的番剧有新剧集落盘时发系统通知，点击通知直达选集页。后台约 15 分钟检查一次，打开应用时立即检查。",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(top = 6.dp),
        )
        if (enabled && !granted && android.os.Build.VERSION.SDK_INT >= 33) {
            Text(
                "通知权限未授权：每次启动应用时会自动申请；也可关闭后重新打开上方开关立即申请。",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.padding(top = 4.dp),
            )
        }
        if (enabled) {
            when (serverReady) {
                true -> Text(
                    "厂商推送通道已启用：新集提醒经系统推送送达，无需保持应用在后台运行。",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.secondary,
                    modifier = Modifier.padding(top = 6.dp),
                )
                false -> RomBackgroundGuide(context)
                null -> Unit // 状态查询中/失败: 不显示, 不打扰
            }
        }
    }
}

/** MIUI/HyperOS、OriginOS/Funtouch、ColorOS 等国产 ROM 的省电策略会冻结后台应用、
 *  杀死后台检查任务——纯客户端无法对抗，只能引导用户把应用加入自启动/电池白名单。
 *  白名单生效后 WorkManager 任务恢复调度；错过的检查在解冻后补跑，feed 不丢条目。 */
@Composable
private fun RomBackgroundGuide(context: android.content.Context) {
    val brand = android.os.Build.BRAND.lowercase()
    val manufacturer = android.os.Build.MANUFACTURER.lowercase()
    val all = brand + " " + manufacturer
    val (romName, message) = when {
        listOf("xiaomi", "redmi", "poco", "blackshark").any { all.contains(it) } ->
            "MIUI / 澎湃OS" to "请在系统设置中允许本应用「自启动」并将省电策略设为「无限制」，否则后台检查会被冻结，锁屏后收不到新番提醒。"
        listOf("vivo", "iqoo").any { all.contains(it) } ->
            "OriginOS / Funtouch" to "请在设置中允许本应用「后台高耗电」/自启动，并将电池模式设为允许后台运行，否则后台检查会被冻结，锁屏后收不到新番提醒。"
        listOf("oppo", "oneplus", "realme").any { all.contains(it) } ->
            "ColorOS" to "请在设置中允许本应用「自启动」、关闭「深度睡眠」并将电池设为不优化，否则后台检查会被冻结，锁屏后收不到新番提醒。"
        listOf("huawei", "honor").any { all.contains(it) } ->
            "HarmonyOS / EMUI" to "请在设置中允许本应用自启动、关闭电池优化，否则后台检查会被冻结，锁屏后收不到新番提醒。"
        else -> null
    } ?: return
    var details by remember { mutableStateOf(false) }
    Column(Modifier.padding(top = 8.dp)) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                "$romName 后台提醒保障",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.secondary,
            )
            androidx.compose.material3.TextButton(colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
                onClick = { app.aniplayer.platform.RomAutostart.openAutostartSettings(context) },
                contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 10.dp, vertical = 0.dp),
            ) { Text("去设置", style = MaterialTheme.typography.labelMedium) }
        }
        Text(
            message,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        androidx.compose.material3.TextButton(colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
            onClick = { details = !details },
            contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 0.dp, vertical = 0.dp),
        ) {
            Text(
                if (details) "收起指引" else "找不到入口？查看分步指引",
                style = MaterialTheme.typography.labelSmall,
            )
        }
        if (details) {
            Text(
                "常见路径：系统设置 → 应用管理 → 本应用 → 自启动（允许）；电池/省电 → 本应用 → 无限制/不优化。部分 ROM 需在最近任务下拉本应用卡片加锁。",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** 追番提示词卡：AI 一键快速自动追番时随订阅请求发送的默认资源要求。 */
@Composable
private fun FollowRequirementsPrefsCard(context: android.content.Context) {
    val prefs = app.aniplayer.platform.PlaybackDisplayPrefs
    var draft by remember { mutableStateOf(prefs.followRequirements(context)) }
    var saved by remember { mutableStateOf(false) }
    Column {
        Text(
            "使用「一键快速自动追番」时，随订阅请求发送给服务端的资源要求提示词。",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        OutlinedTextField(
            shape = RoundedCornerShape(18.dp),
            colors = OutlinedTextFieldDefaults.colors(
                focusedBorderColor = MaterialTheme.colorScheme.secondary,
                focusedLabelColor = MaterialTheme.colorScheme.secondary,
                cursorColor = MaterialTheme.colorScheme.secondary,
            ),
            value = draft,
            onValueChange = {
                draft = it
                saved = false
            },
            minLines = 4,
            modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
            Button(
                onClick = {
                    prefs.saveFollowRequirements(context, draft.trim())
                    saved = true
                },
                enabled = draft.isNotBlank(),
            ) { Text("保存") }
            OutlinedButton(colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
                onClick = {
                    draft = app.aniplayer.platform.PlaybackDisplayPrefs.DEFAULT_FOLLOW_REQUIREMENTS
                    prefs.saveFollowRequirements(context, draft)
                    saved = true
                },
            ) { Text("恢复默认") }
            if (saved) {
                Text(
                    "已保存",
                    color = MaterialTheme.colorScheme.secondary,
                    style = MaterialTheme.typography.labelMedium,
                    modifier = Modifier.align(Alignment.CenterVertically),
                )
            }
        }
    }
}

@Composable
private fun PrefSlider(label: String, value: Float, range: ClosedFloatingPointRange<Float>, onCommit: (Float) -> Unit) {
    var draft by remember(value) { mutableFloatStateOf(value) }
    Column(Modifier.padding(top = 8.dp)) {
        Text("$label  ${(draft * 100).toInt()}%", style = MaterialTheme.typography.labelMedium)
        Slider(value = draft, onValueChange = { draft = it }, onValueChangeFinished = { onCommit(draft) }, valueRange = range)
    }
}

@Composable
private fun DiagnosticsSection(client: AniPlayerClient) {
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var diagnostics by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    var events by remember { mutableStateOf<List<AuditEvent>>(emptyList()) }
    var error by remember { mutableStateOf("") }
    LaunchedEffect(Unit) {
        runCatching { client.services.diagnostics() }
            .onSuccess { payload ->
                diagnostics = payload.mapValues { (_, value) ->
                    value.toString().replace("\"", "").take(80)
                }
            }
            .onFailure { error = it.message ?: "诊断不可用" }
        runCatching { client.services.audit(50) }.onSuccess { events = it.events }
    }
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text("运行诊断", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
        diagnostics.entries.toList().forEach { (key, value) ->
            Row(horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.fillMaxWidth()) {
                Text(key, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Text(value, style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold)
            }
        }
        AssistChip(
    colors = androidx.compose.material3.AssistChipDefaults.assistChipColors(containerColor = androidx.compose.ui.graphics.Color.Transparent),
            onClick = {
                scope.launch {
                    runCatching { client.services.audit(50) }.onSuccess { events = it.events }
                }
            },
            label = { Text("刷新审计日志") },
        )
        events.forEach { event ->
            Card(
                shape = RoundedCornerShape(12.dp),
                colors = androidx.compose.material3.CardDefaults.cardColors(containerColor = androidx.compose.ui.graphics.Color.Transparent),
                border = androidx.compose.foundation.BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Row(horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.padding(10.dp).fillMaxWidth()) {
                    Column {
                        Text(event.action, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.secondary)
                        Text(event.resource ?: "-", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Text(
                        formatAuditTime(event.createdAt),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
        if (error.isNotBlank()) {
            ErrorBanner(error, Modifier.fillMaxWidth())
        }
    }
}

private fun formatAuditTime(value: String?): String {
    val raw = value ?: return "-"
    return runCatching {
        val instant = Instant.parse(raw)
        instant.atZone(ZoneId.systemDefault()).format(DateTimeFormatter.ofPattern("MM-dd HH:mm"))
    }.getOrElse { raw.take(16) }
}


/** 片库统计条：追番中 / 更新中 / 已落盘集数（数据取自全库，不受筛选影响）。自片库页迁来。 */
@Composable
private fun LibraryStatsStrip(items: List<app.aniplayer.shared.model.CatalogItem>) {
    val followed = items.count { it.followedByUser }
    val ongoing = items.count { !it.officialCompleted }
    val landed = items.sumOf { it.summary?.landedCount ?: 0 }
    Row(Modifier.height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        LibraryStatCell(followed.toString(), "追番中", Icons.Default.Favorite, Modifier.weight(1f).fillMaxHeight())
        LibraryStatCell(ongoing.toString(), "更新中", Icons.Default.Update, Modifier.weight(1f).fillMaxHeight())
        LibraryStatCell(landed.toString(), "已落盘集", Icons.Default.VideoLibrary, Modifier.weight(1f).fillMaxHeight())
    }
}

@Composable
private fun LibraryStatCell(value: String, label: String, icon: androidx.compose.ui.graphics.vector.ImageVector, modifier: Modifier = Modifier) {
    val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
    Surface(
        color = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(18.dp),
        border = cardHairlineBorder(0.68f),
        shadowElevation = if (dark) 0.dp else 1.5.dp,
        modifier = modifier,
    ) {
        Column(
            Modifier.fillMaxWidth().padding(vertical = 12.dp, horizontal = 6.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(4.dp, Alignment.CenterVertically),
        ) {
            SoftIconBadge(
                icon = icon,
                size = 28.dp,
                iconSize = 15.dp,
                cornerRadius = 9.dp,
            )
            Text(
                value,
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold,
                color = MaterialTheme.colorScheme.onSurface,
                textAlign = TextAlign.Center,
                modifier = Modifier.fillMaxWidth(),
            )
            Text(
                label,
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}


@Composable
private fun EmailBindingCard(client: AniPlayerClient) {
    val scope = rememberCoroutineScope()
    var bound by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(true) }
    var email by remember { mutableStateOf("") }
    var code by remember { mutableStateOf("") }
    var countdown by remember { mutableIntStateOf(0) }
    var message by remember { mutableStateOf("") }
    var messageIsError by remember { mutableStateOf(false) }
    var sending by remember { mutableStateOf(false) }
    var binding by remember { mutableStateOf(false) }
    var pushEnabled by remember { mutableStateOf(false) }
    var pushBusy by remember { mutableStateOf(false) }

    fun refresh() {
        scope.launch {
            // 先读本机缓存：切 Tab 回来（内容每次重建）不再每次都闪「正在读取绑定状态…」。
            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                client.cache.get("account_email:v1", app.aniplayer.shared.model.AccountEmail.serializer())
            }?.let { cached ->
                bound = cached.value.email
                pushEnabled = cached.value.pushEnabled
                loading = false
            }
            runCatching { client.services.accountEmail() }
                .onSuccess {
                    bound = it.email
                    pushEnabled = it.pushEnabled
                    loading = false
                    kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                        client.cache.put("account_email:v1", it)
                    }
                }
                .onFailure { loading = false; message = it.message ?: "读取失败"; messageIsError = true }
        }
    }
    // 绑定/解绑/开关成功后同步本机镜像：否则切 Tab 回来会先水合旧状态。
    fun cacheEmail(value: app.aniplayer.shared.model.AccountEmail) {
        scope.launch(kotlinx.coroutines.Dispatchers.IO) {
            runCatching { client.cache.put("account_email:v1", value) }
        }
    }
    LaunchedEffect(Unit) { refresh() }
    LaunchedEffect(countdown) {
        while (countdown > 0) {
            kotlinx.coroutines.delay(1000)
            countdown -= 1
        }
    }

    app.aniplayer.ui.theme.GlassCard(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                SoftIconBadge(
                    icon = Icons.Default.MailOutline,
                    size = 40.dp,
                    iconSize = 20.dp,
                    cornerRadius = 12.dp,
                )
                Text("邮箱绑定", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            }
            when {
                loading -> Text(
                    "正在读取绑定状态…",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                bound.isNotBlank() -> {
                    Text("已绑定：$bound", fontWeight = FontWeight.SemiBold)
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text("追番更新邮件提醒", style = MaterialTheme.typography.bodyMedium)
                        androidx.compose.material3.Switch(
                            checked = pushEnabled,
                            enabled = !pushBusy,
                            onCheckedChange = { on ->
                                pushEnabled = on
                                pushBusy = true
                                scope.launch {
                                    // POST 响应只带 enabled 键; 成功即保持乐观值, 仅失败回滚。
                                    runCatching { client.services.setAccountEmailPush(on) }
                                        .onSuccess {
                                            cacheEmail(
                                                app.aniplayer.shared.model.AccountEmail(
                                                    email = bound,
                                                    pushEnabled = on,
                                                ),
                                            )
                                        }
                                        .onFailure {
                                            pushEnabled = !on
                                            message = it.message ?: "设置失败"; messageIsError = true
                                        }
                                    pushBusy = false
                                }
                            },
                        )
                    }
                    Text(
                        "在追番剧更新时向绑定邮箱发送提醒邮件（需服务端配置发件邮箱）。",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    OutlinedButton(colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.secondary), enabled = !binding, onClick = {
                        binding = true
                        scope.launch {
                            runCatching { client.services.unbindAccountEmail() }
                                .onSuccess {
                                    bound = ""; pushEnabled = false
                                    cacheEmail(app.aniplayer.shared.model.AccountEmail(email = "", pushEnabled = false))
                                    message = "已解绑邮箱"; messageIsError = false
                                }
                                .onFailure { message = it.message ?: "解绑失败"; messageIsError = true }
                            binding = false
                        }
                    }) { Text(if (binding) "正在解绑..." else "解绑邮箱") }
                }
                else -> {
                    OutlinedTextField(
                        shape = RoundedCornerShape(18.dp),
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedBorderColor = MaterialTheme.colorScheme.secondary,
                            focusedLabelColor = MaterialTheme.colorScheme.secondary,
                            cursorColor = MaterialTheme.colorScheme.secondary,
                        ),
                        value = email,
                        onValueChange = { email = it.trim() },
                        label = { Text("邮箱地址") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(
                            shape = RoundedCornerShape(18.dp),
                            colors = OutlinedTextFieldDefaults.colors(
                                focusedBorderColor = MaterialTheme.colorScheme.secondary,
                                focusedLabelColor = MaterialTheme.colorScheme.secondary,
                                cursorColor = MaterialTheme.colorScheme.secondary,
                            ),
                            value = code,
                            onValueChange = { code = it.filter(Char::isDigit).take(6) },
                            label = { Text("验证码") },
                            singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                        OutlinedButton(colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
                            enabled = !sending && countdown == 0 && email.contains("@"),
                            onClick = {
                                sending = true
                                scope.launch {
                                    runCatching { client.services.sendAccountEmailCode(email.trim()) }
                                        .onSuccess {
                                            countdown = it.cooldown
                                            message = "验证码已发送，请查收邮箱（注意垃圾邮件箱）"
                                            messageIsError = false
                                        }
                                        .onFailure { message = it.message ?: "发送失败"; messageIsError = true }
                                    sending = false
                                }
                            },
                        ) { Text(if (sending) "发送中" else if (countdown > 0) "${countdown}s 后重发" else "获取验证码") }
                    }
                    Button(
                        enabled = !binding && email.contains("@") && code.length == 6,
                        onClick = {
                            binding = true
                            scope.launch {
                                runCatching { client.services.verifyAccountEmail(email.trim(), code) }
                                    .onSuccess {
                                        bound = it.email; email = ""; code = ""
                                        cacheEmail(it)
                                        message = "邮箱绑定成功"; messageIsError = false
                                    }
                                    .onFailure { message = it.message ?: "绑定失败"; messageIsError = true }
                                binding = false
                            }
                        },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text(if (binding) "正在绑定..." else "确认绑定") }
                }
            }
            if (message.isNotEmpty()) {
                Text(
                    message,
                    style = MaterialTheme.typography.labelSmall,
                    color = if (messageIsError) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}
