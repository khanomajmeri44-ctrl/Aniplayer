package app.aniplayer.ui.screens

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import app.aniplayer.bangumi.BangumiWeb
import app.aniplayer.bangumi.DeviceLogin
import app.aniplayer.bangumi.PendingBangumiLogin
import app.aniplayer.bangumi.deviceLogin
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.BgmSessionState
import app.aniplayer.shared.model.User
import app.aniplayer.ui.components.SoftIconBadge
import app.aniplayer.ui.theme.GlassCard
import app.aniplayer.ui.theme.LightBlue
import coil3.compose.AsyncImage
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private enum class BindingAction { Read, Bind, Unbind }

/** Disk state is a display hint only. Neither stale data nor a failed GET enables a mutation. */
internal class AccountBinding(private val client: AniPlayerClient, private val owner: String) {
    private val cacheKey = "bgm_session:v2:${client.baseUrl.length}:${client.baseUrl}:$owner"
    var state by mutableStateOf<BgmSessionState?>(null)
        private set
    var busy by mutableStateOf(false)
        private set
    var retry by mutableStateOf(false)
        private set
    var message by mutableStateOf("")
        private set

    suspend fun read() = request(BindingAction.Read)
    suspend fun bind(login: PendingBangumiLogin) = request(BindingAction.Bind, login)
    suspend fun unbind() = request(BindingAction.Unbind)

    private suspend fun request(action: BindingAction, login: PendingBangumiLogin? = null) {
        if (busy) return
        busy = true
        retry = false
        message = ""
        try {
            if (action == BindingAction.Read && state == null) {
                state = withContext(Dispatchers.IO) {
                    client.cache.get(cacheKey, BgmSessionState.serializer())?.value
                }
            }
            val result = when (action) {
                BindingAction.Read -> client.services.bgmSessionState(owner)
                BindingAction.Bind -> {
                    requireNotNull(login)
                    client.services.bgmUploadSession(login.cookie, login.userAgent, owner)
                }
                BindingAction.Unbind -> client.services.bgmUnbindSession(owner)
            }
            currentCoroutineContext().ensureActive()
            check(result.ok && when (action) {
                BindingAction.Read -> true
                BindingAction.Bind -> result.bound
                BindingAction.Unbind -> !result.bound
            })
            state = result
            withContext(Dispatchers.IO) { client.cache.put(cacheKey, result) }
            message = when (action) {
                BindingAction.Read -> ""
                BindingAction.Unbind -> "已解绑 Bangumi 账号"
                BindingAction.Bind -> if (result.verified == false) {
                    "服务端已保存登录信息，但未能验证。若无法使用，请解绑后重新登录。"
                } else "绑定成功"
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            retry = true
            message = when (action) {
                BindingAction.Read -> "无法读取 Bangumi 绑定状态"
                BindingAction.Bind -> "未能确认绑定，请重新读取状态"
                BindingAction.Unbind -> "未能确认解绑，请重新读取状态"
            }
        } finally {
            busy = false
        }
    }
}

@Composable
internal fun BangumiAccountCard(client: AniPlayerClient, user: User) {
    key(client, user.id) { AccountBindingContent(client, user) }
}

@Composable
private fun AccountBindingContent(client: AniPlayerClient, user: User) {
    val scope = rememberCoroutineScope()
    val web = remember { BangumiWeb() }
    val binding = remember { AccountBinding(client, user.id) }
    val state = binding.state
    var confirmUnbind by remember { mutableStateOf(false) }
    var showLogin by remember { mutableStateOf(false) }
    var clearFirst by remember { mutableStateOf(false) }
    var clearing by remember { mutableStateOf(false) }
    var pending by remember { mutableStateOf<PendingBangumiLogin?>(null) }
    var localError by remember { mutableStateOf("") }
    LaunchedEffect(binding) { binding.read() }

    fun beginLogin() {
        localError = ""
        try {
            if (deviceLogin(web.cookies()) == DeviceLogin.Empty) showLogin = true else clearFirst = true
        } catch (_: Exception) {
            localError = "无法打开系统登录组件，请检查 WebView 后重试"
        }
    }
    suspend fun clearLocalLogin(): Boolean {
        clearing = true
        try {
            return web.clearSession()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            return false
        } finally {
            clearing = false
        }
    }
    GlassCard(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                SoftIconBadge(icon = Icons.Default.Star, size = 40.dp, iconSize = 20.dp, cornerRadius = 12.dp)
                Text("Bangumi 账号", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            }
            Spacer(Modifier.height(6.dp))
            if (binding.retry) {
                OutlinedButton(onClick = { scope.launch { binding.read() } }) { Text("重新读取绑定状态") }
            } else if (binding.busy || state == null) {
                val hint = state?.nickname?.takeIf { it.isNotBlank() }?.let { "（上次读取为 $it）" }.orEmpty()
                Text("正在确认绑定状态…$hint", style = MaterialTheme.typography.labelSmall)
            } else if (state.bound) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    val avatarUrl = state.avatar.orEmpty()
                    if (avatarUrl.isNotBlank()) {
                        // 后端返回相对路径(/api/v1/media/image?...)——必须按服务器基址
                        // 解析成绝对 URL, Coil 对裸相对路径会当文件/资源加载失败。
                        AsyncImage(
                            model = resolveCoverUrl(avatarUrl), contentDescription = null,
                            contentScale = ContentScale.Crop,
                            modifier = Modifier.size(36.dp).clip(RoundedCornerShape(50)),
                        )
                    } else {
                        Surface(color = LightBlue, shape = RoundedCornerShape(10.dp), modifier = Modifier.size(36.dp)) {
                            Box(contentAlignment = Alignment.Center) {
                                Text(
                                    (state.nickname.orEmpty().ifBlank { "B" }).take(1).uppercase(),
                                    color = MaterialTheme.colorScheme.onPrimary, fontWeight = FontWeight.Bold,
                                )
                            }
                        }
                    }
                    Column(Modifier.weight(1f)) {
                        Text(state.nickname?.ifBlank { "Bangumi 用户" } ?: "Bangumi 用户", fontWeight = FontWeight.SemiBold)
                        Text(if (state.verified == false) "已保存，尚未验证登录" else "已绑定 · 跟随账号在所有设备生效", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    OutlinedButton(onClick = { confirmUnbind = true }) { Text("解绑") }
                }
            } else {
                Text("登录 Bangumi 账号后可发表吐槽、同步进度和评分。", style = MaterialTheme.typography.labelSmall)
                Spacer(Modifier.height(8.dp))
                Button(onClick = ::beginLogin, enabled = !clearing, modifier = Modifier.fillMaxWidth()) {
                    Text("登录 Bangumi 账号")
                }
            }
            val message = localError.ifEmpty { binding.message }
            if (message.isNotBlank()) {
                Text(
                    message, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(top = 4.dp),
                    color = if (binding.retry || localError.isNotEmpty()) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.secondary,
                )
            }
        }
    }

