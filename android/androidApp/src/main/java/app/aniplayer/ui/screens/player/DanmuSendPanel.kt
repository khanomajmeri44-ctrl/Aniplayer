package app.aniplayer.ui.screens.player

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.key
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.AniPlayerException
import app.aniplayer.shared.model.DanmuAccountResult
import app.aniplayer.shared.model.DanmuPlayMatchResult
import app.aniplayer.shared.model.DanmuPlaySendResult
import app.aniplayer.shared.model.DanmuPlayStatus
import app.aniplayer.shared.model.PlaybackMediaKey
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.platform.PlaybackDisplayPrefs
import app.aniplayer.ui.theme.LightBlue
import app.aniplayer.ui.theme.LightBlueStrong
import app.aniplayer.ui.theme.ScoreOrange
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlin.math.max
import kotlin.math.roundToInt

/** 弹弹play 标准八色（与 web 端 DanmuSendBar 一致）。 */
internal val DANMU_COLORS = listOf(0xFFFFFF, 0xFE0302, 0xFF7204, 0xFFAA02, 0x01CD5E, 0x00FFFF, 0x00B7FF, 0xFF8BB2)

/** 弹幕模式：0 滚动 / 1 顶部 / 2 底部（与 web 端及弹弹play v 取值一致）。 */
internal val DANMU_MODES = listOf(0 to "滚动", 1 to "顶部", 2 to "底部")

internal const val DANMU_TEXT_MAX_LENGTH = 100

internal data class DanmuMoment(val media: PlaybackMediaKey, val position: Double)

/**
 * 发送弹幕状态与流程（对齐 web 端 useWatchDanmuSend）：
 * 按当前媒体和个人选择解析弹弹play episodeId→ send(episode_id, text, mode, color, position)。
 * position 为源绝对秒（与弹幕展示层同一时间轴）；409 表示登录失效，自动刷新登录态。
 */
internal class DanmuSendController(
    private val scope: CoroutineScope,
    private val playback: () -> DanmuMoment?,
    private val statusCall: suspend () -> DanmuPlayStatus,
    private val bindCall: suspend (String) -> DanmuAccountResult,
    private val unbindCall: suspend () -> DanmuAccountResult,
    private val matchCall: suspend (PlaybackMediaKey) -> DanmuPlayMatchResult,
    private val sendCall: suspend (Long, String, Int, Int, Double) -> DanmuPlaySendResult,
) {
    /** null = 未知（未查询/查询失败），三态与 web 端 checkingLogin/loggedIn 对应。 */
    var loggedIn: Boolean? by mutableStateOf(null)
        private set
    var checking by mutableStateOf(false)
        private set
    var busy by mutableStateOf(false)
        private set
    var note by mutableStateOf<String?>(null)
        private set
    var noteError by mutableStateOf(false)
        private set

    fun refreshStatus() {
        if (checking) return
        checking = true
        scope.launch {
            val result = runCatching { statusCall() }
            checking = false
            result
                .onSuccess { loggedIn = it.loggedIn }
                .onFailure { if (it is CancellationException) throw it else loggedIn = false }
        }
    }

    fun bind(token: String) {
        val value = token.trim()
        if (value.isEmpty() || busy) return
        busy = true
        note = null
        scope.launch {
            val result = runCatching { bindCall(value) }
            busy = false
            result
                .onSuccess {
                    loggedIn = it.loggedIn
                    note = if (it.loggedIn) "弹弹play账号已连接" else null
                    noteError = false
                }
                .onFailure { e -> if (e is CancellationException) throw e else failureNote(e) }
        }
    }

    fun unbind() {
        if (busy) return
        busy = true
        scope.launch {
            val result = runCatching { unbindCall() }
            busy = false
            result
                .onSuccess {
                    loggedIn = it.loggedIn
                    note = "已断开弹弹play账号"
                    noteError = false
                }
                .onFailure { e -> if (e is CancellationException) throw e else failureNote(e) }
        }
    }

    fun send(text: String, mode: Int, color: Int, onSent: () -> Unit = {}) {
        val value = text.trim()
        if (busy || checking) return
        if (value.isEmpty()) {
            note = "弹幕内容不能为空"; noteError = true; return
        }
        if (value.length > DANMU_TEXT_MAX_LENGTH) {
            note = "弹幕最多 $DANMU_TEXT_MAX_LENGTH 字"; noteError = true; return
        }
        val moment = playback()
        if (moment == null || !moment.position.isFinite()) {
            note = "当前剧集尚未就绪"; noteError = true; return
        }
        val position = max(0.0, moment.position)
        busy = true
        note = null
        scope.launch {
            try {
                val match = matchCall(moment.media)
                ensureActive()
                if (playback()?.media != moment.media) return@launch
                if (!match.ok || match.episodeId <= 0) {
                    note = "请先选择当前剧集对应的弹幕"; noteError = true; return@launch
                }
                val result = sendCall(match.episodeId, value, mode, color, position)
                ensureActive()
                if (!result.ok || !result.sent) {
                    note = "发送未确认，请检查后再试"; noteError = true; return@launch
                }
                onSent()
                note = "已发送到弹弹play（第 ${position.roundToInt()} 秒）"
                noteError = false
            } catch (e: CancellationException) {
                throw e
            } catch (e: Throwable) {
                failureNote(e)
                // 409 = 未登录/登录失效：服务端可能已清除凭据，刷新本地登录态
                if (e is AniPlayerException.Http && e.status == 409) refreshStatus()
            } finally {
                busy = false
            }
        }
    }

    private fun failureNote(e: Throwable) {
        note = e.userFacingMessage()
        noteError = true
    }
}

