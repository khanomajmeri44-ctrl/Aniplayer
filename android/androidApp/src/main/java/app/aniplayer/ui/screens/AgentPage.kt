package app.aniplayer.ui.screens

import app.aniplayer.shared.store.AuthViewState

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.Base64
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.asPaddingValues
import androidx.compose.ui.unit.coerceAtLeast
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.AddPhotoAlternate
import androidx.compose.material.icons.filled.ArrowUpward
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.NightsStay
import androidx.compose.material.icons.filled.Psychology
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.VideoLibrary
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.TextButton
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.luminance
import app.aniplayer.ui.components.HeaderCircleButton
import app.aniplayer.ui.components.SoftIconBadge
import app.aniplayer.ui.components.cardHairlineBorder
import app.aniplayer.ui.components.pressScale
import app.aniplayer.ui.components.tvFocusHighlight
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Button
import app.aniplayer.ui.theme.GlassModalBottomSheet as ModalBottomSheet
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionInRoot
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.graphics.layer.drawLayer
import androidx.compose.ui.graphics.rememberGraphicsLayer
import androidx.compose.ui.draw.drawBehind
import app.aniplayer.ui.theme.*
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.testTag
import app.aniplayer.ui.components.agentui.AgentInternalRoute
import app.aniplayer.ui.components.agentui.AgentLiveRunPanel
import app.aniplayer.ui.components.agentui.AgentMemorySheet
import app.aniplayer.ui.components.agentui.AgentMessageDetailsSection
import app.aniplayer.ui.components.agentui.AgentUiActionHandlers
import app.aniplayer.ui.components.agentui.AgentUiArtifactList
import app.aniplayer.ui.components.agentui.parseAgentInternalRoute
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.AgentApproval
import app.aniplayer.shared.model.AgentCandidate
import app.aniplayer.shared.model.AgentMessage
import app.aniplayer.shared.model.AgentMessagePayload
import app.aniplayer.shared.model.AgentRun
import app.aniplayer.shared.model.AgentSearchRequest
import app.aniplayer.shared.model.AgentVisionCapability
import app.aniplayer.shared.model.User
import app.aniplayer.ui.components.EmptyState
import app.aniplayer.ui.theme.LightBlue
import coil3.compose.AsyncImage
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream
import java.util.UUID
import kotlin.math.max
import kotlin.math.roundToInt

private val RUNNING_AGENT_STATES = setOf("queued", "planning", "researching", "composing")

/**
 * 同一会话内是否应跟随到底部：仅在用户停留在最后两条内时滚动，
 * 上翻阅读历史时新消息/轮询不得把人拽回底部。列表尚未布局（total=0 或
 * 无可见项）时视为跟随。切换会话不适用本判定——那必须定位到最新。
 */
internal fun agentListNearBottom(totalItemsCount: Int, lastVisibleIndex: Int): Boolean =
    totalItemsCount == 0 || lastVisibleIndex < 0 || lastVisibleIndex >= totalItemsCount - 2

/** AI 找番跨 Tab 状态：线程与运行 id 提升到页面切换动画之外，切 Tab/去播放页回来不丢会话。 */
class AgentUiState {
    var threadId by mutableStateOf("")
    var runId by mutableStateOf("")
    var draft by mutableStateOf("")
    val attachedImages = mutableStateListOf<String>()

    // —— 以下状态提升到 App 层(AniPlayerApp 持有本对象, 跨 Tab 存活) ——
    // 切 Tab 会销毁界面级 remember 并取消 rememberCoroutineScope:
    // 不提升会出现「发送中的请求被打断(新线程上下文丢失)」「回来对话内容被清空」。
    val messages = mutableStateListOf<AgentMessage>()
    var run by mutableStateOf<AgentRun?>(null)
    var error by mutableStateOf("")
    val confirmedActions = mutableStateListOf<String>()
    /** 已定位到最新一条的会话 id：切 Tab 重建界面后仍能区分「换会话」与「同会话新增」。 */
    var followedThreadId by mutableStateOf<String?>(null)

    /** App 生命周期作用域：发送/确认等跨 Tab 请求用它, 不随界面切换取消。 */
    private val lifetime = SupervisorJob()
    val scope = CoroutineScope(lifetime + Dispatchers.Main.immediate)
    fun close() = lifetime.cancel()
    var submitting by mutableStateOf(false)
    var generation by mutableStateOf(0)
    var paused by mutableStateOf(false)
    var retry by mutableStateOf<AgentSearchRequest?>(null)

    fun clearConversation() {
        generation++
        draft = ""
        paused = false
        retry = null
        threadId = ""
        runId = ""
        run = null
        messages.clear()
        attachedImages.clear()
        error = ""
    }

    fun pollFailed(expected: String, failures: Int): Boolean {
        if (expected != runId || !busy) return true
        if (failures < 5) return false
        paused = true
        error = "连续获取进度失败，后台任务可能仍在运行。"
        return true
    }

    val busy: Boolean get() = !paused && run?.status in RUNNING_AGENT_STATES
}

private data class AgentSuggestion(val title: String, val prompt: String)

private val AGENT_SUGGESTIONS = listOf(
    AgentSuggestion("找一部今晚能看的", "推荐近五年已完结的轻松恋爱喜剧，评分 7 分以上，先给我 3 部。"),
    AgentSuggestion("从喜欢的作品出发", "我喜欢《葬送的芙莉莲》，想找氛围相近、适合慢慢看的动画。"),
    AgentSuggestion("看看自己的片库", "只看本地片库，有哪些适合周末看的治愈动画？"),
    AgentSuggestion("比较再决定", "你可以怎样帮我比较几部动画，并找到合适的字幕资源？"),
)

