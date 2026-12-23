@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)

package app.aniplayer.ui

import app.aniplayer.ui.screens.playbackLabel
import app.aniplayer.ui.screens.progressLabel
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.spring
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.border
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Explore
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.PersonOutline
import androidx.compose.material.icons.filled.DeleteOutline
import androidx.compose.material.icons.filled.Dns
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.MailOutline
import androidx.compose.material.icons.filled.Pin
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material.icons.outlined.Explore
import androidx.compose.material.icons.outlined.Person
import androidx.compose.material.icons.outlined.VideoLibrary
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.material.icons.filled.QrCode2
import app.aniplayer.ui.components.AdaptiveNavItem
import app.aniplayer.ui.components.AdaptiveSideNavigation
import app.aniplayer.ui.components.AgentSparkle
import app.aniplayer.ui.components.cardHairlineBorder
import app.aniplayer.ui.components.pageAtmosphericBackdrop
import app.aniplayer.ui.components.tvFocusHighlight
import androidx.compose.animation.togetherWith
import androidx.compose.material.icons.filled.VideoLibrary
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.ui.platform.testTag
import androidx.compose.runtime.Composable
import androidx.compose.runtime.key
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.foundation.layout.asPaddingValues
import kotlinx.coroutines.withContext
import kotlinx.coroutines.Dispatchers
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import kotlinx.coroutines.launch
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.aniplayer.BuildConfig
import app.aniplayer.playback.AndroidPlatformPlayer
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.network.AniPlayerApi
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.RegisterWithInviteRequest
import app.aniplayer.shared.model.WatchRoom
import app.aniplayer.shared.store.AuthViewState
import app.aniplayer.shared.store.WatchRoomStore
import app.aniplayer.ui.screens.AccountScreen
import app.aniplayer.ui.screens.DetailScreen
import app.aniplayer.ui.screens.DiscoverScreen
import app.aniplayer.ui.screens.AgentScreen
import app.aniplayer.ui.screens.AgentUiState
import app.aniplayer.ui.screens.LibraryScreen
import app.aniplayer.ui.screens.LibraryUiState
import app.aniplayer.ui.QrApproveScreen
import app.aniplayer.ui.QrExchangeScreen
import app.aniplayer.ui.screens.PlayerScreen
import app.aniplayer.ui.screens.TasksScreen
import app.aniplayer.ui.theme.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.contentDescription
import app.aniplayer.ui.theme.ThemeState
import app.aniplayer.ui.theme.liquidGlass
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.layer.drawLayer
import androidx.compose.ui.graphics.rememberGraphicsLayer
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionInRoot

private enum class AppPage { BROWSER, DETAIL, PLAYER }

private enum class BottomTab(val label: String) {
    LIBRARY("片库"), DISCOVER("发现"), AGENT("小寻"), TASKS("任务"), ACCOUNT("我的"),
}