@Composable
internal fun rememberDanmuSendController(
    client: AniPlayerClient,
    requestKey: PlaybackMediaKey?,
): DanmuSendController = key(client, requestKey) {
    // Retire the in-flight match whenever the player switches media or exits.
    val scope = rememberCoroutineScope()
    remember(client, requestKey) {
        DanmuSendController(
            scope = scope,
            playback = {
                (client.playbackStore.state.value as? PlaybackViewState.Ready)
                    ?.takeIf { it.request.mediaKey == requestKey }
                    ?.let { DanmuMoment(it.request.mediaKey, it.positionSeconds) }
            },
            statusCall = { client.services.danmuPlayStatus() },
            bindCall = { client.services.bindDanmuAccount(it) },
            unbindCall = { client.services.unbindDanmuAccount() },
            matchCall = { media -> client.services.danmuPlayMatch(media) },
            sendCall = { episodeId, text, mode, color, position ->
                client.services.danmuPlaySend(episodeId, text, mode, color, position)
            },
        )
    }
}

/**
 * 发送弹幕面板（播放器 Sheet）：登录态区 + 模式/颜色选择 + 输入发送。
 * 文案与交互对齐 web 端 DanmuSendBar / DanmuLoginDialog。
 */
@Composable
internal fun DanmuSendPanelContent(
    controller: DanmuSendController,
    onSent: () -> Unit = {},
) {
    var draft by rememberSaveable(controller) { mutableStateOf("") }
    val context = androidx.compose.ui.platform.LocalContext.current
    var mode by rememberSaveable { mutableStateOf(PlaybackDisplayPrefs.danmuDraftMode(context)) }
    var color by rememberSaveable { mutableStateOf(PlaybackDisplayPrefs.danmuDraftColor(context)) }

    val submit: () -> Unit = {
        controller.send(draft, mode, color) {
            draft = ""
            onSent()
        }
    }

    LaunchedEffect(controller) {
        if (controller.loggedIn == null) controller.refreshStatus()
    }

    Column(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 20.dp)
            .verticalScroll(rememberScrollState())
            .imePadding()
            .padding(bottom = 28.dp),
    ) {
        Text("发送弹幕", color = Color.White, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
        Text(
            "发送到弹弹play，全端（含网页）观看时可见",
            color = Color.White.copy(alpha = 0.65f),
            style = MaterialTheme.typography.labelSmall,
        )

        Spacer(Modifier.height(14.dp))
        DanmuLoginSection(controller)

        Spacer(Modifier.height(14.dp))
        Text("弹幕样式", color = Color.White, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
            DANMU_MODES.forEach { (value, label) ->
                ModernToggleChip(label, mode == value) {
                    mode = value
                    PlaybackDisplayPrefs.saveDanmuDraft(context, mode, color)
                }
            }
        }
        Row(
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            modifier = Modifier.padding(top = 10.dp),
        ) {
            DANMU_COLORS.forEach { value ->
                val selected = color == value
                Box(
                    Modifier
                        .size(26.dp)
                        .background(Color(0xFF000000L or value.toLong()), CircleShape)
                        .border(
                            width = if (selected) 2.dp else 1.dp,
                            color = if (selected) LightBlueStrong else Color.White.copy(alpha = 0.25f),
                            shape = CircleShape,
                        )
                        .clickable {
                            color = value
                            PlaybackDisplayPrefs.saveDanmuDraft(context, mode, color)
                        },
                    contentAlignment = Alignment.Center,
                ) {
                    if (selected) {
                        Box(Modifier.size(8.dp).background(Color.White, CircleShape))
                    }
                }
            }
        }

        Spacer(Modifier.height(14.dp))
        OutlinedTextField(
            value = draft,
            onValueChange = { draft = if (it.length > DANMU_TEXT_MAX_LENGTH) it.take(DANMU_TEXT_MAX_LENGTH) else it },
            placeholder = { Text("发个友善的弹幕见证当下") },
            singleLine = true,
            enabled = !controller.busy,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Text, imeAction = ImeAction.Send),
            keyboardActions = KeyboardActions(onSend = { submit() }),
            colors = OutlinedTextFieldDefaults.colors(
                focusedTextColor = Color.White,
                unfocusedTextColor = Color.White,
                focusedBorderColor = LightBlue,
                unfocusedBorderColor = Color.White.copy(alpha = 0.25f),
                cursorColor = LightBlue,
                focusedPlaceholderColor = Color.White.copy(alpha = 0.4f),
                unfocusedPlaceholderColor = Color.White.copy(alpha = 0.4f),
            ),
            trailingIcon = {
                if (controller.busy) {
                    CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp, color = LightBlue)
                }
            },
            modifier = Modifier.fillMaxWidth(),
        )
        Row(
            modifier = Modifier.fillMaxWidth().padding(top = 10.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "${draft.length}/$DANMU_TEXT_MAX_LENGTH",
                color = Color.White.copy(alpha = 0.45f),
                style = MaterialTheme.typography.labelSmall,
            )
            Button(
                onClick = submit,
                enabled = !controller.busy && draft.isNotBlank(),
                colors = ButtonDefaults.buttonColors(containerColor = LightBlue),
            ) {
                Icon(Icons.AutoMirrored.Filled.Send, null, modifier = Modifier.size(15.dp))
                Spacer(Modifier.size(6.dp))
                Text("发送")
            }
        }
        controller.note?.let { note ->
            Spacer(Modifier.height(6.dp))
            Text(
                note,
                color = if (controller.noteError) ScoreOrange else LightBlue,
                style = MaterialTheme.typography.labelMedium,
            )
        }
    }
}