/**
 * AI 找番独立页（与网页 /agent 同构）：ChatGPT 手机端式对话布局 +
 * 本项目淡蓝设计语言（吉祥物头像/主色气泡/圆角卡片）。
 * 会话延续 / 历史会话 / 运行轮询 / 候选卡确认下载 / 取消与错误恢复。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AgentScreen(
    client: AniPlayerClient,
    user: User,
    uiState: AgentUiState = remember { AgentUiState() },
    onOpenLocal: (Int) -> Unit = {},
    onSelectMikan: (Int) -> Unit = {},
    onNavigateTab: (String) -> Unit = {},
) {
    val allowed = user.isAdmin || user.permissions.contains("agent.use")
    if (!allowed) {
        EmptyState(
            "暂时没有小寻权限",
            modifier = Modifier.fillMaxSize(),
            illustrationRes = app.aniplayer.R.drawable.ai_mascot,
        )
        return
    }

    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val uriHandler = LocalUriHandler.current
    val adaptive = LocalAdaptiveLayout.current
    val pagePadding = adaptive.pageHorizontalPadding
    val canSubscribe = user.isAdmin || user.permissions.contains("subscription.create")
    val canManageQuark = user.isAdmin || user.permissions.contains("quark.manage")
    val canDeleteDownload = user.isAdmin || user.permissions.contains("download.replace")
    // 状态挂在 AgentUiState(App 层)：切 Tab 回来消息与运行状态原样保留。
    val messages = uiState.messages
    val visibleMessages = messages.filter { it.payload?.followup != true && it.payload?.hidden != true }
    val attachedImages = uiState.attachedImages
    var run by uiState::run
    var historyOpen by remember { mutableStateOf(false) }
    var memoryOpen by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf("") }
    var submitting by uiState::submitting
    var error by uiState::error
    var vision by remember(client) { mutableStateOf<AgentVisionCapability?>(null) }
    var encodingImage by remember { mutableStateOf(false) }
    val confirmedActions = uiState.confirmedActions
    val listState = rememberLazyListState()
    val busy = uiState.busy || submitting

    LaunchedEffect(client) {
        runCatching { client.services.agentVision() }.onSuccess { vision = it }
    }

    LaunchedEffect(notice) {
        if (notice.isNotBlank()) {
            delay(3_200)
            notice = ""
        }
    }

    fun copyToClipboard(text: String, silentNotice: Boolean = false) {
        runCatching {
            val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
            cm?.setPrimaryClip(ClipData.newPlainText("小寻回答", text))
            if (!silentNotice) notice = "已复制到剪贴板。"
        }.onFailure {
            if (!silentNotice) notice = "复制未成功，可以长按选中文字手动复制。"
        }
    }

    var pickerGeneration by remember { mutableStateOf(-1) }
    val imagePicker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (pickerGeneration != uiState.generation || uri == null || attachedImages.size >= 3) return@rememberLauncherForActivityResult
        scope.launch {
            val generation = pickerGeneration
            encodingImage = true
            runCatching {
                withContext(Dispatchers.IO) { encodeAgentImageUri(context, uri) }
            }.onSuccess { dataUrl ->
                if (generation != uiState.generation) return@onSuccess
                if (attachedImages.size < 3) attachedImages.add(dataUrl)
                error = ""
            }.onFailure {
                if (generation == uiState.generation) error = it.message ?: "读取图片失败，请换一张尝试"
            }
            encodingImage = false
        }
    }

    // 运行状态轮询：STARTED 门控（与任务/发现页一致）——退后台停止打点，
    // 流式回答或流式 UI 生成期间加密至 900ms，常规 1.5s，回前台立即补拉。
    val runPollOwner = androidx.lifecycle.compose.LocalLifecycleOwner.current
    var budget by remember(client, user.id) { mutableStateOf("") }
    LaunchedEffect(runPollOwner, run?.status) {
        runPollOwner.repeatOnLifecycle(androidx.lifecycle.Lifecycle.State.STARTED) {
            while (isActive) {
                runCatching { client.services.agentBalance() }.onSuccess {
                    budget = "今日 Token " + (it.remaining?.let { left -> "剩余 $left" } ?: "不限量")
                }
                delay(30_000L)
            }
        }
    }
    LaunchedEffect(uiState.runId, uiState.paused, runPollOwner) {
        val polling = uiState.runId
        if (polling.isBlank() || !uiState.busy) return@LaunchedEffect
        runPollOwner.repeatOnLifecycle(androidx.lifecycle.Lifecycle.State.STARTED) {
            var misses = 0
            while (isActive) {
                var finished = false
                var fastPoll = false
                runCatching { client.services.agentRun(polling) }
                    .onSuccess { payload ->
                        if (!isActive || polling != uiState.runId) return@onSuccess
                        misses = 0
                        run = payload.run
                        finished = payload.run.status !in RUNNING_AGENT_STATES
                        fastPoll = !payload.run.result?.streamAnswer.isNullOrBlank() ||
                            !payload.run.result?.uiStream?.arguments.isNullOrBlank()
                    }
                    .onFailure {
                        if (!isActive) return@onFailure
                        finished = uiState.pollFailed(polling, ++misses)
                    }
                if (finished) return@repeatOnLifecycle
                delay(if (fastPoll) 900L else 1500L)
            }
        }
    }
    // 运行结束（或进入会话）时拉全量消息；若会话仍有进行中的 latest_run 自动续接轮询
    LaunchedEffect(uiState.threadId, uiState.generation, run?.status) {
        if (uiState.threadId.isBlank()) return@LaunchedEffect
        val status = run?.status
        if (status == null || status !in RUNNING_AGENT_STATES) {
            val generation = uiState.generation
            runCatching { client.services.agentThread(uiState.threadId) }
                .onSuccess { payload ->
                    if (!isActive || generation != uiState.generation || submitting) return@onSuccess
                    messages.clear()
                    messages.addAll(payload.messages)
                    val activeLatest = payload.latestRun?.takeIf { it.status in RUNNING_AGENT_STATES }
                    if (activeLatest != null && uiState.runId != activeLatest.id) {
                        uiState.runId = activeLatest.id
                        run = activeLatest
                    }
                }.onFailure {
                    if (isActive && generation == uiState.generation) error = it.message ?: "获取会话失败"
                }
        }
    }
    // 打开/切换会话必须落到最新一条（与历史行为一致）；同一会话内的新增消息/流式输出
    // 只在用户停留在列表底部附近时跟随，上翻阅读旧消息时不被拽回底部。
    LaunchedEffect(
        visibleMessages.size,
        run?.status,
        busy,
        uiState.threadId,
        run?.result?.streamAnswer?.length,
        run?.result?.ui?.size,
        run?.result?.uiStream?.arguments?.length,
        run?.result?.log?.size,
    ) {
        val count = visibleMessages.size + if (busy) 1 else 0
        if (count <= 0) return@LaunchedEffect
        val threadChanged = uiState.followedThreadId != uiState.threadId
        uiState.followedThreadId = uiState.threadId
        val layout = listState.layoutInfo
        val lastVisible = layout.visibleItemsInfo.lastOrNull()?.index ?: -1
        if (threadChanged || agentListNearBottom(layout.totalItemsCount, lastVisible)) {
            listState.animateScrollToItem(count - 1)
        }
    }

    fun interjectRunning(promptText: String, clearDraft: Boolean = true) {
        val text = promptText.trim()
        val activeId = uiState.runId
        if (text.isEmpty() || activeId.isBlank() || !uiState.busy) return
        if (text.codePointCount(0, text.length) > 4000) {
            error = "插话最多 4000 字，请分段发送"
            return
        }
        val optimistic = AgentMessage(
            id = "steer-${UUID.randomUUID()}",
            threadId = uiState.threadId,
            role = "user",
            content = text,
        )
        messages.add(optimistic)
        if (clearDraft) uiState.draft = ""
        val generation = uiState.generation
        uiState.scope.launch {
            runCatching { client.services.agentInterjectRun(activeId, text) }
                .onFailure { err ->
                    if (generation != uiState.generation) return@onFailure
                    messages.remove(optimistic)
                    if (clearDraft && uiState.draft.isEmpty()) uiState.draft = text
                    error = err.message ?: "插话失败"
                }
        }
    }

    fun sendPrompt(
        promptText: String,
        imagesToSend: List<String> = emptyList(),
        clearDraft: Boolean = false,
    ) {
        if (uiState.paused) {
            error = "请先重试获取进度，或新建对话。"
            return
        }
        val rawText = promptText.trim()
        if ((rawText.isBlank() && imagesToSend.isEmpty()) || busy || encodingImage) return
        val text = rawText.ifBlank { "请帮我识别图片中的番剧" }
        // 乐观插入：点发送立即显示用户消息, 不等 agentSearch 返回；
        // 线程全量刷新（run 结束）会以服务端消息整体替换, 本地 id 不会与之冲突。
        val optimistic = AgentMessage(
            id = "local-${UUID.randomUUID()}",
            threadId = uiState.threadId,
            role = "user",
            content = text,
            payload = if (imagesToSend.isNotEmpty()) AgentMessagePayload(images = imagesToSend) else null,
        )
        messages.add(optimistic)
        if (clearDraft) {
            uiState.draft = ""
            attachedImages.clear()
        }
        val request = uiState.retry?.takeIf {
            it.content == text && it.threadId == uiState.threadId && it.images == imagesToSend
        } ?: AgentSearchRequest(content = text, threadId = uiState.threadId,
            clientActionKey = UUID.randomUUID().toString(), localSearch = true, images = imagesToSend)
        uiState.retry = request
        submitting = true
        uiState.scope.launch {
            error = ""
            runCatching { client.services.agentSearch(request) }.onSuccess { payload ->
                uiState.retry = null
                submitting = false
                uiState.threadId = payload.threadId.ifBlank { payload.run.threadId }
                uiState.runId = payload.run.id
                run = payload.run
            }.onFailure {
                submitting = false
                // 提交失败：撤回乐观消息并恢复草稿与附带图片, 让用户可直接重发。
                messages.remove(optimistic)
                if (clearDraft) {
                    if (uiState.draft.isEmpty()) uiState.draft = rawText
                    if (attachedImages.isEmpty()) attachedImages.addAll(imagesToSend)
                }
                error = it.message ?: "AI 找番暂时不可用"
            }
        }
    }

    fun send() {
        sendPrompt(
            promptText = uiState.draft,
            imagesToSend = attachedImages.toList(),
            clearDraft = true,
        )
    }

    val uiHandlers = remember(onOpenLocal, onNavigateTab, uriHandler, busy) {
        AgentUiActionHandlers(
            onNavigate = { path ->
                when (val route = parseAgentInternalRoute(path)) {
                    is AgentInternalRoute.LibraryDetail -> onOpenLocal(route.bangumiId)
                    is AgentInternalRoute.Tab -> onNavigateTab(route.name)
                    AgentInternalRoute.Unknown -> notice = "手机端暂不支持跳转到该页面：$path"
                }
            },
            onExternalUrl = { url ->
                runCatching { uriHandler.openUri(url) }
                    .onFailure { notice = "无法打开外部链接" }
            },
            onSend = { prompt ->
                if (busy) {
                    notice = "小寻正在处理上一条消息，请稍后再试。"
                } else {
                    sendPrompt(promptText = prompt, clearDraft = false)
                }
            },
            onCopy = { text -> copyToClipboard(text) },
            onNotice = { msg -> notice = msg },
        )
    }

    fun newThread() {
        if (submitting) return
        uiState.clearConversation()
        notice = ""
    }

    // 纵向用 safeDrawing 并集(状态栏+导航栏+IME): 避免 imePadding 与底部
    // navigationBarsPadding 叠加出双重间距; 键盘弹出时输入条贴在键盘正上方。
    // Dock 预留高度只在键盘未升起时保留——键盘会盖住 Dock，留着它就会在
    // 输入条与键盘之间留出一截空白；随 IME 升起线性收掉，避免跳变。
    val dockBottom = app.aniplayer.ui.theme.LocalDockBottom.current
    val density = androidx.compose.ui.platform.LocalDensity.current
    val imeBottomDp = with(density) { WindowInsets.ime.getBottom(density).toDp() }
    val dockRemainder = (dockBottom - imeBottomDp).coerceAtLeast(0.dp)
    Column(
        Modifier
            .fillMaxSize()
            .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Vertical))
            .padding(bottom = dockRemainder),
    ) {
        // —— 顶栏与对话区（玻璃开 = 悬浮模糊顶栏, 列表从其下穿过） ——
        @Composable
        fun AgentHeaderRow() {
            val scheme = MaterialTheme.colorScheme
            val latestLiveText = run?.result?.log?.lastOrNull { it.kind != "think" && it.text.isNotBlank() }?.text
            Image(
                painter = painterResource(app.aniplayer.R.drawable.ai_mascot),
                contentDescription = null,
                contentScale = ContentScale.Crop,
                modifier = Modifier
                    .size(44.dp)
                    .clip(CircleShape)
                    .border(1.5.dp, scheme.primary.copy(alpha = 0.55f), CircleShape),
            )
            Column(Modifier.weight(1f).padding(start = 10.dp)) {
                Text("小寻", style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Bold)
                if (budget.isNotEmpty()) Text(budget, style = MaterialTheme.typography.labelSmall)
                Text(
                    when {
                        submitting -> "正在提交…"
                        busy && run?.status == "composing" -> "正在整理回答…"
                        busy && !latestLiveText.isNullOrBlank() -> latestLiveText
                        busy -> "正在检索与核验…"
                        else -> "你的私人观影助手"
                    },
                    style = MaterialTheme.typography.labelSmall,
                    color = if (busy) scheme.secondary else scheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            HeaderCircleButton(
                icon = Icons.Default.Psychology,
                contentDescription = "我的记忆",
                onClick = { memoryOpen = true },
                tint = scheme.onSurfaceVariant,
            )
            HeaderCircleButton(
                icon = Icons.Default.History,
                contentDescription = "历史会话",
                onClick = { historyOpen = true },
                enabled = !submitting,
                tint = scheme.onSurfaceVariant,
            )
            HeaderCircleButton(
                icon = Icons.Default.Add,
                contentDescription = "新对话",
                onClick = { newThread() },
                enabled = !submitting,
                tint = scheme.secondary,
            )
        }
        fun androidx.compose.foundation.lazy.LazyListScope.AgentMessageItems() {
            if (uiState.threadId.isBlank() && visibleMessages.isEmpty() && !busy) {
                item {
                    val scheme = MaterialTheme.colorScheme
                    val dark = scheme.surface.luminance() < 0.3f
                    Column(Modifier.fillMaxWidth().padding(top = 8.dp, bottom = 2.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                        Box(
                            Modifier
                                .size(92.dp)
                                .shadow(if (dark) 0.dp else 8.dp, CircleShape, clip = false)
                                .clip(CircleShape)
                                .background(scheme.primaryContainer.copy(alpha = 0.45f))
                                .border(2.dp, scheme.primary.copy(alpha = 0.55f), CircleShape)
                                .padding(4.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            Image(
                                painter = painterResource(app.aniplayer.R.drawable.ai_mascot),
                                contentDescription = null,
                                contentScale = ContentScale.Crop,
                                modifier = Modifier.fillMaxSize().clip(CircleShape),
                            )
                        }
                        Spacer(Modifier.height(10.dp))
                        Text(
                            "今天，想看什么故事？",
                            style = MaterialTheme.typography.headlineSmall,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            "聊聊你的偏好，或从一部喜欢的作品开始。",
                            style = MaterialTheme.typography.bodySmall,
                            color = scheme.onSurfaceVariant,
                            modifier = Modifier.padding(top = 3.dp),
                        )
                    }
                }
                val suggestionIcons = listOf(
                    Icons.Default.NightsStay,
                    Icons.Default.FavoriteBorder,
                    Icons.Default.VideoLibrary,
                    Icons.Default.AutoAwesome,
                )
                @Composable
                fun SuggestionCard(index: Int, modifier: Modifier = Modifier) {
                    val suggestion = AGENT_SUGGESTIONS[index]
                    val interaction = remember { androidx.compose.foundation.interaction.MutableInteractionSource() }
                    GlassCard(
                        modifier = modifier
                            .fillMaxWidth()
                            .tvFocusHighlight(RoundedCornerShape(22.dp), interactionSource = interaction)
                            .pressScale(interaction, pressedScale = 0.98f)
                            .testTag("agent-suggestion-$index")
                            .clickable(interactionSource = interaction) { uiState.draft = suggestion.prompt },
                    ) {
                        Row(
                            Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 11.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            SoftIconBadge(
                                icon = suggestionIcons.getOrElse(index) { Icons.Default.AutoAwesome },
                                size = 40.dp,
                                iconSize = 20.dp,
                                cornerRadius = 12.dp,
                            )
                            Column(Modifier.weight(1f)) {
                                Text(suggestion.title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                                Text(
                                    suggestion.prompt,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.padding(top = 3.dp),
                                )
                            }
                            Icon(
                                Icons.Default.ChevronRight,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f),
                                modifier = Modifier.size(18.dp),
                            )
                        }
                    }
                }
                if (!adaptive.isPhone) {
                    val rows = AGENT_SUGGESTIONS.indices.toList().chunked(2)
                    items(rows.size) { rowIdx ->
                        val pair = rows[rowIdx]
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(adaptive.cardSpacing)) {
                            pair.forEach { idx -> SuggestionCard(idx, Modifier.weight(1f)) }
                            if (pair.size == 1) Spacer(Modifier.weight(1f))
                        }
                    }
                } else {
                    items(AGENT_SUGGESTIONS.size) { index -> SuggestionCard(index) }
                }
            }
            items(visibleMessages, key = { it.id }) { message ->
                AgentChatBubble(
                    message = message,
                    canSubscribe = canSubscribe,
                    canManageQuark = canManageQuark,
                    canDeleteDownload = canDeleteDownload,
                    confirmed = confirmedActions.toList(),
                    clientBaseUrl = client.baseUrl,
                    client = client,
                    persistScope = uiState.scope,
                    uiHandlers = uiHandlers,
                    onCopyMessage = { copyToClipboard(it, silentNotice = true) },
                    onOpenLocal = onOpenLocal,
                    onSelectMikan = onSelectMikan,
                    onConfirm = { candidate ->
                        val actionId = candidate.action?.id ?: return@AgentChatBubble
                        uiState.scope.launch {
                            runCatching { client.services.agentConfirmAction(message.payload?.runId ?: uiState.runId, actionId) }
                                .onSuccess { confirmedActions.add(actionId) }
                                .onFailure { error = it.message ?: "确认失败" }
                        }
                    },
                    onConfirmApproval = { approval ->
                        val actionId = approval.action?.id ?: return@AgentChatBubble
                        uiState.scope.launch {
                            runCatching { client.services.agentConfirmAction(message.payload?.runId ?: uiState.runId, actionId) }
                                .onSuccess { confirmedActions.add(actionId) }
                                .onFailure { error = it.message ?: "确认失败" }
                        }
                    },
                )
            }
            if (busy) {
                item(key = "agent-live-run") {
                    AgentLiveRunPanel(
                        run = run,
                        submitting = submitting,
                        handlers = uiHandlers,
                    )
                }
            }
            run?.result?.let { result ->
                if (result.awaitingClarification == true) {
                    item {
                        AgentNote(
                            "需要更多信息：请补充题材、年代或篇幅偏好。",
                            color = MaterialTheme.colorScheme.secondary,
                        )
                    }
                }
                if (result.modelWarning?.isNotBlank() == true) {
                    item {
                        AgentNote(result.modelWarning!!, MaterialTheme.colorScheme.error)
                    }
                }
            }
            if (run?.status == "failed") {
                item {
                    val failedQuery = run?.query.orEmpty()
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            run?.error ?: "本次请求未完成，请稍后重试。",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.error,
                            modifier = Modifier.weight(1f),
                        )
                        if (failedQuery.isNotBlank()) {
                            TextButton(onClick = { uiState.draft = failedQuery }) {
                                Text("重新编辑", style = MaterialTheme.typography.labelMedium)
                            }
                        }
                    }
                }
            }
            if (run?.status == "canceled") {
                item {
                    AgentNote("本次回答已停止，可以继续补充需求。", MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            if (uiState.paused) {
                item {
                    TextButton(onClick = { error = ""; uiState.paused = false }) { Text("重试获取进度") }
                }
            }
            if (error.isNotBlank()) {
                item {
                    AgentNote(error, MaterialTheme.colorScheme.error)
                }
            }
            if (notice.isNotBlank()) {
                item {
                    Surface(
                        onClick = { notice = "" },
                        shape = RoundedCornerShape(12.dp),
                        color = MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.72f),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(
                            notice,
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onPrimaryContainer,
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                        )
                    }
                }
            }
        }
        GlassPage(modifier = Modifier.weight(1f), header = {
            Row(Modifier.fillMaxWidth().padding(horizontal = pagePadding, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                AgentHeaderRow()
            }
        }, footer = {
        // —— 输入区（圆角胶囊输入条）——
        val composerShape = RoundedCornerShape(24.dp)
        val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
        app.aniplayer.ui.theme.GlassSurface(
            cornerRadius = 24.dp,
            material = GlassMaterial.Regular,
            shape = composerShape,
            fallbackColor = MaterialTheme.colorScheme.surface,
            fallbackBorder = cardHairlineBorder(0.75f),
            fallbackShadow = if (dark) 0.dp else 4.dp,
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = pagePadding, vertical = 8.dp)
                .testTag("agent-composer"),
        ) {
            Column {
                if (attachedImages.isNotEmpty()) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(start = 12.dp, end = 12.dp, top = 10.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        attachedImages.forEachIndexed { idx, dataUrl ->
                            Box(Modifier.size(58.dp)) {
                                AgentAttachmentThumb(
                                    source = dataUrl,
                                    clientBaseUrl = client.baseUrl,
                                    modifier = Modifier
                                        .fillMaxSize()
                                        .clip(RoundedCornerShape(10.dp))
                                        .border(0.75.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(10.dp)),
                                )
                                Surface(
                                    onClick = { attachedImages.removeAt(idx) },
                                    shape = CircleShape,
                                    color = Color.Black.copy(alpha = 0.65f),
                                    modifier = Modifier
                                        .align(Alignment.TopEnd)
                                        .padding(2.dp)
                                        .size(18.dp),
                                ) {
                                    Box(contentAlignment = Alignment.Center) {
                                        Icon(
                                            Icons.Default.Close,
                                            contentDescription = "移除图片",
                                            tint = Color.White,
                                            modifier = Modifier.size(12.dp),
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
                OutlinedTextField(
                    value = uiState.draft,
                    onValueChange = { uiState.draft = it },
                    placeholder = {
                        Text(
                            when {
                                busy -> "执行中可随时插话调整方向…"
                                uiState.threadId.isBlank() -> "告诉小寻，你想看什么…"
                                else -> "继续追问…"
                            },
                            color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.78f),
                        )
                    },
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(start = 8.dp, end = 8.dp, top = 2.dp)
                        .testTag("agent-input")
                        .onPreviewKeyEvent { event ->
                            if (event.type == KeyEventType.KeyUp &&
                                !event.isShiftPressed &&
                                (event.key == Key.Enter || event.key == Key.NumPadEnter) &&
                                !adaptive.isPhone
                            ) {
                                if (busy) interjectRunning(uiState.draft) else send()
                                true
                            } else {
                                false
                            }
                        },
                    colors = OutlinedTextFieldDefaults.colors(
                        cursorColor = MaterialTheme.colorScheme.secondary,
                        focusedBorderColor = Color.Transparent,
                        unfocusedBorderColor = Color.Transparent,
                        focusedContainerColor = Color.Transparent,
                        unfocusedContainerColor = Color.Transparent,
                    ),
                    maxLines = 4,
                )
                Row(
                    Modifier.fillMaxWidth().padding(start = 12.dp, end = 10.dp, bottom = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (vision?.capable == true) {
                        IconButton(
                            onClick = { pickerGeneration = uiState.generation; imagePicker.launch("image/*") },
                            enabled = !busy && !encodingImage && attachedImages.size < 3,
                            modifier = Modifier.padding(start = 4.dp).size(40.dp),
                        ) {
                            Icon(
                                Icons.Default.AddPhotoAlternate,
                                contentDescription = "添加截图或图片",
                                tint = if (attachedImages.size < 3) MaterialTheme.colorScheme.secondary else MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.45f),
                                modifier = Modifier.size(20.dp),
                            )
                        }
                    }
                    Box(Modifier.weight(1f))
                    val canInterject = uiState.busy && uiState.runId.isNotBlank() && uiState.draft.isNotBlank()
                    if (canInterject) {
                        IconButton(
                            onClick = { interjectRunning(uiState.draft) },
                            modifier = Modifier
                                .padding(end = 6.dp)
                                .size(40.dp)
                                .shadow(if (!dark) 3.dp else 0.dp, CircleShape, clip = false)
                                .background(LightBlue, CircleShape),
                        ) {
                            Icon(
                                Icons.Default.ArrowUpward,
                                contentDescription = "插话调整方向",
                                tint = MaterialTheme.colorScheme.onPrimary,
                                modifier = Modifier.size(19.dp),
                            )
                        }
                    }
                    val sendActive = busy || uiState.draft.isNotBlank() || attachedImages.isNotEmpty()
                    IconButton(
                        onClick = {
                            if (busy) {
                                val target = uiState.runId
                                if (uiState.busy) scope.launch { runCatching { client.services.agentCancelRun(target) } }
                            } else {
                                send()
                            }
                        },
                        modifier = Modifier
                            .size(44.dp)
                            .shadow(if (sendActive && !dark && !busy) 3.dp else 0.dp, CircleShape, clip = false)
                            .background(
                                when {
                                    busy -> MaterialTheme.colorScheme.surfaceContainerHigh
                                    sendActive -> LightBlue
                                    else -> MaterialTheme.colorScheme.surfaceContainerHigh
                                },
                                CircleShape,
                            ),
                    ) {
                        Icon(
                            if (busy) Icons.Default.Stop else Icons.Default.ArrowUpward,
                            contentDescription = if (busy) "停止" else "发送",
                            tint = when {
                                busy -> MaterialTheme.colorScheme.onSurface
                                sendActive -> MaterialTheme.colorScheme.onPrimary
                                else -> MaterialTheme.colorScheme.onSurfaceVariant
                            },
                            modifier = Modifier.size(21.dp),
                        )
                    }
                }
            }
        }
        }) {
            LazyColumn(state = listState, modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(start = pagePadding, end = pagePadding,
                    top = LocalGlassTop.current + 8.dp, bottom = LocalGlassBottom.current + 8.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp)) { AgentMessageItems() }
        }
        Spacer(Modifier.height(2.dp))
    }

    if (historyOpen) {
        AgentHistorySheet(
            client = client,
            onSelect = { threadId ->
                historyOpen = false
                if (!submitting) {
                    newThread()
                    uiState.threadId = threadId
                }
            },
            onDismiss = { historyOpen = false },
        )
    }
    if (memoryOpen) {
        AgentMemorySheet(
            client = client,
            onDismiss = { memoryOpen = false },
        )
    }
}

/** 轻量提示条（澄清请求/警告/取消/错误）。 */
@Composable
private fun AgentNote(text: String, color: Color) {
    Text(
        text,
        style = MaterialTheme.typography.labelMedium,
        color = color,
        modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp),
    )
}

