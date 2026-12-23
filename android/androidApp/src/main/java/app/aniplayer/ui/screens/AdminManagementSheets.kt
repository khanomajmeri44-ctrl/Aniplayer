package app.aniplayer.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.DeleteOutline
import androidx.compose.material.icons.filled.FolderOpen
import androidx.compose.material.icons.filled.PersonAdd
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.CreateInviteRequest
import app.aniplayer.shared.model.CreateUserRequest
import app.aniplayer.shared.model.InviteRecord
import app.aniplayer.shared.model.ManagedUser
import app.aniplayer.shared.model.MediaRoot
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.ui.components.ErrorBanner
import app.aniplayer.ui.components.StatusPillBadge
import app.aniplayer.ui.components.TonalActionPill
import app.aniplayer.ui.theme.GlassAlertDialog as AlertDialog
import app.aniplayer.ui.theme.StatusDownloading
import app.aniplayer.ui.theme.StatusLanded
import app.aniplayer.ui.theme.StatusMissing
import kotlinx.coroutines.launch

/**
 * 管理员：媒体目录列表、单目录增量/全量扫描、全部扫描与全库重新刮削（对应网页媒体目录管理）。
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun MediaRootsAdminSection(client: AniPlayerClient) {
    val scope = rememberCoroutineScope()
    var roots by remember(client) { mutableStateOf<List<MediaRoot>>(emptyList()) }
    var loading by remember(client) { mutableStateOf(true) }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf("") }
    var error by remember { mutableStateOf("") }

    suspend fun loadRoots() {
        loading = true
        error = ""
        runCatching { client.services.mediaRoots() }
            .onSuccess { roots = it.items }
            .onFailure { error = it.userFacingMessage() }
        loading = false
    }

    LaunchedEffect(client) { loadRoots() }

    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            TonalActionPill(
                label = "增量扫全库",
                enabled = !busy,
                emphasized = true,
                onClick = {
                    scope.launch {
                        busy = true; error = ""; message = ""
                        runCatching { client.services.scanAllMediaRoots(full = false) }
                            .onSuccess { message = "已提交全部媒体目录增量扫描任务" }
                            .onFailure { error = it.userFacingMessage() }
                        busy = false
                    }
                },
            )
            TonalActionPill(
                label = "全量扫全库",
                enabled = !busy,
                onClick = {
                    scope.launch {
                        busy = true; error = ""; message = ""
                        runCatching { client.services.scanAllMediaRoots(full = true) }
                            .onSuccess { message = "已提交全部媒体目录全量扫描任务" }
                            .onFailure { error = it.userFacingMessage() }
                        busy = false
                    }
                },
            )
            TonalActionPill(
                label = "全库重新刮削",
                enabled = !busy,
                onClick = {
                    scope.launch {
                        busy = true; error = ""; message = ""
                        runCatching { client.services.rescrapeAllMedia() }
                            .onSuccess { message = "已提交全库重新刮削任务，可在任务页查看进度" }
                            .onFailure { error = it.userFacingMessage() }
                        busy = false
                    }
                },
            )
            IconButton(
                onClick = { scope.launch { loadRoots() } },
                enabled = !loading && !busy,
                modifier = Modifier.size(36.dp),
            ) {
                Icon(Icons.Default.Refresh, contentDescription = "刷新媒体目录", modifier = Modifier.size(18.dp))
            }
        }

        if (loading && roots.isEmpty()) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                Text("正在读取媒体目录…", style = MaterialTheme.typography.bodySmall)
            }
        } else if (roots.isEmpty()) {
            Text("暂无已配置媒体目录", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        } else {
            roots.forEach { root ->
                Surface(
                    shape = RoundedCornerShape(14.dp),
                    color = MaterialTheme.colorScheme.surfaceContainerHigh,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Icon(Icons.Default.FolderOpen, contentDescription = null, tint = MaterialTheme.colorScheme.secondary, modifier = Modifier.size(18.dp))
                            Text(
                                root.name.ifBlank { "目录 #${root.id}" },
                                style = MaterialTheme.typography.titleSmall,
                                fontWeight = FontWeight.Bold,
                                modifier = Modifier.weight(1f),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            if (root.isPrimary) {
                                StatusPillBadge(label = "主目录", accentColor = StatusDownloading)
                            }
                            if (!root.enabled) {
                                StatusPillBadge(label = "已停用", accentColor = StatusMissing)
                            }
                        }
                        root.hostPath?.takeIf { it.isNotBlank() }?.let { path ->
                            Text(path, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        root.lastError?.takeIf { it.isNotBlank() }?.let { err ->
                            Text("最近错误：$err", style = MaterialTheme.typography.labelSmall, color = StatusMissing)
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            TonalActionPill(
                                label = "增量扫描",
                                enabled = !busy && root.enabled,
                                onClick = {
                                    scope.launch {
                                        busy = true; error = ""; message = ""
                                        runCatching { client.services.scanMediaRoot(root.id, full = false) }
                                            .onSuccess { message = "已提交「${root.name}」增量扫描" }
                                            .onFailure { error = it.userFacingMessage() }
                                        busy = false
                                    }
                                },
                            )
                            TonalActionPill(
                                label = "全量扫描",
                                enabled = !busy && root.enabled,
                                onClick = {
                                    scope.launch {
                                        busy = true; error = ""; message = ""
                                        runCatching { client.services.scanMediaRoot(root.id, full = true) }
                                            .onSuccess { message = "已提交「${root.name}」全量扫描" }
                                            .onFailure { error = it.userFacingMessage() }
                                        busy = false
                                    }
                                },
                            )
                        }
                    }
                }
            }
        }

        if (message.isNotBlank()) {
            Text(message, style = MaterialTheme.typography.labelMedium, color = StatusDownloading)
        }
        ErrorBanner(error)
    }
}

/**
 * 管理员：访客只读浏览开关、用户管理（查看/新建/删除）与邀请码管理（查看/复制/新建/删除）。
 */