    if (confirmUnbind) {
        var alsoSignOut by remember { mutableStateOf(false) }
        AlertDialog(
            onDismissRequest = { confirmUnbind = false },
            title = { Text("解绑 Bangumi 账号") },
            text = {
                Column {
                    Text("解绑后，所有设备都需要重新绑定才能同步进度、发表吐槽与评分。")
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = alsoSignOut, onCheckedChange = { alsoSignOut = it })
                        Text("同时清除本应用内的 Bangumi 登录信息")
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmUnbind = false
                    localError = ""
                    val clearDevice = alsoSignOut
                    scope.launch {
                        binding.unbind()
                        if (clearDevice && !binding.retry && binding.state?.bound == false && !clearLocalLogin()) {
                            localError = "已解除云端绑定，但无法确认本机已退出登录"
                        }
                    }
                }) { Text("解绑") }
            },
            dismissButton = { TextButton(onClick = { confirmUnbind = false }) { Text("取消") } },
        )
    }
    if (clearFirst) {
        BindingConfirmation(
            "重新登录 Bangumi", "本机保留了上次登录。清除本应用内的 Bangumi 登录信息后再登录？其他设备和云端绑定不受影响。",
            "清除并重新登录", onDismiss = { clearFirst = false },
        ) {
            clearFirst = false
            scope.launch {
                if (clearLocalLogin()) showLogin = true else localError = "无法确认本机已退出登录，请重试"
            }
        }
    }
    if (showLogin) {
        BgmLoginWebViewDialog(
            web = web,
            onLoginDetected = { showLogin = false; pending = it },
            onDismiss = { showLogin = false },
            onFailure = { showLogin = false; localError = "无法确认本次登录，请重新打开登录页" },
        )
    }
    pending?.let { login ->
        BindingConfirmation(
            "确认绑定 Bangumi", "将刚刚登录的 Bangumi 账号绑定到 AniPlayer 账号「${user.username}」？绑定会在所有设备生效。",
            "确认绑定", onDismiss = { pending = null },
        ) {
            pending = null
            scope.launch { binding.bind(login) }
        }
    }
}

@Composable
private fun BindingConfirmation(
    title: String, body: String, action: String, onDismiss: () -> Unit, onConfirm: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss, title = { Text(title) }, text = { Text(body) },
        confirmButton = { TextButton(onClick = onConfirm) { Text(action) } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("取消") } },
    )
}