/** 单条消息气泡：用户右对齐主色气泡；助手左对齐带吉祥物头像、可视化卡片与检索详情。 */
@Composable
private fun AgentChatBubble(
    message: AgentMessage,
    canSubscribe: Boolean,
    canManageQuark: Boolean,
    canDeleteDownload: Boolean,
    confirmed: List<String>,
    onOpenLocal: (Int) -> Unit,
    onSelectMikan: (Int) -> Unit,
    onConfirm: (AgentCandidate) -> Unit,
    onConfirmApproval: (AgentApproval) -> Unit,
    uiHandlers: AgentUiActionHandlers,
    onCopyMessage: (String) -> Unit,
    clientBaseUrl: String = "",
    client: app.aniplayer.shared.AniPlayerClient? = null,
    /** 主题回复「字体：id」持久化的作用域：调用方传 App 生命周期作用域（uiState.scope）。 */
    persistScope: kotlinx.coroutines.CoroutineScope? = null,
) {
    if (message.role == "user") {
        val msgImages = message.payload?.images.orEmpty()
        Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.End, verticalArrangement = Arrangement.spacedBy(6.dp)) {
            if (msgImages.isNotEmpty()) {
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    msgImages.forEach { src ->
                        AgentAttachmentThumb(
                            source = src,
                            clientBaseUrl = clientBaseUrl,
                            modifier = Modifier
                                .size(76.dp)
                                .clip(RoundedCornerShape(12.dp))
                                .border(0.75.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(12.dp)),
                        )
                    }
                }
            }
            val bubbleMax = if (LocalAdaptiveLayout.current.isPhone) 300.dp else 560.dp
            val userBubbleBg = app.aniplayer.ui.theme.ThemeState.palette.chatUserBg ?: LightBlue
            val userBubbleText = if (app.aniplayer.ui.theme.ThemeState.palette.chatUserBg != null) {
                if (userBubbleBg.luminance() > 0.45f) Color(0xFF14181C) else Color.White
            } else {
                MaterialTheme.colorScheme.onPrimary
            }
            val bubbleRadius = app.aniplayer.ui.theme.ThemeState.cardRadius(18f)
            SelectionContainer {
                Surface(
                    shape = RoundedCornerShape(bubbleRadius, bubbleRadius, 4.dp, bubbleRadius),
                    color = userBubbleBg,
                    modifier = Modifier.widthIn(max = bubbleMax),
                ) {
                    Text(
                        message.content,
                        color = userBubbleText,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.padding(horizontal = 13.dp, vertical = 9.dp),
                    )
                }
            }
        }
        return
    }
    val adaptive = LocalAdaptiveLayout.current
    val payload = message.payload
    Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
        Image(
            painter = painterResource(app.aniplayer.R.drawable.ai_mascot),
            contentDescription = null,
            contentScale = ContentScale.Crop,
            modifier = Modifier.size(30.dp).clip(CircleShape),
        )
        Column(
            modifier = Modifier.weight(1f).padding(start = 8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            // 主题设计回复：识别配色（JSON/配色表）→ 隐藏原始协议 JSON 墙，并在下方展示预览 + 一键应用。
            val chatTheme = remember(message.id, message.content) {
                app.aniplayer.ui.theme.parseThemeFromChat(message.content)
            }
            val displayContent = remember(message.id, message.content, chatTheme) {
                if (chatTheme != null) app.aniplayer.ui.theme.stripThemeContractForDisplay(message.content, chatTheme)
                else message.content
            }
            if (displayContent.isNotBlank()) {
                val assistantRadius = app.aniplayer.ui.theme.ThemeState.cardRadius(18f)
                val assistantBg = app.aniplayer.ui.theme.ThemeState.palette.chatAssistantBg ?: MaterialTheme.colorScheme.surface
                SelectionContainer {
                    app.aniplayer.ui.theme.GlassSurface(
                        cornerRadius = assistantRadius,
                        shape = RoundedCornerShape(6.dp, assistantRadius, assistantRadius, assistantRadius),
                        fallbackColor = assistantBg,
                        fallbackBorder = cardHairlineBorder(0.65f),
                        fallbackShadow = if (MaterialTheme.colorScheme.surface.luminance() < 0.3f) 0.dp else (1.5f * app.aniplayer.ui.theme.ThemeState.shadowScale()).dp,
                        modifier = Modifier.widthIn(max = if (adaptive.isPhone) 360.dp else 820.dp),
                    ) {
                        // 助手消息渲染轻量 Markdown(加粗/列表/表格/代码), 用户消息保持纯文本
                        AgentMarkdownText(
                            displayContent,
                            modifier = Modifier.padding(horizontal = 13.dp, vertical = 10.dp),
                        )
                    }
                }
            }
            if (payload != null && payload.ui.isNotEmpty()) {
                AgentUiArtifactList(
                    documents = payload.ui,
                    runId = payload.runId ?: message.id,
                    handlers = uiHandlers,
                )
            }
            if (chatTheme != null) {
                var themeApplied by remember(message.id) { mutableStateOf(false) }
                val appContext = androidx.compose.ui.platform.LocalContext.current
                val splashKey = chatTheme.splashKey
                val swatches = listOfNotNull(
                    chatTheme.spec.bg,
                    chatTheme.spec.surface,
                    chatTheme.spec.primary,
                    chatTheme.spec.navBg,
                    chatTheme.spec.tvFocusColor,
                    chatTheme.spec.info,
                ).distinct().take(6)
                val themeHints = buildList {
                    when (chatTheme.spec.mode) {
                        "dark" -> add("暗色模式")
                        "light" -> add("亮色模式")
                    }
                    chatTheme.spec.cardRadiusDp?.let { add("圆角 ${it.toInt()}dp") }
                    when (chatTheme.spec.glass) {
                        true -> add("液态玻璃")
                        false -> add("实体材质")
                        null -> {}
                    }
                    if (chatTheme.spec.tvFocusColor != null || chatTheme.spec.tvSidebarBg != null) add("TV 适配")
                    chatTheme.font?.let { add("字体 $it") }
                    chatTheme.fontScale?.let { add("字号 ${(it * 100).toInt()}%") }
                    if (splashKey != null) add("启动图 $splashKey")
                }
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    modifier = Modifier.padding(top = 6.dp, start = 4.dp),
                ) {
                    swatches.forEach { swatch ->
                        Box(
                            Modifier
                                .size(18.dp)
                                .clip(CircleShape)
                                .background(swatch)
                                .border(1.dp, MaterialTheme.colorScheme.outlineVariant, CircleShape),
                        )
                    }
                    themeHints.forEach { hint ->
                        Text(
                            hint,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier
                                .clip(RoundedCornerShape(50))
                                .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.65f))
                                .padding(horizontal = 8.dp, vertical = 2.dp),
                        )
                    }
                }
                if (!themeApplied) {
                    Button(
                        onClick = {
                            app.aniplayer.ui.theme.ThemeState.applyCustom(chatTheme.spec, appContext, splashKey = splashKey)
                            // 主题定制联动启动图：应用模型挑选的官方启动图（按需下载）。
                            if (splashKey != null) {
                                app.aniplayer.platform.SplashImageStore.setCustomActive(appContext, false)
                                app.aniplayer.platform.SplashThemeSync.download(appContext, clientBaseUrl, splashKey)
                            }
                            // 联动字体与字号缩放（与 web 契约一致）。
                            chatTheme.font?.let { font ->
                                app.aniplayer.ui.theme.ThemeState.applyUiFont(appContext, font, clientBaseUrl)
                            }
                            chatTheme.fontScale?.let { scale ->
                                app.aniplayer.ui.theme.ThemeState.applyUiFontScale(appContext, scale)
                            }
                            if ((chatTheme.font != null || chatTheme.fontScale != null) && persistScope != null) {
                                client?.let { api ->
                                    val owner = (api.authStore.state.value as? AuthViewState.SignedIn)?.user?.id
                                    persistScope.launch {
                                        if (owner.isNullOrBlank()) return@launch
                                        runCatching {
                                            api.services.patchPreferences(
                                                app.aniplayer.shared.model.PreferencesPatch(
                                                    expectedUserId = owner,
                                                    uiFont = chatTheme.font,
                                                    uiFontScale = chatTheme.fontScale?.toDouble(),
                                                ),
                                            )
                                        }
                                    }
                                }
                            }
                            themeApplied = true
                        },
                        modifier = Modifier.padding(top = 6.dp),
                    ) {
                        Text(
                            if (splashKey != null) "一键应用「${chatTheme.spec.name}」主题与启动图"
                            else "一键应用「${chatTheme.spec.name}」主题"
                        )
                    }
                } else {
                    Text(
                        "主题「${chatTheme.spec.name}」已应用 ✓" +
                            if (splashKey != null) " 启动图下载后一并生效" else "",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.secondary,
                        modifier = Modifier.padding(top = 6.dp, start = 4.dp),
                    )
                }
            }
            // 向后兼容旧消息：仅在没有 render_ui 可视化卡片时才渲染旧版候选卡，避免双卡重复
            if (payload != null && payload.ui.isEmpty() && payload.items.isNotEmpty()) {
                AgentCandidates(
                    items = payload.items,
                    canSubscribe = canSubscribe,
                    confirmed = confirmed,
                    onOpenLocal = onOpenLocal,
                    onSelectMikan = onSelectMikan,
                    onConfirm = onConfirm,
                )
            }
            if (payload != null && payload.approvals.isNotEmpty()) {
                AgentApprovals(
                    approvals = payload.approvals,
                    canManageQuark = canManageQuark,
                    canDeleteDownload = canDeleteDownload,
                    confirmed = confirmed,
                    onConfirm = onConfirmApproval,
                )
            }
            AgentMessageDetailsSection(
                content = message.content,
                stages = payload?.stages.orEmpty(),
                log = payload?.log.orEmpty(),
                modelUsed = payload?.modelUsed,
                modelMode = payload?.modelMode,
                usage = payload?.usage,
                onCopyMessage = onCopyMessage,
            )
            payload?.modelWarning?.takeIf { it.isNotBlank() }?.let {
                Text(
                    it,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.error,
                )
            }
        }
    }
}

