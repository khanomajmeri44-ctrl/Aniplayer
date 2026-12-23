package app.aniplayer.ui.screens

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.PreferencesPatch
import app.aniplayer.shared.model.UiFontEntry
import app.aniplayer.ui.theme.GlassCard
import app.aniplayer.ui.theme.ThemeState
import app.aniplayer.ui.theme.UiFace
import app.aniplayer.ui.theme.UiFontState
import app.aniplayer.ui.theme.bundledUiFaces
import app.aniplayer.ui.theme.localFont
import app.aniplayer.ui.theme.readFontUpload
import app.aniplayer.ui.theme.signedInFontOwner
import app.aniplayer.ui.theme.uploadedFace
import app.aniplayer.ui.theme.validUploadName
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

private fun fontDocument(context: Context, uri: Uri): Pair<String, ByteArray> {
    val resolver = context.contentResolver
    val fields = arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE)
    val (name, declared) = resolver.query(uri, fields, null, null, null)?.use { cursor ->
        check(cursor.moveToFirst()) { "无法读取字体信息" }
        val size = cursor.getColumnIndex(OpenableColumns.SIZE)
        val display = cursor.getString(cursor.getColumnIndexOrThrow(OpenableColumns.DISPLAY_NAME)).orEmpty()
        display to (if (size < 0 || cursor.isNull(size)) null else cursor.getLong(size))
    } ?: error("无法读取所选文件")
    require(validUploadName(name)) { "请使用 1 至 48 位字母、数字、横线或下划线命名，避免与内置字体重名" }
    val bytes = resolver.openInputStream(uri)?.use { readFontUpload(it, declared) } ?: error("无法读取所选文件")
    return name to bytes
}

