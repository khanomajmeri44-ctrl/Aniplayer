package app.aniplayer.ui.screens

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import app.aniplayer.platform.SplashImageStore
import app.aniplayer.platform.SplashThemeSync
import app.aniplayer.shared.AniPlayerClient
import kotlinx.coroutines.launch

@Composable
internal fun SplashImageCard(context: android.content.Context, client: AniPlayerClient) {
    var hasCustom by remember { mutableStateOf(SplashImageStore.hasCustom(context)) }
    var generation by remember { mutableIntStateOf(0) }
    var saving by remember { mutableStateOf(false) }
    var saveFailed by remember { mutableStateOf(false) }
    var randomOn by remember { mutableStateOf(SplashImageStore.isRandomEnabled(context)) }
    val setRandom: (Boolean) -> Unit = { enabled ->
        SplashImageStore.setRandomEnabled(context, enabled)
        randomOn = enabled
        if (enabled) SplashThemeSync.downloadMissingAll(context, client.baseUrl)
    }
    var preview by remember(hasCustom, generation) { mutableStateOf<android.graphics.Bitmap?>(null) }
    LaunchedEffect(hasCustom, generation) {
        if (hasCustom) {
            preview = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                SplashImageStore.decode(context, 600, 1_200)
            }
        } else {
            preview = null
        }
    }
    // 保存走 IO 协程：saveFromUri 是整文件流拷贝，相册原图多 MB，在
    // ActivityResult 回调（主线程）里同步做会掉帧甚至 ANR。
    val pickScope = rememberCoroutineScope()
    val picker = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.OpenDocument(),
    ) { uri ->
        if (uri != null) {
            pickScope.launch {
                saving = true
                saveFailed = false
                try {
                    val saved = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                        SplashImageStore.saveFromUri(context, uri)
                    }
                    if (saved) {
                        hasCustom = true
                        generation++
                    } else {
                        saveFailed = true
                    }
                } finally {
                    saving = false
                }
            }
        }
    }
    Column {
        Text(
            "每套主题配有专属启动图，切换主题后按需从服务器下载（不随 APK 打包）。已设置自定义图时，切主题会先询问是否改用主题启动图。",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.height(10.dp))
        val themeKey = app.aniplayer.ui.theme.ThemeState.paletteKey
        val syncState = SplashThemeSync.stateOf(themeKey)
        val themeReady = SplashImageStore.hasTheme(context, themeKey)
        val customActive = SplashImageStore.isCustomActive(context) && hasCustom
        Text(
            when {
                customActive -> "当前：自定义启动图"
                randomOn -> "当前：随机启动图（本次：${SplashImageStore.randomLaunchKey}）"
                themeReady -> "当前：「${app.aniplayer.ui.theme.ThemeState.palette.name}」主题启动图"
                themeKey.isNotEmpty() -> "当前：默认启动图（主题启动图未下载）"
                else -> "当前：默认启动图"
            },
            style = MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.Bold,
        )
        Spacer(Modifier.height(10.dp))
        // 随机启动图：开启后每次冷启动从 12 套官方启动图随机一张（自定义图优先），并后台补齐缺失图。
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(12.dp))
                .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f))
                .clickable { setRandom(!randomOn) }
                .padding(horizontal = 12.dp, vertical = 8.dp),
        ) {
            Column(Modifier.weight(1f)) {
                Text("随机启动图", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold)
                Text(
                    "每次启动随机使用一套主题启动图；缺失的会在后台按需下载。自定义启动图优先。",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            androidx.compose.material3.Switch(
                checked = randomOn,
                onCheckedChange = setRandom,
            )
        }
        Spacer(Modifier.height(4.dp))
        if (syncState.status == SplashThemeSync.Status.Downloading) {
            Spacer(Modifier.height(8.dp))
            androidx.compose.material3.LinearProgressIndicator(
                progress = { syncState.progress / 100f },
                modifier = Modifier.fillMaxWidth(),
            )
            Text(
                "正在下载主题启动图 ${syncState.progress}%",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (SplashImageStore.validThemeKey(themeKey) && syncState.status != SplashThemeSync.Status.Downloading) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
                if (syncState.status == SplashThemeSync.Status.Failed) {
                    Text("主题启动图下载失败", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.error)
                }
                if (!themeReady || syncState.status == SplashThemeSync.Status.Failed) {
                    androidx.compose.material3.TextButton(colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary), onClick = {
                        SplashThemeSync.download(context, client.baseUrl, themeKey)
                    }) { Text(if (syncState.status == SplashThemeSync.Status.Failed) "重试下载" else "下载主题启动图") }
                }
            }
        }
        Spacer(Modifier.height(4.dp))
        if (hasCustom) {
            preview?.let { bitmap ->
                Image(
                    bitmap = bitmap.asImageBitmap(),
                    contentDescription = "当前自定义启动图预览",
                    contentScale = ContentScale.Crop,
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(180.dp)
                        .clip(RoundedCornerShape(12.dp)),
                )
            }
        }
        if (saveFailed) {
            Text("无法读取这张图片，原启动图已保留", color = MaterialTheme.colorScheme.error)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 10.dp)) {
            Button(enabled = !saving, onClick = { picker.launch(arrayOf("image/*")) }) {
                Text(if (hasCustom) "更换启动图" else "选择启动图")
            }
            if (hasCustom) {
                OutlinedButton(enabled = !saving, colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.secondary), onClick = {
                    SplashImageStore.clear(context)
                    hasCustom = false
                    saveFailed = false
                    preview = null
                }) { Text("恢复默认") }
            }
        }
    }
}