/** 历史会话底部弹层。 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AgentHistorySheet(
    client: AniPlayerClient,
    onSelect: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = if (app.aniplayer.ui.theme.ThemeState.liquidGlass) Color.Transparent else MaterialTheme.colorScheme.surfaceContainerLow,
    ) {
        var threads by remember { mutableStateOf<List<app.aniplayer.shared.model.AgentThread>>(emptyList()) }
        var loading by remember { mutableStateOf(true) }
        // 缓存补水: 先秒出上次会话列表, 网络回来后覆盖。读取/写入都在 IO，
        // 避免弹层打开瞬间在主线程解析会话 JSON。
        LaunchedEffect(Unit) {
            withContext(Dispatchers.IO) {
                client.cache.get(
                    "agent_threads:v1",
                    app.aniplayer.shared.model.AgentThreadsPayload.serializer(),
                )
            }?.let { cached ->
                threads = cached.value.threads
                loading = false
            }
        }
        LaunchedEffect(Unit) {
            runCatching { client.services.agentThreads() }.onSuccess {
                threads = it.threads
                withContext(Dispatchers.IO) { client.cache.put("agent_threads:v1", it) }
            }
            loading = false
        }
        Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp).padding(bottom = 24.dp)) {
            Text("历史会话", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(8.dp))
            if (loading) {
                Text("正在读取…", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            } else if (threads.isEmpty()) {
                Text("还没有历史会话", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            LazyColumn {
                items(threads, key = { it.id }) { thread ->
                    Column(
                        Modifier
                            .fillMaxWidth()
                            .clickable { onSelect(thread.id) }
                            .padding(vertical = 8.dp),
                    ) {
                        Text(thread.title.ifBlank { "未命名会话" }, fontWeight = FontWeight.SemiBold)
                        Text(
                            listOfNotNull(
                                formatAgentTime(thread.updatedAt),
                                thread.messageCount?.let { "$it 条消息" },
                                thread.lastMessage,
                            ).joinToString(" · "),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        }
    }
}

internal fun formatAgentTime(seconds: Double): String {
    if (seconds <= 0.0) return ""
    val diff = System.currentTimeMillis() / 1000.0 - seconds
    return when {
        diff < 60 -> "刚刚"
        diff < 3600 -> "${(diff / 60).toInt()} 分钟前"
        diff < 86400 -> "${(diff / 3600).toInt()} 小时前"
        diff < 86400 * 7 -> "${(diff / 86400).toInt()} 天前"
        else -> java.text.SimpleDateFormat("MM-dd", java.util.Locale.CHINA).format(java.util.Date((seconds * 1000).toLong()))
    }
}

@Composable
private fun AgentApprovals(
    approvals: List<AgentApproval>,
    canManageQuark: Boolean,
    canDeleteDownload: Boolean,
    confirmed: List<String>,
    onConfirm: (AgentApproval) -> Unit,
) {
    val actionable = approvals.filter { it.action != null }
    if (actionable.isEmpty()) return
    Column(verticalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 12.dp)) {
        Text(
            "小寻操作待确认（删除类操作可能无法撤销）",
            style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.Bold,
            color = MaterialTheme.colorScheme.error,
        )
        actionable.forEach { approval ->
            val action = approval.action ?: return@forEach
            val allowed = if (action.type == "download_delete") canDeleteDownload else canManageQuark
            val done = confirmed.contains(action.id) || action.state in setOf("queued", "completed")
            app.aniplayer.ui.theme.GlassCard(modifier = Modifier.fillMaxWidth()) {
                Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(approval.title, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold)
                        Text(
                            if (approval.operation == "move") "${approval.source} → ${approval.destination}"
                            else if (approval.operation == "mkdir") approval.destination
                            else approval.source,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                        )
                        approval.reason?.takeIf { it.isNotBlank() }?.let {
                            Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        }
                        approval.approvalReason?.takeIf { it.isNotBlank() }?.let {
                            Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.error, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        }
                        action.sourceLabel.takeIf { it.isNotBlank() }?.let {
                            Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        }
                    }
                    AssistChip(
                        colors = androidx.compose.material3.AssistChipDefaults.assistChipColors(containerColor = Color.Transparent),
                        onClick = { onConfirm(approval) },
                        enabled = allowed && !done,
                        label = {
                            Text(
                                when {
                                    done -> "已执行"
                                    !allowed -> "权限不足"
                                    else -> action.label.ifBlank { "确认操作" }
                                },
                            )
                        },
                    )
                }
            }
        }
    }
}

@Composable
private fun AgentCandidates(
    items: List<AgentCandidate>,
    canSubscribe: Boolean,
    confirmed: List<String>,
    onOpenLocal: (Int) -> Unit,
    onSelectMikan: (Int) -> Unit,
    onConfirm: (AgentCandidate) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(12.dp), modifier = Modifier.padding(top = 12.dp)) {
        items.forEach { candidate ->
            app.aniplayer.ui.theme.GlassCard(modifier = Modifier) {
                Row(Modifier.padding(12.dp)) {
                    AsyncCover(candidate.cover, "${candidate.title} 封面", Modifier.width(72.dp).aspectRatio(0.72f).clip(RoundedCornerShape(14.dp)))
                    Column(Modifier.padding(start = 10.dp).weight(1f)) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text(candidate.title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                            candidate.year?.let { Text("$it", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                        }
                        Text(
                            buildString {
                                candidate.ratingScore?.let {
                                    append("★ ").append((it * 10).roundToInt() / 10.0)
                                    candidate.ratingTotal?.let { t -> append(" · ").append(t).append(" 人") }
                                    append(" · ")
                                }
                                append("匹配 ").append((candidate.confidence * 100).roundToInt()).append("%")
                            },
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Text(candidate.reason, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 8.dp)) {
                            val action = candidate.action
                            val localId = candidate.localBangumiId
                            val mikanId = candidate.mikanId
                            when {
                                candidate.locallyAvailable && localId != null ->
                                    AssistChip(colors = androidx.compose.material3.AssistChipDefaults.assistChipColors(containerColor = androidx.compose.ui.graphics.Color.Transparent), onClick = { onOpenLocal(localId) }, label = { Text("打开详情") })
                                action != null -> AssistChip(
    colors = androidx.compose.material3.AssistChipDefaults.assistChipColors(containerColor = androidx.compose.ui.graphics.Color.Transparent), 
                                    onClick = { onConfirm(candidate) },
                                    enabled = canSubscribe && !confirmed.contains(action.id),
                                    label = {
                                        Text(
                                            when {
                                                confirmed.contains(action.id) -> "已加入下载"
                                                !canSubscribe -> "权限不足"
                                                else -> action.label
                                            },
                                        )
                                    },
                                )
                                mikanId != null -> AssistChip(colors = androidx.compose.material3.AssistChipDefaults.assistChipColors(containerColor = androidx.compose.ui.graphics.Color.Transparent), onClick = { onSelectMikan(mikanId) }, label = { Text("选择字幕组") })
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AgentAttachmentThumb(
    source: String,
    clientBaseUrl: String,
    modifier: Modifier = Modifier,
) {
    if (source.startsWith("data:image/")) {
        val bitmap = remember(source) {
            runCatching {
                val base64Part = source.substringAfter("base64,", "")
                if (base64Part.isBlank()) null
                else {
                    val bytes = Base64.decode(base64Part, Base64.DEFAULT)
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap()
                }
            }.getOrNull()
        }
        if (bitmap != null) {
            Image(
                bitmap = bitmap,
                contentDescription = "附带图片",
                contentScale = ContentScale.Crop,
                modifier = modifier,
            )
        } else {
            Box(modifier.background(MaterialTheme.colorScheme.surfaceContainerHigh))
        }
    } else {
        val url = when {
            source.startsWith("http://") || source.startsWith("https://") -> source
            clientBaseUrl.isNotBlank() -> clientBaseUrl.trimEnd('/') + "/" + source.trimStart('/')
            else -> source
        }
        AsyncImage(
            model = url,
            contentDescription = "附带图片",
            contentScale = ContentScale.Crop,
            modifier = modifier,
        )
    }
}

private fun encodeAgentImageUri(context: Context, uri: Uri): String {
    val resolver = context.contentResolver
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    resolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, bounds) }
    val origW = bounds.outWidth
    val origH = bounds.outHeight
    if (origW <= 0 || origH <= 0) throw IllegalStateException("无法解析所选图片")

    var sample = 1
    while (max(origW / sample, origH / sample) > 2048) {
        sample *= 2
    }
    val decodeOpts = BitmapFactory.Options().apply { inSampleSize = sample }
    val decoded = resolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, decodeOpts) }
        ?: throw IllegalStateException("无法读取所选图片")

    val maxSide = 1024
    val scaled = if (max(decoded.width, decoded.height) > maxSide) {
        val ratio = maxSide.toFloat() / max(decoded.width, decoded.height).toFloat()
        val targetW = (decoded.width * ratio).roundToInt().coerceAtLeast(1)
        val targetH = (decoded.height * ratio).roundToInt().coerceAtLeast(1)
        Bitmap.createScaledBitmap(decoded, targetW, targetH, true).also {
            if (it !== decoded) decoded.recycle()
        }
    } else {
        decoded
    }

    try {
        val qualities = intArrayOf(82, 70, 56, 42)
        for (q in qualities) {
            val out = ByteArrayOutputStream()
            scaled.compress(Bitmap.CompressFormat.JPEG, q, out)
            val dataUrl = "data:image/jpeg;base64," + Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP)
            if (dataUrl.length <= 1_500_000 || q == qualities.last()) {
                return dataUrl
            }
        }
        throw IllegalStateException("图片体积过大，请更换较小的图片")
    } finally {
        scaled.recycle()
    }
}