@Composable
internal fun UsersAndInvitesAdminSection(
    client: AniPlayerClient,
    currentUserId: String,
) {
    val scope = rememberCoroutineScope()
    val clipboard = LocalClipboardManager.current
    var users by remember(client) { mutableStateOf<List<ManagedUser>>(emptyList()) }
    var invites by remember(client) { mutableStateOf<List<InviteRecord>>(emptyList()) }
    var guestAccess by remember(client) { mutableStateOf(false) }
    var loading by remember(client) { mutableStateOf(true) }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf("") }
    var error by remember { mutableStateOf("") }
    var showCreateUser by remember { mutableStateOf(false) }
    var showCreateInvite by remember { mutableStateOf(false) }

    suspend fun loadAll() {
        loading = true
        error = ""
        runCatching { client.services.users() }
            .onSuccess { users = it.users }
            .onFailure { error = it.userFacingMessage() }
        runCatching { client.services.invites() }
            .onSuccess { invites = it.invites }
        runCatching { client.services.guestAccess() }
            .onSuccess { guestAccess = it.guestAccess }
        loading = false
    }

    LaunchedEffect(client) { loadAll() }

    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        // 访客只读浏览开关
        Surface(
            shape = RoundedCornerShape(14.dp),
            color = MaterialTheme.colorScheme.surfaceContainerHigh,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Column(Modifier.weight(1f)) {
                    Text("访客只读浏览", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    Text(
                        "开启后登录页会显示「访客登录（仅观看）」入口，访客不可下载或修改片库。",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Switch(
                    checked = guestAccess,
                    enabled = !busy,
                    onCheckedChange = { next ->
                        guestAccess = next
                        scope.launch {
                            busy = true; error = ""; message = ""
                            runCatching { client.services.setGuestAccess(next) }
                                .onSuccess {
                                    guestAccess = it.guestAccess
                                    message = if (it.guestAccess) "已开启访客浏览" else "已关闭访客浏览"
                                }
                                .onFailure {
                                    guestAccess = !next
                                    error = it.userFacingMessage()
                                }
                            busy = false
                        }
                    },
                )
            }
        }

        // 用户列表
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.fillMaxWidth()) {
            Text("用户列表（${users.size}）", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                TonalActionPill(label = "新建用户", enabled = !busy, emphasized = true, onClick = { showCreateUser = true })
                IconButton(onClick = { scope.launch { loadAll() } }, enabled = !loading && !busy, modifier = Modifier.size(34.dp)) {
                    Icon(Icons.Default.Refresh, contentDescription = "刷新", modifier = Modifier.size(18.dp))
                }
            }
        }
        if (loading && users.isEmpty()) {
            CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
        } else {
            users.forEach { managed ->
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = MaterialTheme.colorScheme.surfaceContainerHigh,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Column(Modifier.weight(1f)) {
                            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                Text(managed.username, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
                                StatusPillBadge(
                                    label = if (managed.role == "admin") "管理员" else "成员",
                                    accentColor = if (managed.role == "admin") StatusDownloading else MaterialTheme.colorScheme.secondary,
                                )
                                if (!managed.enabled) {
                                    StatusPillBadge(label = "已禁用", accentColor = StatusMissing)
                                }
                            }
                            androidx.compose.runtime.key(managed.id) { TokenLimitEditor(client, managed.id) }
                            if (managed.permissions.isNotEmpty()) {
                                Text(
                                    "权限：${managed.permissions.size} 项",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                        if (managed.id != currentUserId && managed.role != "admin") {
                            IconButton(
                                enabled = !busy,
                                onClick = {
                                    scope.launch {
                                        busy = true; error = ""; message = ""
                                        runCatching { client.services.deleteUser(managed.id) }
                                            .onSuccess {
                                                message = "已删除用户 ${managed.username}"
                                                loadAll()
                                            }
                                            .onFailure { error = it.userFacingMessage() }
                                        busy = false
                                    }
                                },
                            ) {
                                Icon(Icons.Default.DeleteOutline, contentDescription = "删除用户", tint = StatusMissing)
                            }
                        }
                    }
                }
            }
        }

        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.45f))

        // 邀请码列表
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.fillMaxWidth()) {
            Text("邀请码（${invites.size}）", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            TonalActionPill(label = "生成邀请码", enabled = !busy, emphasized = true, onClick = { showCreateInvite = true })
        }
        if (invites.isEmpty()) {
            Text("暂无邀请码，可点击上方生成后发给好友注册。", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        } else {
            invites.forEach { inv ->
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = MaterialTheme.colorScheme.surfaceContainerHigh,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Column(Modifier.weight(1f)) {
                            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                Text(inv.code, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Bold)
                                when {
                                    inv.disabled -> StatusPillBadge(label = "已停用", accentColor = StatusMissing)
                                    inv.expired -> StatusPillBadge(label = "已过期", accentColor = StatusMissing)
                                    inv.usedCount >= inv.maxUses -> StatusPillBadge(label = "已用完", accentColor = MaterialTheme.colorScheme.secondary)
                                    else -> StatusPillBadge(label = "可用", accentColor = StatusDownloading)
                                }
                            }
                            val detail = listOfNotNull(
                                inv.name?.takeIf { it.isNotBlank() },
                                "已用 ${inv.usedCount}/${inv.maxUses}",
                            ).joinToString(" · ")
                            Text(detail, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        IconButton(onClick = {
                            clipboard.setText(AnnotatedString(inv.code))
                            message = "已复制邀请码 ${inv.code}"
                        }) {
                            Icon(Icons.Default.ContentCopy, contentDescription = "复制邀请码", modifier = Modifier.size(18.dp))
                        }
                        IconButton(
                            enabled = !busy,
                            onClick = {
                                scope.launch {
                                    busy = true; error = ""; message = ""
                                    runCatching { client.services.deleteInvite(inv.id) }
                                        .onSuccess {
                                            message = "已删除邀请码 ${inv.code}"
                                            loadAll()
                                        }
                                        .onFailure { error = it.userFacingMessage() }
                                    busy = false
                                }
                            },
                        ) {
                            Icon(Icons.Default.DeleteOutline, contentDescription = "删除邀请码", tint = StatusMissing, modifier = Modifier.size(18.dp))
                        }
                    }
                }
            }
        }

        if (message.isNotBlank()) {
            Text(message, style = MaterialTheme.typography.labelMedium, color = StatusDownloading)
        }
        ErrorBanner(error)
    }

    if (showCreateUser) {
        var newUsername by remember { mutableStateOf("") }
        var newPassword by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { showCreateUser = false },
            title = { Text("新建用户") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(
                        value = newUsername,
                        onValueChange = { newUsername = it },
                        label = { Text("用户名") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        value = newPassword,
                        onValueChange = { newPassword = it },
                        label = { Text("初始密码（至少 8 位）") },
                        visualTransformation = PasswordVisualTransformation(),
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            },
            dismissButton = { TextButton(onClick = { showCreateUser = false }) { Text("取消") } },
            confirmButton = {
                Button(
                    enabled = !busy && newUsername.isNotBlank() && newPassword.length >= 8,
                    onClick = {
                        scope.launch {
                            busy = true; error = ""; message = ""
                            runCatching {
                                client.services.createUser(
                                    CreateUserRequest(username = newUsername.trim(), password = newPassword),
                                )
                            }.onSuccess {
                                showCreateUser = false
                                message = "已创建用户 ${newUsername.trim()}"
                                loadAll()
                            }.onFailure { error = it.userFacingMessage() }
                            busy = false
                        }
                    },
                ) { Text("创建") }
            },
        )
    }

    if (showCreateInvite) {
        var inviteName by remember { mutableStateOf("") }
        var maxUses by remember { mutableStateOf("1") }
        var expiresDays by remember { mutableStateOf("7") }
        AlertDialog(
            onDismissRequest = { showCreateInvite = false },
            title = { Text("生成邀请码") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(
                        value = inviteName,
                        onValueChange = { inviteName = it },
                        label = { Text("备注名称（可选）") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(
                            value = maxUses,
                            onValueChange = { maxUses = it.filter(Char::isDigit).take(3) },
                            label = { Text("可用次数") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                        OutlinedTextField(
                            value = expiresDays,
                            onValueChange = { expiresDays = it.filter(Char::isDigit).take(3) },
                            label = { Text("有效天数") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
            },
            dismissButton = { TextButton(onClick = { showCreateInvite = false }) { Text("取消") } },
            confirmButton = {
                Button(
                    enabled = !busy,
                    onClick = {
                        scope.launch {
                            busy = true; error = ""; message = ""
                            runCatching {
                                client.services.createInvite(
                                    CreateInviteRequest(
                                        name = inviteName.trim().takeIf { it.isNotBlank() },
                                        maxUses = maxUses.toIntOrNull()?.coerceAtLeast(1) ?: 1,
                                        expiresDays = expiresDays.toIntOrNull()?.coerceAtLeast(1) ?: 7,
                                    ),
                                )
                            }.onSuccess { created ->
                                showCreateInvite = false
                                val code = created.invite?.code
                                if (!code.isNullOrBlank()) {
                                    clipboard.setText(AnnotatedString(code))
                                    message = "已生成邀请码 $code（已复制到剪贴板）"
                                } else {
                                    message = "邀请码已生成"
                                }
                                loadAll()
                            }.onFailure { error = it.userFacingMessage() }
                            busy = false
                        }
                    },
                ) { Text("生成") }
            },
        )
    }
}


@Composable
private fun TokenLimitEditor(client: AniPlayerClient, owner: String) {
    val scope = rememberCoroutineScope()
    var editing by remember { mutableStateOf(false) }
    var draft by remember { mutableStateOf("") }
    var ready by remember { mutableStateOf(false) }
    var note by remember { mutableStateOf("") }
    TextButton(onClick = { editing = !editing }) { Text(if (editing) "收起额度" else "小寻每日 Token") }
    if (!editing) return
    LaunchedEffect(client, owner) {
        ready = false
        runCatching { client.services.agentBalance(owner) }
            .onSuccess {
                draft = it.dailyLimit?.toString().orEmpty()
                note = "今日已用 " + it.used
                ready = true
            }.onFailure { note = it.userFacingMessage() }
    }
    OutlinedTextField(value = draft, singleLine = true, enabled = ready,
        onValueChange = { value -> if (value.all { it in '0'..'9' }) draft = value },
        label = { Text("留空不限量，0 停用") })
    Text(note, style = MaterialTheme.typography.labelSmall)
    val limit = draft.toLongOrNull()
    TextButton(enabled = ready && (draft.isEmpty() || (limit != null && limit <= 9007199254740991L)), onClick = {
        ready = false
        scope.launch {
            runCatching { client.services.saveAgentBalance(owner, limit) }
                .onSuccess { note = "已保存，今日已用 " + it.used }
                .onFailure { note = it.userFacingMessage() }
            ready = true
        }
    }) { Text("保存额度") }
}