/** 登录态区：未知=查询中；未登录=Token 粘贴；已登录=退出入口（对齐 web 登录弹窗文案）。 */
@Composable
private fun DanmuLoginSection(controller: DanmuSendController) {
    var token by remember(controller) { mutableStateOf("") }
    when (controller.loggedIn) {
        null -> Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp, color = LightBlue)
            Text(
                "正在读取弹弹play登录状态…",
                color = Color.White.copy(alpha = 0.7f),
                style = MaterialTheme.typography.labelMedium,
            )
        }
        false -> Column {
            Text(
                "在弹弹play客户端登录后，从「我的 → API Token」复制个人 Token，粘贴到此处连接。Token 只保存在服务器，不会出现在本机。",
                color = Color.White.copy(alpha = 0.6f),
                style = MaterialTheme.typography.labelSmall,
            )
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedTextField(
                    value = token,
                    onValueChange = { token = it.take(4096) },
                    placeholder = { Text("粘贴弹弹play API Token") },
                    singleLine = true,
                    enabled = !controller.busy,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                    visualTransformation = PasswordVisualTransformation(),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedTextColor = Color.White,
                        unfocusedTextColor = Color.White,
                        focusedBorderColor = LightBlue,
                        unfocusedBorderColor = Color.White.copy(alpha = 0.25f),
                        cursorColor = LightBlue,
                        focusedPlaceholderColor = Color.White.copy(alpha = 0.4f),
                        unfocusedPlaceholderColor = Color.White.copy(alpha = 0.4f),
                    ),
                    modifier = Modifier.weight(1f),
                )
                TextButton(
                    onClick = { controller.bind(token); token = "" },
                    enabled = !controller.busy && token.isNotBlank(),
                    colors = ButtonDefaults.textButtonColors(contentColor = LightBlue),
                ) { Text(if (controller.busy) "连接中…" else "点我登陆发弹幕～") }
            }
        }
        true -> Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("已连接弹弹play账号", color = LightBlue, style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold)
            TextButton(
                onClick = { controller.unbind() },
                enabled = !controller.busy,
                colors = ButtonDefaults.textButtonColors(contentColor = Color.White.copy(alpha = 0.7f)),
            ) { Text("退出弹弹play") }
        }
    }
}