@Composable
internal fun UiFontSection(client: AniPlayerClient, scope: CoroutineScope, isAdmin: Boolean) {
    val context = LocalContext.current
    val owner = client.signedInFontOwner()
    val writes = remember(client, owner) { Mutex() }
    var fonts by remember(client, owner) { mutableStateOf<List<UiFontEntry>>(emptyList()) }
    var uploading by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf("") }
    var error by remember { mutableStateOf(false) }
    var deleting by remember { mutableStateOf<UiFace?>(null) }
    var generation by remember(client, owner) { mutableIntStateOf(0) }

    fun active() = owner != null && owner == client.signedInFontOwner()
    fun report(text: String, failed: Boolean = true) {
        message = text
        error = failed
    }
    fun save(patch: PreferencesPatch) {
        scope.launch {
            writes.withLock {
                if (!active()) return@withLock
                try {
                    client.services.patchPreferences(patch)
                } catch (cancel: CancellationException) {
                    throw cancel
                } catch (_: Exception) {
                    if (active()) report("已在本机应用，保存到账号失败，请重新选择")
                }
            }
        }
    }
    fun select(id: String) {
        report("", false)
        ThemeState.applyUiFont(context, id, client.baseUrl, fonts)
        save(PreferencesPatch(uiFont = id, expectedUserId = owner))
    }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri == null || !isAdmin || !active()) return@rememberLauncherForActivityResult
        uploading = true
        scope.launch {
            try {
                val (name, bytes) = withContext(Dispatchers.IO) { fontDocument(context, uri) }
                if (!active()) return@launch
                val payload = client.services.uploadUiFont(bytes, name)
                if (!active()) return@launch
                generation++
                fonts = payload.fonts
                if (ThemeState.uiFontId == name.substringBefore('.')) {
                    ThemeState.applyUiFont(context, ThemeState.uiFontId, client.baseUrl, fonts)
                }
                report("字体已上传", false)
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (invalid: IllegalArgumentException) {
                report("请检查文件名、格式和大小，避免与内置字体重名")
            } catch (_: Exception) {
                report("上传失败，请检查字体文件和连接后重试")
            } finally {
                uploading = false
            }
        }
    }
    LaunchedEffect(client, owner) {
        val original = generation
        try {
            val response = client.services.uiFonts()
            if (owner == client.signedInFontOwner() && original == generation) fonts = response.fonts
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: Exception) {
            if (active() && original == generation) report("暂时无法读取自定义字体")
        }
    }

    val current = ThemeState.uiFontId.ifEmpty { "default" }
    val custom = remember(fonts) { fonts.mapNotNull(::uploadedFace).distinctBy { it.id } }
    Column {
        FontScalePicker { save(PreferencesPatch(uiFontScale = it.toDouble(), expectedUserId = owner)) }
        Spacer(Modifier.height(12.dp))
        Text("界面字体", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        Text(
            "选择后应用到全站。网络字体按需下载，设备缺少本地字体时会使用系统替代字体。",
            style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        if (UiFontState.pending) {
            LinearProgressIndicator(modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp))
            Text("正在加载字体…", style = MaterialTheme.typography.labelSmall)
        }
        if (UiFontState.problem.isNotEmpty()) {
            Text(UiFontState.problem, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.error)
        }
        Spacer(Modifier.height(8.dp))
        GlassCard(modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.fillMaxWidth().padding(10.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                (bundledUiFaces.values + custom).chunked(2).forEach { pair ->
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        pair.forEach { face ->
                            UiFontOptionCard(
                                face, selected = current == face.id, modifier = Modifier.weight(1f),
                                onDelete = if (isAdmin && face in custom) ({ deleting = face }) else null,
                                onPick = { select(face.id) },
                            )
                        }
                        if (pair.size == 1) Spacer(Modifier.weight(1f))
                    }
                }
            }
        }
        if (isAdmin) {
            OutlinedButton(
                enabled = !uploading, modifier = Modifier.heightIn(min = 48.dp).padding(top = 6.dp),
                onClick = {
                    launcher.launch(arrayOf("font/*", "application/octet-stream", "application/x-font-ttf",
                        "application/vnd.ms-opentype", "application/font-woff"))
                },
            ) { Text(if (uploading) "正在上传…" else "上传自定义字体") }
            Text(
                "限 40 MB。支持 TTF、OTF、TTC 和网页字体 WOFF、WOFF2。文件名仅限字母、数字、横线和下划线。",
                style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (message.isNotEmpty()) Text(
            message, style = MaterialTheme.typography.labelSmall,
            color = if (error) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
    deleting?.takeIf { isAdmin }?.let { face ->
        AlertDialog(
            onDismissRequest = { deleting = null },
            title = { Text("删除自定义字体？") },
            text = { Text("删除「" + face.title + "」后，其他用户也无法继续选择这款字体。") },
            confirmButton = {
                TextButton(onClick = {
                    deleting = null
                    scope.launch {
                        if (!active()) return@launch
                        try {
                            val response = client.services.deleteUiFont(face.id)
                            if (!active()) return@launch
                            generation++
                            fonts = response.fonts
                            if (ThemeState.uiFontId == face.id) select("default")
                            report("字体已删除", false)
                        } catch (cancel: CancellationException) {
                            throw cancel
                        } catch (_: Exception) {
                            report("字体删除失败，请重试")
                        }
                    }
                }) { Text("确认删除", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(onClick = { deleting = null }) { Text("取消") } },
        )
    }
}

@Composable
private fun FontScalePicker(save: (Float) -> Unit) {
    val context = LocalContext.current
    val scale = ThemeState.uiFontScale
    Text("界面字号", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
    Text("拖动滑块预览，松手后保存。", style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant)
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
        Slider(
            value = scale, valueRange = 0.85f..1.3f, modifier = Modifier.weight(1f),
            onValueChange = { ThemeState.applyUiFontScale(context, it) },
            onValueChangeFinished = { save(ThemeState.uiFontScale) },
        )
        if (kotlin.math.abs(scale - 1f) > 0.001f) {
            TextButton(onClick = {
                ThemeState.applyUiFontScale(context, 1f)
                save(1f)
            }) { Text("重置") }
        }
    }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        Text("小", style = MaterialTheme.typography.labelSmall)
        Text(if (kotlin.math.abs(scale - 1f) <= 0.001f) "标准" else (scale * 100).toInt().toString() + "%",
            style = MaterialTheme.typography.labelSmall)
        Text("大", style = MaterialTheme.typography.labelSmall)
    }
}

@Composable
private fun UiFontOptionCard(
    face: UiFace, selected: Boolean, modifier: Modifier, onDelete: (() -> Unit)?, onPick: () -> Unit,
) {
    val shape = RoundedCornerShape(12.dp)
    val colors = MaterialTheme.colorScheme
    val preview = remember(face.id) { localFont(face.id) }
    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = modifier.clip(shape).background(if (selected) colors.primary.copy(alpha = .08f) else colors.surface)
            .border(if (selected) 2.dp else 1.dp, if (selected) colors.primary else colors.outlineVariant, shape)
            .selectable(selected, role = Role.RadioButton, onClick = onPick).padding(8.dp),
    ) {
        Text("字 Aa", fontFamily = if (selected) ThemeState.uiFontFamily else preview,
            style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold, maxLines = 1)
        Text(face.title, style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold,
            maxLines = 1, overflow = TextOverflow.Ellipsis)
        Text(face.note, style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
        if (onDelete != null) {
            TextButton(onClick = onDelete) { Text("删除", style = MaterialTheme.typography.labelSmall, color = colors.error) }
        }
    }
}