@Composable
fun AniPlayerApp(
    client: AniPlayerClient,
    platformPlayer: AndroidPlatformPlayer,
    onServerChange: (String) -> AniPlayerClient,
    inPictureInPicture: Boolean = false,
    onEnterPip: () -> Unit = {},
    optimisticUser: app.aniplayer.shared.model.User? = null,
    onOptimisticUser: (app.aniplayer.shared.model.User?) -> Unit = {},
    pendingDetailId: Int = 0,
    onConsumeDetailNavigation: () -> Unit = {},
) {
    val auth by client.authStore.state.collectAsStateWithLifecycle()
    val context = androidx.compose.ui.platform.LocalContext.current
    var page by rememberSaveable { mutableIntStateOf(AppPage.BROWSER.ordinal) }
    var selectedId by rememberSaveable { mutableIntStateOf(0) }
    // 片库浏览状态：提升到页面切换动画之外，从播放页/详情页返回时恢复滚动位置与筛选。
    // 筛选/排序从本机偏好载入，变化即写回（退出重进保留选择）。
    val libraryUi = remember { LibraryUiState().also { app.aniplayer.ui.screens.LibraryViewPrefs.load(context, it) } }
    androidx.compose.runtime.LaunchedEffect(libraryUi.filter, libraryUi.mineOnly, libraryUi.sort) {
        app.aniplayer.ui.screens.LibraryViewPrefs.save(context, libraryUi)
    }
    // AI 找番会话状态：同理跨页面保留。
    val agentUi = remember(client, (auth as? AuthViewState.SignedIn)?.user?.id) { AgentUiState() }
    DisposableEffect(agentUi) { onDispose { agentUi.close() } }
    // 底部 Tab 与各 Tab 的 saveable 状态必须提升到页面切换动画之外：进入详情/播放器
    // 时 AnimatedContent 会销毁 BROWSER 子树，留在里面的话返回后 Tab 重置回片库、
    // 任务筛选/我的页签等一并丢失。
    var tab by rememberSaveable { mutableIntStateOf(BottomTab.LIBRARY.ordinal) }
    val tabStateHolder = androidx.compose.runtime.saveable.rememberSaveableStateHolder()
    // 从 AI 找番页跳转发现页选择字幕组的待处理 mikan id，以及从人物详情页带入发现页的搜索词。
    var discoverMikan by remember { mutableStateOf<Int?>(null) }
    var discoverQuery by remember { mutableStateOf<String?>(null) }
    var qrExchange by rememberSaveable { mutableStateOf(false) }
    var qrApprove by rememberSaveable { mutableStateOf(false) }
    // 「记住此账户」：提交时暂记凭据, 登录成功才落盘（密码 Keystore 加密, 仅可用于登录）。
    var pendingRemember by remember { mutableStateOf<Triple<String, String, String>?>(null) }
    val loginSubmit: (String, String, String, Boolean) -> Unit = { serverUrl, username, password, remember ->
        // A changed address swaps the whole client before credentials are used,
        // so the login request — and its session cookie — target the new host.
        val target = if (serverUrl != client.baseUrl) onServerChange(serverUrl) else client
        pendingRemember = if (remember && password.isNotEmpty()) Triple(serverUrl, username, password) else null
        target.login(username, password)
    }
    LaunchedEffect(auth) {
        val pending = pendingRemember
        if (auth is AuthViewState.SignedIn && pending != null) {
            app.aniplayer.platform.SavedAccountsStore.save(context, pending.first, pending.second, pending.third)
            pendingRemember = null
        }
    }

    val fontOwner = (auth as? AuthViewState.SignedIn)?.user?.id
    LaunchedEffect(client, fontOwner) {
        app.aniplayer.ui.theme.UiFontState.sync(context, client, fontOwner)
    }

    // 通知点击深链: 已登录时打开待看番剧详情并上抛消费; 未登录则等登录完成后再进。
    LaunchedEffect(pendingDetailId, auth) {
        if (pendingDetailId > 0 && auth is AuthViewState.SignedIn) {
            selectedId = pendingDetailId
            client.detailStore.load(pendingDetailId)
            page = AppPage.DETAIL.ordinal
            onConsumeDetailNavigation()
        }
    }

    LaunchedEffect(auth) {
        when (val value = auth) {
            is AuthViewState.SignedIn -> onOptimisticUser(value.user)
            is AuthViewState.SignedOut -> if (value.initialized) onOptimisticUser(null)
            else -> {}
        }
        if (auth is AuthViewState.SignedIn && client.libraryStore.state.value is app.aniplayer.shared.store.LibraryViewState.Idle) {
            client.libraryStore.refresh()
        }
        if (auth !is AuthViewState.SignedIn) {
            page = AppPage.BROWSER.ordinal
            // 登出/会话失效：复位底部 Tab 并丢弃上个账号的页内 saveable 状态
            // （任务筛选、我的设置页签等），避免下个账号继承别人留下的界面状态。
            tab = BottomTab.LIBRARY.ordinal
            BottomTab.entries.indices.forEach { tabStateHolder.removeState(it) }
        }
    }

    // 封面/海报等相对路径的解析基准跟随用户实际配置的服务器地址
    // （编译期 BuildConfig 只是默认值；用户自设服务器时旧逻辑会把封面指到错误主机）。
    LaunchedEffect(client) {
        app.aniplayer.ui.screens.ActiveServerBase.baseUrl = client.baseUrl
    }

    // 自动更新：登录/恢复会话后检查服务端版本并静默下载，完成后弹窗征询安装。
    val updater = remember(client) { app.aniplayer.platform.AppUpdater(context, client) }
    val updateState by updater.state.collectAsStateWithLifecycle()
    val updateScope = rememberCoroutineScope()
    LaunchedEffect(auth is AuthViewState.SignedIn) {
        if (auth is AuthViewState.SignedIn) {
            // 错峰: 首屏数据请求(片库/任务/字体)先行, 更新检查(可能静默下载
            // 整个 APK)延迟到启动稳定后, 避免弱网下抢带宽拖慢首屏。
            kotlinx.coroutines.delay(8_000)
            // 及时性: 旧实现只在登录时检查一次, 应用常驻数天也发现不了新版本。
            // 现在会话期间每 30 分钟复查一次; 回前台另有最小间隔 10 分钟的触发。
            while (auth is AuthViewState.SignedIn) {
                updater.checkAndDownload(app.aniplayer.BuildConfig.VERSION_NAME)
                kotlinx.coroutines.delay(30 * 60_000L)
            }
        }
    }
    DisposableEffect(auth is AuthViewState.SignedIn) {
        val observer = object : androidx.lifecycle.DefaultLifecycleObserver {
            override fun onStart(owner: androidx.lifecycle.LifecycleOwner) {
                if (auth is AuthViewState.SignedIn &&
                    updater.isCheckStale(10 * 60_000L)
                ) {
                    updateScope.launch {
                        updater.checkAndDownload(app.aniplayer.BuildConfig.VERSION_NAME)
                    }
                }
            }
        }
        androidx.lifecycle.ProcessLifecycleOwner.get().lifecycle.addObserver(observer)
        onDispose { androidx.lifecycle.ProcessLifecycleOwner.get().lifecycle.removeObserver(observer) }
    }

    val adaptive = rememberAdaptiveLayoutSpec()
    CompositionLocalProvider(LocalAdaptiveLayout provides adaptive) {
    Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
        // 自动更新弹窗：附带显示本次版本更新内容（服务端 app-releases 侧车 md）。
        // 「以后再说」/点击弹窗外均可搁置：dismissedVersion 是 Compose 状态，
        // 写入即触发重组让弹窗消失（曾因普通字段不触发重组，按钮点了没反应）。
        val readyUpdate = updateState as? app.aniplayer.platform.UpdateState.ReadyToInstall
        if (readyUpdate != null && readyUpdate.version != updater.dismissedVersion) {
            app.aniplayer.ui.theme.GlassAlertDialog(
                onDismissRequest = { updater.dismiss(readyUpdate.version) },
                shape = if (app.aniplayer.ui.theme.ThemeState.liquidGlass) RoundedCornerShape(24.dp) else androidx.compose.material3.AlertDialogDefaults.shape,
                containerColor = if (app.aniplayer.ui.theme.ThemeState.liquidGlass) Color.Transparent else androidx.compose.material3.AlertDialogDefaults.containerColor,
                title = { Text("发现新版本 ${readyUpdate.version}") },
                text = {
                    androidx.compose.foundation.layout.Column(
                        Modifier
                            .heightIn(max = 340.dp)
                            .verticalScroll(rememberScrollState()),
                    ) {
                        if (readyUpdate.notes.isNotBlank()) {
                            Text("本次更新内容", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                            Text(
                                readyUpdate.notes,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(top = 4.dp),
                            )
                            Spacer(Modifier.height(12.dp))
                        }
                        Text(
                            "新版本已自动下载完成，是否立即安装？安装时应用会短暂重启。",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                },
                dismissButton = {
                    androidx.compose.material3.TextButton(onClick = { updater.dismiss(readyUpdate.version) }) {
                        Text("以后再说")
                    }
                },
                confirmButton = {
                    Button(onClick = { updater.tryInstallCurrent() }) { Text("立即安装") }
                },
            )
        }
        // 乐观恢复：Restoring 且有上次登录用户缓存 → 直接渲染主界面（后台鉴权校验，
        // 校验失败自动回登录页）。HyperOS 杀进程后的冷启动不再白等会话恢复。
        // 随 auth 状态刷新：登录成功保存后, 登出回到登录页时能看到新保存的账户。
        var savedAccountsState by remember(auth) {
            mutableStateOf(app.aniplayer.platform.SavedAccountsStore.list(context))
        }
        // 邮箱验证码登录 / 访客登录 / 邀请码注册的进行中与错误状态（由回调驱动）。
        val emailScope = rememberCoroutineScope()
        var emailBusy by remember { mutableStateOf(false) }
        var emailError by remember { mutableStateOf<String?>(null) }
        var guestEnabled by remember(client) { mutableStateOf(false) }
        LaunchedEffect(client, auth is AuthViewState.SignedOut) {
            if (auth is AuthViewState.SignedOut) {
                runCatching { client.services.guestStatus() }
                    .onSuccess { guestEnabled = it.enabled }
                    .onFailure { guestEnabled = false }
            }
        }
        val guestLoginSubmit: (String) -> Unit = { serverUrl ->
            if (!emailBusy) {
                val addressError = AniPlayerApi.serverAddressError(serverUrl, BuildConfig.DEBUG)
                if (addressError != null) {
                    emailError = addressError
                } else {
                    emailBusy = true
                    emailError = null
                    val target = if (serverUrl != client.baseUrl) onServerChange(serverUrl) else client
                    emailScope.launch {
                        runCatching { target.services.guestLogin() }
                            .onSuccess {
                                emailBusy = false
                                target.restoreSession()
                            }
                            .onFailure {
                                emailBusy = false
                                emailError = it.message ?: "访客登录失败"
                            }
                    }
                }
            }
        }
        val registerEmailCodeSend: (String, String, String) -> Unit = { serverUrl, inviteCode, email ->
            if (!emailBusy) {
                val addressError = AniPlayerApi.serverAddressError(serverUrl, BuildConfig.DEBUG)
                if (addressError != null) {
                    emailError = addressError
                } else {
                    emailBusy = true
                    emailError = null
                    val target = if (serverUrl != client.baseUrl) onServerChange(serverUrl) else client
                    emailScope.launch {
                        runCatching { target.services.sendRegisterEmailCode(inviteCode, email) }
                            .onSuccess { emailError = "验证码已发送，请查收邮箱（注意垃圾邮件箱）" }
                            .onFailure { emailError = it.message ?: "发送失败" }
                        emailBusy = false
                    }
                }
            }
        }
        val registerSubmit: (String, String, String, String, String, String) -> Unit =
            { serverUrl, inviteCode, email, code, username, password ->
                if (!emailBusy) {
                    val addressError = AniPlayerApi.serverAddressError(serverUrl, BuildConfig.DEBUG)
                    if (addressError != null) {
                        emailError = addressError
                    } else {
                        emailBusy = true
                        emailError = null
                        val target = if (serverUrl != client.baseUrl) onServerChange(serverUrl) else client
                        emailScope.launch {
                            runCatching {
                                target.services.registerWithInvite(
                                    RegisterWithInviteRequest(
                                        inviteCode = inviteCode,
                                        email = email,
                                        code = code,
                                        username = username,
                                        password = password,
                                    ),
                                )
                            }.onSuccess {
                                emailBusy = false
                                target.restoreSession()
                            }.onFailure {
                                emailBusy = false
                                emailError = it.message ?: "注册失败"
                            }
                        }
                    }
                }
            }
        val emailCodeSend: (String, String) -> Unit = { serverUrl, email ->
            if (!emailBusy) {
                // 与密码模式 submit 相同的地址校验: 邮箱模式此前直接进 onServerChange,
                // 非法地址会在点击回调内同步抛 IllegalArgumentException 闪退(2026-10-11)。
                val addressError = AniPlayerApi.serverAddressError(serverUrl, BuildConfig.DEBUG)
                if (addressError != null) {
                    emailError = addressError
                } else {
                    emailBusy = true
                    emailError = null
                    val target = if (serverUrl != client.baseUrl) onServerChange(serverUrl) else client
                    emailScope.launch {
                        runCatching { target.services.sendLoginEmailCode(email) }
                            .onSuccess { emailError = "验证码已发送，请查收邮箱（注意垃圾邮件箱）" }
                            .onFailure { emailError = it.message ?: "发送失败" }
                        emailBusy = false
                    }
                }
            }
        }
        val emailLoginSubmit: (String, String, String) -> Unit = { serverUrl, email, code ->
            if (!emailBusy) {
                val addressError = AniPlayerApi.serverAddressError(serverUrl, BuildConfig.DEBUG)
                if (addressError != null) {
                    emailError = addressError
                } else {
                    emailBusy = true
                    emailError = null
                    val target = if (serverUrl != client.baseUrl) onServerChange(serverUrl) else client
                    emailScope.launch {
                        runCatching { target.services.loginWithEmailCode(email, code) }
                            .onSuccess {
                                emailBusy = false
                                // 邮箱登录的会话 cookie 已由 cookieJar 接管: 刷新认证状态进入主界面。
                                target.restoreSession()
                            }
                            .onFailure {
                                emailBusy = false
                                emailError = it.message ?: "登录失败"
                            }
                    }
                }
            }
        }
        val shellAuth = if (auth is AuthViewState.Restoring && optimisticUser != null) {
            AuthViewState.SignedIn(optimisticUser)
        } else auth
        when (val value = shellAuth) {
            AuthViewState.Restoring -> CenteredProgress("正在恢复会话…")
            is AuthViewState.Submitting -> LoginScreen(
                true, client.baseUrl, value.username, null,
                { serverUrl, username, password, remember -> loginSubmit(serverUrl, username, password, remember) },
                savedAccounts = remember(client) { app.aniplayer.platform.SavedAccountsStore.list(context) },
            )
            is AuthViewState.SignedOut -> if (qrExchange) {
                QrExchangeScreen(
                    client = client,
                    onAuthenticated = {
                        qrExchange = false
                        client.restoreSession()
                    },
                    onBack = { qrExchange = false },
                )
            } else {
                LoginScreen(
                    submitting = emailBusy,
                    initialServerUrl = client.baseUrl,
                    initialUsername = "",
                    error = value.message,
                    onSubmit = { serverUrl, username, password, remember -> loginSubmit(serverUrl, username, password, remember) },
                    onQrLogin = { qrExchange = true },
                    onEmailCode = emailCodeSend,
                    onEmailLogin = emailLoginSubmit,
                    emailError = emailError,
                    guestEnabled = guestEnabled,
                    onGuestLogin = guestLoginSubmit,
                    onRegisterEmailCode = registerEmailCodeSend,
                    onRegisterSubmit = registerSubmit,
                    savedAccounts = savedAccountsState,
                    onRemoveAccount = { account ->
                        app.aniplayer.platform.SavedAccountsStore.remove(context, account.server, account.username)
                        savedAccountsState = app.aniplayer.platform.SavedAccountsStore.list(context)
                    },
                    resolvePassword = { account ->
                        app.aniplayer.platform.SavedAccountsStore.resolvePassword(context, account.server, account.username)
                    },
                )
            }
            is AuthViewState.SignedIn -> if (qrApprove) {
                QrApproveScreen(client = client, onDone = { qrApprove = false }, onBack = { qrApprove = false })
            } else androidx.compose.animation.AnimatedContent(
                targetState = AppPage.entries[page],
                transitionSpec = {
                    // 层级推进向右滑入，返回时反向滑出（Bilibili 页面层级手感）。
                    val forward = targetState.ordinal > initialState.ordinal
                    val enter = androidx.compose.animation.slideInHorizontally(
                        animationSpec = androidx.compose.animation.core.tween(220, easing = androidx.compose.animation.core.FastOutSlowInEasing),
                    ) { full -> if (forward) full else -full / 3 } +
                        androidx.compose.animation.fadeIn(androidx.compose.animation.core.tween(220))
                    val exit = androidx.compose.animation.slideOutHorizontally(
                        animationSpec = androidx.compose.animation.core.tween(220, easing = androidx.compose.animation.core.FastOutSlowInEasing),
                    ) { full -> if (forward) -full / 3 else full } +
                        androidx.compose.animation.fadeOut(androidx.compose.animation.core.tween(160))
                    enter togetherWith exit
                },
                label = "page",
            ) { pageState ->
                when (pageState) {
                    AppPage.BROWSER -> BrowserScaffold(
                    client = client,
                    user = value.user,
                    updater = updater,
                    libraryUi = libraryUi,
                    agentUi = agentUi,
                    tab = tab,
                    onTabChange = { tab = it },
                    tabStateHolder = tabStateHolder,
                    discoverMikan = discoverMikan,
                    onDiscoverMikanSelect = { discoverMikan = it },
                    onDiscoverMikanConsumed = { discoverMikan = null },
                    discoverQuery = discoverQuery,
                    onDiscoverQueryConsumed = { discoverQuery = null },
                    onOpenDetail = { id ->
                        selectedId = id
                        client.detailStore.load(id)
                        page = AppPage.DETAIL.ordinal
                    },
                    onPlayResume = { progress, item ->
                        app.aniplayer.playback.AndroidPlaybackTrace.begin(item.id, progress.episode, progress.file)
                        // 继续观看卡片: 直接进播放器并后台预载详情, 播放器返回键
                        // 仍落到该番剧的选集页（返回选集按钮语义不变）
                        selectedId = item.id
                        client.detailStore.load(item.id)
                        client.watchRoomStore.resumeHostedRoomIfNeeded(
                            item.id, progress.episode, progress.file,
                            "${item.displayTitle.ifBlank { "一起看" }} · ${item.progressLabel(progress)}", progress.episodeKind,
                        )
                        client.playbackStore.open(
                            PlaybackRequest(item.id, progress.episode, progress.file, item.displayTitle, episodeKind = progress.episodeKind),
                        )
                        page = AppPage.PLAYER.ordinal
                    },
                    onPlayRoom = { room ->
                        app.aniplayer.playback.AndroidPlaybackTrace.begin(room.bangumiId, room.episode, room.file)
                        // 先加入房间再开播：房主首帧状态在播放器就绪后立即应用。
                        // 预载详情：播放器返回固定落到详情页（onBack→DETAIL），不经此
                        // 预载 detailStore 停在 Idle，退出播放器会永久停在「正在加载剧集…」。
                        client.detailStore.load(room.bangumiId)
                        client.watchRoomStore.join(
                            room.id,
                            WatchRoomStore.AttachedPlayback(room.bangumiId, room.episode, room.file, episodeKind = room.episodeKind),
                        )
                        val isHost = room.hostUsername == value.user.username
                        client.playbackStore.open(
                            room.playbackRequest(),
                            autoplay = isHost,
                        )
                        page = AppPage.PLAYER.ordinal
                    },
                    onScanApprove = { qrApprove = true },
                )
                AppPage.DETAIL -> {
                    BackHandler { page = AppPage.BROWSER.ordinal }
                    DetailScreen(
                        client = client,
                        onBack = { page = AppPage.BROWSER.ordinal },
                        onPlay = { episode ->
                            app.aniplayer.playback.AndroidPlaybackTrace.begin(selectedId, episode.episode, episode.file)
                            val libraryItem = (client.libraryStore.state.value as? app.aniplayer.shared.store.LibraryViewState.Content)
                                ?.items?.firstOrNull { it.id == selectedId }
                            val animeTitle = libraryItem?.displayTitle?.takeIf { it.isNotBlank() } ?: episode.name.ifBlank { "一起看" }
                            client.watchRoomStore.resumeHostedRoomIfNeeded(
                                selectedId, episode.episode, episode.file, "$animeTitle · ${episode.playbackLabel}", episode.kind,
                            )
                            client.playbackStore.open(PlaybackRequest(selectedId, episode.episode, episode.file, animeTitle, episodeKind = episode.kind))
                            page = AppPage.PLAYER.ordinal
                        },
                        onInstallment = { selectedId = it },
                        canManage = value.user.isAdmin ||
                            value.user.permissions.contains("library.manage") ||
                            value.user.permissions.contains("settings.manage"),
                    )
                }
                    AppPage.PLAYER -> PlayerScreen(
                        client = client,
                        platformPlayer = platformPlayer,
                        inPictureInPicture = inPictureInPicture,
                        onEnterPip = onEnterPip,
                        onBack = {
                            // 宾客离开即退房；房主暂离保留托管房间，选其他番剧后可带领全员无缝切换。
                            client.watchRoomStore.suspendForBrowse()
                            client.playbackStore.close()
                            app.aniplayer.playback.AndroidPlaybackTrace.recorder.end()
                            page = AppPage.DETAIL.ordinal
                        },
                        onOpenLocalBangumi = { localId ->
                            client.watchRoomStore.suspendForBrowse()
                            client.playbackStore.close()
                            app.aniplayer.playback.AndroidPlaybackTrace.recorder.end()
                            selectedId = localId
                            client.detailStore.load(localId)
                            page = AppPage.DETAIL.ordinal
                        },
                        onSearchDiscover = { query ->
                            client.watchRoomStore.suspendForBrowse()
                            client.playbackStore.close()
                            app.aniplayer.playback.AndroidPlaybackTrace.recorder.end()
                            discoverQuery = query
                            tab = BottomTab.DISCOVER.ordinal
                            page = AppPage.BROWSER.ordinal
                        },
                    )
                }
            }
        }

        // 启动加载图：冷启动覆盖全屏，最短展示约 1.2s 后淡出（会话恢复在图下方继续）。
        var splashVisible by remember { mutableStateOf(true) }
        LaunchedEffect(Unit) {
            kotlinx.coroutines.delay(1200)
            splashVisible = false
        }
        androidx.compose.animation.AnimatedVisibility(
            visible = splashVisible,
            exit = androidx.compose.animation.fadeOut(androidx.compose.animation.core.tween(360)),
        ) {
            Box(Modifier.fillMaxSize().background(Color(0xFFFEFEFE)).testTag("launch-splash")) {
                Image(
                    painter = painterResource(app.aniplayer.R.drawable.splash_launch),
                    contentDescription = null,
                    contentScale = ContentScale.FillWidth,
                    modifier = Modifier.fillMaxSize(),
                )
                // 用户自定义启动图: 异步解码按屏幕降采样, 就绪后覆盖默认插画;
                // 解码完成前短暂显示默认图属可接受的渐进呈现
                CustomSplashImage(Modifier.fillMaxSize(), serverBaseUrl = client.baseUrl)
                // 启动页底部居中版本号（浅灰, 不喧宾夺主）
                Text(
                    text = "v${app.aniplayer.BuildConfig.VERSION_NAME}",
                    style = MaterialTheme.typography.labelMedium,
                    color = Color(0xFFB9BEC6),
                    modifier = Modifier
                        .align(Alignment.BottomCenter)
                        .padding(bottom = 32.dp),
                )
            }
        }
    }
    }
}

@Composable
private fun CustomSplashImage(modifier: Modifier = Modifier, serverBaseUrl: String?) {
    val context = androidx.compose.ui.platform.LocalContext.current
    // 跟随主题：主题切换/主题启动图下载完成都会触发重新解析（自定义 > 随机/主题 > 默认）。
    val themeKey = app.aniplayer.ui.theme.ThemeState.paletteKey
    // 随机启动图：开启时本次冷启动随机选一套（进程内稳定）；自定义图优先于随机。
    val randomOn = app.aniplayer.platform.SplashImageStore.isRandomEnabled(context) &&
        !app.aniplayer.platform.SplashImageStore.isCustomActive(context)
    val effectiveKey = if (randomOn) app.aniplayer.platform.SplashImageStore.randomLaunchKey else themeKey
    val syncState = app.aniplayer.platform.SplashThemeSync.stateOf(effectiveKey)
    var bitmap by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
    // 只跟 status：download() 每 64KB 更新一次 progress，把 progress 放进 key 会在
    // 启动图下载期间反复重启本 effect（重复读盘/解码，且中途取消未完成的解码）。
    val window = androidx.compose.ui.platform.LocalWindowInfo.current.containerSize
    LaunchedEffect(effectiveKey, syncState.status, window) {
        if (window.width <= 0 || window.height <= 0) return@LaunchedEffect
        // hasTheme/activeFile 会触碰目录（含 mkdirs）；整段放 IO，避免启动首帧
        // 在 Main 上做文件系统调用（StrictMode 实测 DiskRead/DiskWrite violation）。
        bitmap = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
            val missingTheme = serverBaseUrl != null && effectiveKey.isNotEmpty() &&
                !app.aniplayer.platform.SplashImageStore.isCustomActive(context) &&
                !app.aniplayer.platform.SplashImageStore.hasTheme(context, effectiveKey)
            if (missingTheme && syncState.status == app.aniplayer.platform.SplashThemeSync.Status.Idle) {
                // 冷启动缺图：后台静默补下, 下次启动即为主题启动图。
                app.aniplayer.platform.SplashThemeSync.download(context, serverBaseUrl!!, effectiveKey)
            }
            app.aniplayer.platform.SplashImageStore.activeFile(context, effectiveKey)?.let { file ->
                app.aniplayer.platform.SplashImageStore.decodeFile(
                    file,
                    window.width,
                    window.height,
                )
            }
        }
    }
    bitmap?.let {
        Image(
            bitmap = it.asImageBitmap(),
            contentDescription = null,
            contentScale = ContentScale.Crop,
            modifier = modifier,
        )
    }
}

@Composable
private fun BrowserScaffold(
    tab: Int,
    onTabChange: (Int) -> Unit,
    tabStateHolder: androidx.compose.runtime.saveable.SaveableStateHolder,
    libraryUi: LibraryUiState,
    agentUi: AgentUiState,
    discoverMikan: Int?,
    onDiscoverMikanSelect: (Int) -> Unit,
    onDiscoverMikanConsumed: () -> Unit,
    discoverQuery: String?,
    onDiscoverQueryConsumed: () -> Unit,
    client: AniPlayerClient,
    user: app.aniplayer.shared.model.User,
    updater: app.aniplayer.platform.AppUpdater,
    onOpenDetail: (Int) -> Unit,
    onPlayResume: (app.aniplayer.shared.model.WatchProgress, app.aniplayer.shared.model.CatalogItem) -> Unit,
    onPlayRoom: (WatchRoom) -> Unit,
    onScanApprove: () -> Unit,
) {
    var taskAttentionCount by rememberSaveable { mutableIntStateOf(0) }
    val glass = ThemeState.liquidGlass

    // 底栏条目：玻璃 Dock 与原生底栏共用同一份内容。
    @Composable
    fun RowScope.BottomTabItems() {
        val scheme = MaterialTheme.colorScheme
        BottomTab.entries.forEach { entry ->
            val selected = tab == entry.ordinal
            val tabInteraction = remember { MutableInteractionSource() }
            val tabPressed by tabInteraction.collectIsPressedAsState()
            val tabScale by androidx.compose.animation.core.animateFloatAsState(
                targetValue = if (tabPressed) 0.94f else 1f,
                animationSpec = androidx.compose.animation.core.spring(
                    dampingRatio = androidx.compose.animation.core.Spring.DampingRatioMediumBouncy,
                    stiffness = androidx.compose.animation.core.Spring.StiffnessMediumLow,
                ),
                label = "tabScale",
            )
            val palette = ThemeState.palette
            val activeTint = if (!glass && palette.navActive != null) {
                app.aniplayer.ui.theme.readableOnColor(palette.navActive, scheme.secondary)
            } else {
                scheme.secondary
            }
            val inactiveTint = if (!glass && palette.navBg != null) {
                app.aniplayer.ui.theme.readableOnColor(palette.navBg, scheme.onSurfaceVariant, minContrast = 3.0f)
            } else {
                scheme.onSurfaceVariant
            }
            Box(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxHeight()
                    .graphicsLayer {
                        scaleX = tabScale
                        scaleY = tabScale
                    }
                    .selectable(
                        selected = selected,
                        role = Role.Tab,
                        interactionSource = tabInteraction,
                        indication = null,
                    ) { onTabChange(entry.ordinal) },
                contentAlignment = Alignment.Center,
            ) {
                Column(
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    Box {
                        Icon(
                            when (entry) {
                                BottomTab.LIBRARY -> if (selected) Icons.Default.VideoLibrary else Icons.Outlined.VideoLibrary
                                BottomTab.DISCOVER -> if (selected) Icons.Default.Explore else Icons.Outlined.Explore
                                BottomTab.AGENT -> AgentSparkle
                                BottomTab.TASKS -> Icons.Default.Download
                                BottomTab.ACCOUNT -> if (selected) Icons.Default.Person else Icons.Outlined.Person
                            },
                            contentDescription = entry.label,
                            tint = if (selected) activeTint else inactiveTint,
                            modifier = Modifier.size(22.dp),
                        )
                        if (entry == BottomTab.TASKS && taskAttentionCount > 0) {
                            Box(
                                Modifier
                                    .align(Alignment.TopEnd)
                                    .size(8.dp)
                                    .clip(CircleShape)
                                    .background(scheme.surface)
                                    .padding(1.dp)
                                    .clip(CircleShape)
                                    .background(scheme.error)
                                    .testTag("tasks-attention")
                                    .semantics { contentDescription = "$taskAttentionCount 项任务需要关注" },
                            )
                        }
                    }
                    Text(
                        entry.label,
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                        color = if (selected) activeTint else inactiveTint,
                    )
                }
            }
        }
    }

    // 玻璃开：滚动内容延伸到屏幕底部、胶囊 Dock 悬浮其上（液态玻璃的质感来源）；
    // 玻璃关：保持原生贴底栏，内容留白与旧 Scaffold 完全一致。
    // Pad / TV 宽屏：自动切换为左侧导航轨/大屏侧边栏，底部 Dock 清零释放观影空间。
    val adaptive = LocalAdaptiveLayout.current
    val glassSource = rememberGlassSource()
    // 视口全出血（内容可从 Dock 下方穿过），各页用 LocalDockBottom 自行留出底栏余量。
    val dockBottom = if (adaptive.useNavigationRail) {
        WindowInsets.navigationBars.asPaddingValues().calculateBottomPadding() + 12.dp
    } else {
        WindowInsets.navigationBars.asPaddingValues().calculateBottomPadding() +
            (if (glass) 88.dp else 60.dp)
    }

    @Composable
    fun TabContentHost() {
        androidx.compose.animation.AnimatedContent(
            targetState = tab,
            transitionSpec = {
                // Tab 切换滑动动画：切到右侧 Tab 时内容从右滑入，反之从左滑入
                val forward = targetState > initialState
                val enter = androidx.compose.animation.slideInHorizontally(
                    androidx.compose.animation.core.tween(220, easing = androidx.compose.animation.core.FastOutSlowInEasing),
                ) { full -> if (forward) full / 4 else -full / 4 } +
                    androidx.compose.animation.fadeIn(androidx.compose.animation.core.tween(200))
                val exit = androidx.compose.animation.slideOutHorizontally(
                    androidx.compose.animation.core.tween(200, easing = androidx.compose.animation.core.FastOutSlowInEasing),
                ) { full -> if (forward) -full / 4 else full / 4 } +
                    androidx.compose.animation.fadeOut(androidx.compose.animation.core.tween(150))
                enter togetherWith exit
            },
            label = "tab",
        ) { tabValue ->
            tabStateHolder.SaveableStateProvider(tabValue) {
                when (BottomTab.entries[tabValue]) {
                    BottomTab.LIBRARY -> LibraryScreen(client, user.username, onOpenDetail, onPlayResume, libraryUi, onDiscover = { onTabChange(BottomTab.DISCOVER.ordinal) })
                    BottomTab.AGENT -> androidx.compose.runtime.key(agentUi) { AgentScreen(
                        client = client,
                        user = user,
                        uiState = agentUi,
                        onOpenLocal = { onOpenDetail(it) },
                        onSelectMikan = { onDiscoverMikanSelect(it) },
                        onNavigateTab = { target ->
                            val nextTab = when (target) {
                                "library" -> BottomTab.LIBRARY.ordinal
                                "discover" -> BottomTab.DISCOVER.ordinal
                                "tasks" -> BottomTab.TASKS.ordinal
                                "account" -> BottomTab.ACCOUNT.ordinal
                                else -> null
                            }
                            if (nextTab != null) onTabChange(nextTab)
                        },
                    ) }
                    BottomTab.DISCOVER -> DiscoverScreen(
                        client = client,
                        user = user,
                        onPlayRoom = onPlayRoom,
                        onOpenLocal = { id ->
                            onOpenDetail(id)
                        },
                        externalMikan = discoverMikan,
                        onExternalMikanConsumed = onDiscoverMikanConsumed,
                        externalQuery = discoverQuery,
                        onExternalQueryConsumed = onDiscoverQueryConsumed,
                        modifier = Modifier,
                    )
                    BottomTab.TASKS -> key(user.id) {
                        TasksScreen(
                            client,
                            canViewRescue = user.isAdmin || user.permissions.contains("monitor.view"),
                            onAttentionCountChanged = { taskAttentionCount = it },
                        )
                    }
                    BottomTab.ACCOUNT -> AccountScreen(client, user, updater, onScanApprove) { client.logout() }
                }
            }
        }
    }

    if (adaptive.useNavigationRail) {
        val sideItems = BottomTab.entries.map { entry ->
            AdaptiveNavItem(
                ordinal = entry.ordinal,
                label = entry.label,
                icon = when (entry) {
                    BottomTab.LIBRARY -> Icons.Outlined.VideoLibrary
                    BottomTab.DISCOVER -> Icons.Outlined.Explore
                    BottomTab.AGENT -> AgentSparkle
                    BottomTab.TASKS -> Icons.Default.Download
                    BottomTab.ACCOUNT -> Icons.Outlined.Person
                },
                selectedIcon = when (entry) {
                    BottomTab.LIBRARY -> Icons.Default.VideoLibrary
                    BottomTab.DISCOVER -> Icons.Default.Explore
                    BottomTab.AGENT -> AgentSparkle
                    BottomTab.TASKS -> Icons.Default.Download
                    BottomTab.ACCOUNT -> Icons.Default.Person
                },
                attentionCount = if (entry == BottomTab.TASKS) taskAttentionCount else 0,
            )
        }
        CompositionLocalProvider(app.aniplayer.ui.theme.LocalDockBottom provides dockBottom) {
            Box(Modifier.fillMaxSize().pageAtmosphericBackdrop()) {
                Row(Modifier.fillMaxSize()) {
                    CompositionLocalProvider(LocalGlassSource provides glassSource) {
                        AdaptiveSideNavigation(
                            spec = adaptive,
                            items = sideItems,
                            selectedIndex = tab,
                            onSelect = onTabChange,
                        )
                    }
                    Box(Modifier.weight(1f).fillMaxHeight().recordGlassSource(glassSource)) {
                        TabContentHost()
                    }
                }
            }
        }
        return
    }

    // AnimatedContent 会销毁离开的 Tab 并丢弃其 saveable 注册表项：任务筛选、发现周几、
    // 我的页签/展开卡等 rememberSaveable 状态此前每次切 Tab 都被重置。用
    // SaveableStateHolder 按 Tab 保管，切回来即恢复（组合本身仍会重建，数据走缓存）。
    CompositionLocalProvider(app.aniplayer.ui.theme.LocalDockBottom provides dockBottom) {
    Box(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)) {
        Box(
            Modifier
                .fillMaxSize()
                .recordGlassSource(glassSource),
        ) {
            TabContentHost()
        }
        // 底栏：玻璃=悬浮胶囊 Dock；关闭=原生贴底栏。
        Box(Modifier.align(Alignment.BottomCenter).fillMaxWidth()) {
            if (glass) {
                CompositionLocalProvider(LocalGlassSource provides glassSource) {
                    Box(Modifier.windowInsetsPadding(WindowInsets.navigationBars).padding(horizontal = 16.dp, vertical = 10.dp)) {
                        GlassDock(selectedIndex = tab, itemCount = BottomTab.entries.size) { BottomTabItems() }
                    }
                }
            } else {
                val scheme = MaterialTheme.colorScheme
                val palette = ThemeState.palette
                val dark = scheme.surface.luminance() < 0.3f
                Surface(
                    color = palette.navBg ?: scheme.surface,
                    shadowElevation = if (dark) 0.dp else (4f * ThemeState.shadowScale()).dp,
                ) {
                    Column(Modifier.fillMaxWidth().navigationBarsPadding()) {
                        HorizontalDivider(
                            thickness = 0.5.dp,
                            color = palette.border ?: scheme.outlineVariant.copy(alpha = if (dark) 0.55f else 0.75f),
                        )
                        BoxWithConstraints(
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(60.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            val barWidth = minOf(maxWidth, 560.dp)
                            Box(Modifier.width(barWidth).fillMaxHeight()) {
                                val itemWidth = barWidth / BottomTab.entries.size
                                val indicatorX by animateDpAsState(
                                    targetValue = itemWidth * tab,
                                    animationSpec = spring(dampingRatio = 0.82f, stiffness = 620f),
                                    label = "barSelection",
                                )
                                val density = androidx.compose.ui.platform.LocalDensity.current
                                val pillShape = RoundedCornerShape(ThemeState.buttonRadius(18f))
                                Box(
                                    Modifier
                                        .graphicsLayer { translationX = with(density) { indicatorX.toPx() } }
                                        .width(itemWidth)
                                        .fillMaxHeight()
                                        .padding(horizontal = 6.dp, vertical = 6.dp)
                                        .clip(pillShape)
                                        .background(palette.navActive ?: scheme.primaryContainer.copy(alpha = if (dark) 0.55f else 0.62f)),
                                )
                                Row(
                                    modifier = Modifier.fillMaxSize(),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    BottomTabItems()
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    }
}

@Composable
internal fun LoginScreen(
    submitting: Boolean,
    initialServerUrl: String,
    initialUsername: String,
    error: String?,
    onSubmit: (serverUrl: String, username: String, password: String, remember: Boolean) -> Unit,
    onQrLogin: (() -> Unit)? = null,
    savedAccounts: List<app.aniplayer.platform.SavedAccountsStore.SavedAccount> = emptyList(),
    onRemoveAccount: ((app.aniplayer.platform.SavedAccountsStore.SavedAccount) -> Unit)? = null,
    /** 解密已存密码（仅供提交使用；返回值不得落入任何可展示/可复制的状态）。 */
    resolvePassword: ((app.aniplayer.platform.SavedAccountsStore.SavedAccount) -> String?)? = null,
    /** 邮箱验证码登录: 请求发送登录验证码。 */
    onEmailCode: ((serverUrl: String, email: String) -> Unit)? = null,
    /** 邮箱验证码登录: 提交验证码完成登录。 */
    onEmailLogin: ((serverUrl: String, email: String, code: String) -> Unit)? = null,
    /** 邮箱登录/发码失败的错误文案（由调用方设置与清除）。 */
    emailError: String? = null,
    /** 服务端是否允许访客只读浏览。 */
    guestEnabled: Boolean = false,
    /** 访客只读浏览登录回调。 */
    onGuestLogin: ((serverUrl: String) -> Unit)? = null,
    /** 邀请码注册发码回调。 */
    onRegisterEmailCode: ((serverUrl: String, inviteCode: String, email: String) -> Unit)? = null,
    /** 邀请码注册提交回调。 */
    onRegisterSubmit: ((serverUrl: String, inviteCode: String, email: String, code: String, username: String, password: String) -> Unit)? = null,
) {
    val scheme = MaterialTheme.colorScheme
    val dark = scheme.surface.luminance() < 0.3f
    val fieldColors = OutlinedTextFieldDefaults.colors(
        focusedBorderColor = scheme.secondary,
        unfocusedBorderColor = scheme.outlineVariant.copy(alpha = if (dark) 0.55f else 0.78f),
        focusedContainerColor = scheme.surface,
        unfocusedContainerColor = scheme.surface,
        disabledContainerColor = scheme.surface.copy(alpha = 0.6f),
        focusedLabelColor = scheme.secondary,
        cursorColor = scheme.secondary,
    )
    var serverUrl by rememberSaveable(initialServerUrl) { mutableStateOf(initialServerUrl) }
    var serverError by remember { mutableStateOf<String?>(null) }
    var username by rememberSaveable(initialUsername) { mutableStateOf(initialUsername) }
    var password by remember { mutableStateOf("") }
    var passwordVisible by remember { mutableStateOf(false) }
    // 邮箱验证码登录（仅已绑定邮箱的账户可用）与邀请码注册模式切换。
    var codeMode by rememberSaveable { mutableStateOf(false) }
    var registerMode by rememberSaveable { mutableStateOf(false) }
    var loginEmail by rememberSaveable { mutableStateOf("") }
    var loginCode by remember { mutableStateOf("") }
    var inviteCode by rememberSaveable { mutableStateOf("") }
    // 发送冷却：点击发码即置 60s（与服务端同账号 60s 冷却对齐）。
    // 请求进行中的忙态由 submitting（父层 emailBusy）驱动——本地同步置位再
    // 复位对重组不可见（回调是异步的），「发送中」因此从不显示。
    var codeCountdown by remember { mutableIntStateOf(0) }
    LaunchedEffect(codeCountdown) {
        while (codeCountdown > 0) {
            kotlinx.coroutines.delay(1000)
            codeCountdown -= 1
        }
    }
    // 选中的已存账户：密码不回填输入框（不可见/不可复制）, 提交瞬间才解析。
    var selectedAccount by remember { mutableStateOf<app.aniplayer.platform.SavedAccountsStore.SavedAccount?>(null) }
    var rememberAccount by rememberSaveable { mutableStateOf(true) }
    val submit = {
        if (!submitting) {
            val addressError = AniPlayerApi.serverAddressError(serverUrl, BuildConfig.DEBUG)
            if (addressError != null) {
                serverError = addressError
            } else {
                serverError = null
                val effective = password.ifEmpty {
                    selectedAccount
                        ?.takeIf { it.server == serverUrl.trim() && it.username == username.trim() }
                        ?.let { account -> resolvePassword?.invoke(account) }
                    .orEmpty()
                }
                onSubmit(serverUrl, username, effective, rememberAccount)
            }
        }
    }
    val adaptive = rememberAdaptiveLayoutSpec()
    BoxWithConstraints(Modifier.fillMaxSize().pageAtmosphericBackdrop().safeDrawingPadding().imePadding()) {
    val pagePadding = if (maxWidth < 380.dp) 16.dp else adaptive.pageHorizontalPadding

    @Composable
    fun HeroBlock(heroHeight: androidx.compose.ui.unit.Dp, showQuickQr: Boolean) {
        // 素材：login_hero.png（本地绘图技能生成，打包进 APK 确保离线可用）。
        val heroShape = RoundedCornerShape(24.dp)
        Box(
            Modifier
                .fillMaxWidth()
                .padding(bottom = 20.dp)
                .height(heroHeight)
                .shadow(if (dark) 0.dp else 6.dp, heroShape, clip = false)
                .clip(heroShape)
                .border(0.75.dp, scheme.outlineVariant.copy(alpha = 0.55f), heroShape),
        ) {
            Image(
                painter = painterResource(app.aniplayer.R.drawable.login_hero),
                contentDescription = null,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
            )
            Box(
                Modifier
                    .fillMaxSize()
                    .background(
                        Brush.verticalGradient(
                            0f to Color.Transparent,
                            0.65f to Color.Transparent,
                            1f to Color.Black.copy(alpha = 0.28f),
                        ),
                    ),
            )
        }
        Text("AniPlayer", style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Bold, color = scheme.onSurface)
        Text(
            if (adaptive.isTv) "电视大屏观影 · 推荐用手机扫码免输入登录"
            else if (adaptive.isPad) "平板宽屏观影 · 登录后继续观看你的媒体库"
            else "登录后继续观看你的媒体库",
            style = MaterialTheme.typography.bodyMedium,
            color = scheme.onSurfaceVariant,
            modifier = Modifier.padding(top = 4.dp),
        )
        if (showQuickQr && onQrLogin != null) {
            Spacer(Modifier.height(18.dp))
            Button(
                shape = RoundedCornerShape(16.dp),
                onClick = onQrLogin,
                modifier = Modifier
                    .fillMaxWidth()
                    .height(52.dp)
                    .tvFocusHighlight(RoundedCornerShape(16.dp)),
            ) {
                Icon(Icons.Default.QrCode2, null, modifier = Modifier.size(20.dp))
                Text("通过其他设备扫码登录", fontWeight = FontWeight.Bold, modifier = Modifier.padding(start = 8.dp))
            }
        }
    }

    @Composable
    fun FormBlock(includeQrButton: Boolean) {
        OutlinedTextField(
            colors = fieldColors,
            value = serverUrl, onValueChange = { serverUrl = it }, label = { Text("服务器地址") },
            leadingIcon = { Icon(Icons.Default.Dns, null, tint = scheme.secondary.copy(alpha = 0.8f), modifier = Modifier.size(20.dp)) },
            shape = RoundedCornerShape(16.dp),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Next),
            enabled = !submitting, singleLine = true, modifier = Modifier.fillMaxWidth().testTag("login-server"),
        )
        Spacer(Modifier.height(12.dp))
        if (registerMode) {
            OutlinedTextField(
                colors = fieldColors,
                value = inviteCode, onValueChange = { inviteCode = it }, label = { Text("邀请码") },
                leadingIcon = { Icon(Icons.Default.Pin, null, tint = scheme.secondary.copy(alpha = 0.8f), modifier = Modifier.size(20.dp)) },
                shape = RoundedCornerShape(16.dp),
                enabled = !submitting, singleLine = true, modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                colors = fieldColors,
                value = loginEmail, onValueChange = { loginEmail = it }, label = { Text("注册邮箱") },
                leadingIcon = { Icon(Icons.Default.MailOutline, null, tint = scheme.secondary.copy(alpha = 0.8f), modifier = Modifier.size(20.dp)) },
                shape = RoundedCornerShape(16.dp),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email, imeAction = ImeAction.Next),
                enabled = !submitting, singleLine = true, modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                colors = fieldColors,
                value = loginCode,
                onValueChange = { loginCode = it.filter(Char::isDigit).take(6) },
                label = { Text("6 位邮箱验证码") },
                leadingIcon = { Icon(Icons.Default.Pin, null, tint = scheme.secondary.copy(alpha = 0.8f), modifier = Modifier.size(20.dp)) },
                shape = RoundedCornerShape(16.dp),
                enabled = !submitting, singleLine = true,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next),
                trailingIcon = {
                    androidx.compose.material3.TextButton(
                        colors = ButtonDefaults.textButtonColors(contentColor = scheme.secondary),
                        enabled = !submitting && codeCountdown == 0 && inviteCode.isNotBlank() && loginEmail.contains("@"),
                        onClick = {
                            codeCountdown = 60
                            onRegisterEmailCode?.invoke(serverUrl, inviteCode.trim(), loginEmail.trim())
                        },
                    ) { Text(if (submitting) "发送中" else if (codeCountdown > 0) "${codeCountdown}s 后重发" else "获取验证码") }
                },
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                colors = fieldColors,
                value = username, onValueChange = { username = it }, label = { Text("用户名") },
                leadingIcon = { Icon(Icons.Default.PersonOutline, null, tint = scheme.secondary.copy(alpha = 0.8f), modifier = Modifier.size(20.dp)) },
                shape = RoundedCornerShape(16.dp),
                enabled = !submitting, singleLine = true, modifier = Modifier.fillMaxWidth().testTag("login-username"),
            )
            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                colors = fieldColors,
                value = password, onValueChange = { password = it }, label = { Text("设置密码（至少 8 位）") },
                leadingIcon = { Icon(Icons.Default.Lock, null, tint = scheme.secondary.copy(alpha = 0.8f), modifier = Modifier.size(20.dp)) },
                trailingIcon = {
                    IconButton(onClick = { passwordVisible = !passwordVisible }, enabled = !submitting) {
                        Icon(
                            if (passwordVisible) Icons.Default.VisibilityOff else Icons.Default.Visibility,
                            contentDescription = if (passwordVisible) "隐藏密码" else "显示密码",
                            tint = scheme.onSurfaceVariant,
                            modifier = Modifier.size(20.dp),
                        )
                    }
                },
                shape = RoundedCornerShape(16.dp),
                visualTransformation = if (passwordVisible) VisualTransformation.None else PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                enabled = !submitting, singleLine = true, modifier = Modifier.fillMaxWidth().testTag("login-password"),
            )
        } else if (codeMode) {
            OutlinedTextField(
                colors = fieldColors,
                value = loginEmail, onValueChange = { loginEmail = it }, label = { Text("已绑定的邮箱") },
                leadingIcon = { Icon(Icons.Default.MailOutline, null, tint = scheme.secondary.copy(alpha = 0.8f), modifier = Modifier.size(20.dp)) },
                shape = RoundedCornerShape(16.dp),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email, imeAction = ImeAction.Next),
                enabled = !submitting, singleLine = true, modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                colors = fieldColors,
                value = loginCode,
                onValueChange = { loginCode = it.filter(Char::isDigit).take(6) },
                label = { Text("6 位验证码") },
                leadingIcon = { Icon(Icons.Default.Pin, null, tint = scheme.secondary.copy(alpha = 0.8f), modifier = Modifier.size(20.dp)) },
                shape = RoundedCornerShape(16.dp),
                enabled = !submitting, singleLine = true,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { onEmailLogin?.invoke(serverUrl, loginEmail.trim(), loginCode.trim()) }),
                trailingIcon = {
                    androidx.compose.material3.TextButton(
                        colors = ButtonDefaults.textButtonColors(contentColor = scheme.secondary),
                        enabled = !submitting && codeCountdown == 0 && loginEmail.contains("@"),
                        onClick = { codeCountdown = 60; onEmailCode?.invoke(serverUrl, loginEmail.trim()) },
                    ) { Text(if (submitting) "发送中" else if (codeCountdown > 0) "${codeCountdown}s 后重发" else "获取验证码") }
                },
                modifier = Modifier.fillMaxWidth(),
            )
        } else {
            OutlinedTextField(
                colors = fieldColors,
                value = username, onValueChange = { username = it }, label = { Text("用户名") },
                leadingIcon = { Icon(Icons.Default.PersonOutline, null, tint = scheme.secondary.copy(alpha = 0.8f), modifier = Modifier.size(20.dp)) },
                shape = RoundedCornerShape(16.dp),
                enabled = !submitting, singleLine = true, modifier = Modifier.fillMaxWidth().testTag("login-username"),
            )
            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                colors = fieldColors,
                value = password, onValueChange = { password = it }, label = { Text("密码") },
                leadingIcon = { Icon(Icons.Default.Lock, null, tint = scheme.secondary.copy(alpha = 0.8f), modifier = Modifier.size(20.dp)) },
                trailingIcon = {
                    IconButton(onClick = { passwordVisible = !passwordVisible }, enabled = !submitting) {
                        Icon(
                            if (passwordVisible) Icons.Default.VisibilityOff else Icons.Default.Visibility,
                            contentDescription = if (passwordVisible) "隐藏密码" else "显示密码",
                            tint = scheme.onSurfaceVariant,
                            modifier = Modifier.size(20.dp),
                        )
                    }
                },
                shape = RoundedCornerShape(16.dp),
                visualTransformation = if (passwordVisible) VisualTransformation.None else PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { submit() }),
                enabled = !submitting, singleLine = true, modifier = Modifier.fillMaxWidth().testTag("login-password"),
            )
        }
        if (savedAccounts.isNotEmpty()) {
            Spacer(Modifier.height(14.dp))
            Text(
                "使用已保存的账户一键登录（点账户即登录）",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Spacer(Modifier.height(8.dp))
            savedAccounts.forEach { account ->
                val selected = selectedAccount == account &&
                    account.server == serverUrl.trim() && account.username == username.trim()
                app.aniplayer.ui.theme.GlassSurface(
                    cornerRadius = 18.dp,
                    fallbackColor = if (selected) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceVariant,
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 3.dp)
                        .clickable(enabled = !submitting) {
                            // 一键登录：直接用存储密码提交（解密仅在提交瞬间发生）。
                            selectedAccount = account
                            serverUrl = account.server
                            username = account.username
                            password = ""
                            serverError = null
                            val stored = resolvePassword?.invoke(account)
                            if (stored != null) {
                                onSubmit(account.server, account.username, stored, rememberAccount)
                            } else {
                                serverError = "已存凭据无法解密，请重新输入密码登录以更新"
                            }
                        },
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(horizontal = 12.dp, vertical = 9.dp)) {
                        Icon(
                            if (selected) Icons.Default.Person else Icons.Default.PersonOutline,
                            null,
                            tint = if (selected) MaterialTheme.colorScheme.onPrimaryContainer else MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.size(18.dp),
                        )
                        Column(Modifier.weight(1f).padding(start = 10.dp)) {
                            Text(account.username, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold)
                            Text(
                                account.server.removePrefix("https://").removePrefix("http://"),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        if (selected) {
                            Icon(Icons.Default.Check, "已选择", tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(18.dp))
                        }
                        if (onRemoveAccount != null) {
                            IconButton(onClick = {
                                if (selectedAccount == account) selectedAccount = null
                                onRemoveAccount(account)
                            }, enabled = !submitting) {
                                Icon(Icons.Default.DeleteOutline, "删除账户 ${account.username}", tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(18.dp))
                            }
                        }
                    }
                }
            }
        }
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier
                .fillMaxWidth()
                .padding(top = 12.dp)
                .heightIn(min = 48.dp)
                .clickable(enabled = !submitting) { rememberAccount = !rememberAccount },
        ) {
            androidx.compose.material3.Checkbox(
                checked = rememberAccount,
                onCheckedChange = { if (!submitting) rememberAccount = it },
                enabled = !submitting,
                modifier = Modifier.size(48.dp),
            )
            Text(
                "记住此账户（密码加密后保存到本机）",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        serverError?.let { Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(top = 12.dp)) }
        error?.let { Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(top = 12.dp)) }
        Button(
            shape = RoundedCornerShape(16.dp),
            onClick = {
                when {
                    registerMode -> onRegisterSubmit?.invoke(
                        serverUrl,
                        inviteCode.trim(),
                        loginEmail.trim(),
                        loginCode.trim(),
                        username.trim(),
                        password,
                    )
                    codeMode -> onEmailLogin?.invoke(serverUrl, loginEmail.trim(), loginCode.trim())
                    else -> submit()
                }
            },
            enabled = !submitting && when {
                registerMode -> inviteCode.isNotBlank() && loginEmail.contains("@") && loginCode.trim().length == 6 && username.isNotBlank() && password.length >= 8
                codeMode -> loginEmail.contains("@") && loginCode.trim().length == 6
                else -> true
            },
            elevation = ButtonDefaults.buttonElevation(defaultElevation = if (dark) 0.dp else 2.dp),
            modifier = Modifier.fillMaxWidth().padding(top = 18.dp).height(52.dp).testTag("login-submit"),
        ) {
            if (submitting) {
                CircularProgressIndicator(Modifier.size(22.dp), color = scheme.onPrimary, strokeWidth = 2.dp)
            } else {
                Text(
                    when {
                        registerMode -> "注册并登录"
                        codeMode -> "使用验证码登录"
                        else -> "登录"
                    },
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                )
            }
        }
        androidx.compose.material3.OutlinedButton(
            shape = RoundedCornerShape(16.dp),
            border = cardHairlineBorder(0.75f),
            colors = ButtonDefaults.outlinedButtonColors(
                containerColor = scheme.surfaceContainerLow.copy(alpha = 0.85f),
                contentColor = scheme.secondary,
            ),
            onClick = {
                if (registerMode) {
                    registerMode = false
                    codeMode = false
                } else {
                    codeMode = !codeMode
                }
                serverError = null
            },
            modifier = Modifier.fillMaxWidth().padding(top = 10.dp).heightIn(min = 48.dp),
        ) {
            Text(if (codeMode || registerMode) "使用密码登录" else "使用邮箱验证码登录", fontWeight = FontWeight.SemiBold)
        }
        emailError?.let { message ->
            if (codeMode || registerMode || guestEnabled) {
                Text(message, color = scheme.error, style = MaterialTheme.typography.labelMedium, modifier = Modifier.padding(top = 8.dp))
            }
        }
        if (onRegisterSubmit != null) {
            androidx.compose.material3.OutlinedButton(
                shape = RoundedCornerShape(16.dp),
                border = cardHairlineBorder(0.75f),
                colors = ButtonDefaults.outlinedButtonColors(
                    containerColor = scheme.surfaceContainerLow.copy(alpha = 0.85f),
                    contentColor = scheme.secondary,
                ),
                onClick = {
                    registerMode = !registerMode
                    codeMode = false
                    serverError = null
                },
                modifier = Modifier.fillMaxWidth().padding(top = 10.dp).heightIn(min = 48.dp),
            ) {
                Text(if (registerMode) "已有账号，返回登录" else "使用邀请码注册", fontWeight = FontWeight.SemiBold)
            }
        }
        if (guestEnabled && onGuestLogin != null) {
            androidx.compose.material3.OutlinedButton(
                shape = RoundedCornerShape(16.dp),
                border = cardHairlineBorder(0.75f),
                colors = ButtonDefaults.outlinedButtonColors(
                    containerColor = scheme.surfaceContainerLow.copy(alpha = 0.85f),
                    contentColor = scheme.onSurface,
                ),
                enabled = !submitting,
                onClick = { onGuestLogin(serverUrl) },
                modifier = Modifier.fillMaxWidth().padding(top = 10.dp).heightIn(min = 48.dp),
            ) {
                Text("访客登录（仅观看）", fontWeight = FontWeight.SemiBold)
            }
        }
        if (includeQrButton && onQrLogin != null) {
            androidx.compose.material3.OutlinedButton(
                shape = RoundedCornerShape(16.dp),
                border = cardHairlineBorder(0.75f),
                colors = ButtonDefaults.outlinedButtonColors(
                    containerColor = scheme.surfaceContainerLow.copy(alpha = 0.85f),
                    contentColor = scheme.secondary,
                ),
                onClick = onQrLogin,
                modifier = Modifier.fillMaxWidth().padding(top = 10.dp).heightIn(min = 48.dp),
            ) {
                Icon(Icons.Default.QrCode2, null, modifier = Modifier.size(18.dp))
                Text("通过其他设备扫码登录", fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(start = 8.dp))
            }
        }
        val credentialNotice = if (rememberAccount) {
            "登录成功后，密码经本机安全硬件加密保存，只能用于自动登录——不可查看、不可复制，只能删除或覆盖。"
        } else if (serverUrl.trim().startsWith("https://")) {
            "密码仅用于本次 HTTPS 登录，不会保存到设备。"
        } else {
            "密码仅发送到所填写的服务器，不会保存到设备。"
        }
        Text(
            credentialNotice, style = MaterialTheme.typography.bodySmall,
            color = scheme.onSurfaceVariant, modifier = Modifier.padding(top = 14.dp),
        )
    }

    if (adaptive.twoPaneLogin) {
        Row(
            modifier = Modifier
                .align(Alignment.Center)
                .widthIn(max = 1040.dp)
                .fillMaxWidth()
                .padding(horizontal = pagePadding, vertical = 20.dp)
                .testTag("login-two-pane"),
            horizontalArrangement = Arrangement.spacedBy(28.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(
                modifier = Modifier
                    .weight(0.44f)
                    .verticalScroll(rememberScrollState()),
            ) {
                HeroBlock(heroHeight = if (adaptive.isTv) 210.dp else 240.dp, showQuickQr = true)
            }
            GlassCard(
                modifier = Modifier.weight(0.56f),
            ) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .verticalScroll(rememberScrollState())
                        .padding(22.dp),
                ) {
                    FormBlock(includeQrButton = false)
                }
            }
        }
    } else {
        Column(
            Modifier
                .align(Alignment.Center)
                .widthIn(max = 520.dp)
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = pagePadding, vertical = 20.dp),
            verticalArrangement = Arrangement.spacedBy(0.dp),
        ) {
            HeroBlock(heroHeight = 180.dp, showQuickQr = false)
            Spacer(Modifier.height(22.dp))
            FormBlock(includeQrButton = true)
        }
    }
    }
}

@Composable
private fun CenteredProgress(text: String) = Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
    Column(horizontalAlignment = Alignment.CenterHorizontally) {
        CircularProgressIndicator()
        Text(text, modifier = Modifier.padding(top = 12.dp))
    }
}
