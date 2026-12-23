package app.aniplayer.ui

import android.Manifest
import android.content.pm.PackageManager
import android.graphics.Bitmap

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.QrCode2
import androidx.compose.material.icons.filled.Verified
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LocalLifecycleOwner
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.QrCredentials
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.shared.network.QrLoginCodec
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeWriter
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.util.concurrent.Executors

private const val QR_POLL_MILLIS = 1500L

/** zxing 生成登录二维码位图（与网页一致的纠错级别与留边）。 */
internal fun qrBitmap(text: String, size: Int = 640): Bitmap {
    val hints = mapOf(
        com.google.zxing.EncodeHintType.ERROR_CORRECTION to com.google.zxing.qrcode.decoder.ErrorCorrectionLevel.M,
        com.google.zxing.EncodeHintType.MARGIN to 2,
    )
    val matrix = QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, size, size, hints)
    val pixels = IntArray(size * size)
    for (y in 0 until size) {
        for (x in 0 until size) {
            pixels[y * size + x] = if (matrix[x, y]) android.graphics.Color.rgb(0x17, 0x35, 0x54) else android.graphics.Color.WHITE
        }
    }
    return Bitmap.createBitmap(pixels, size, size, Bitmap.Config.ARGB_8888)
}

/**
 * 登录页「扫码登录」：本机为被授权端。
 * qr/start 生成二维码 → 轮询 qr/exchange（1.5s）→ authenticated 后回调；离开/刷新时 qr/cancel。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun QrExchangeScreen(client: AniPlayerClient, onAuthenticated: () -> Unit, onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    // 侧滑/系统返回：本页是布尔开关承载的全屏页, 不拦返回手势会直接结束 Activity 退到桌面。
    androidx.activity.compose.BackHandler { onBack() }
    var ticket by remember { mutableStateOf<app.aniplayer.shared.model.QrLoginTicket?>(null) }
    var qrImage by remember { mutableStateOf<Bitmap?>(null) }
    var secondsLeft by remember { mutableIntStateOf(0) }
    var approved by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var generation by remember { mutableIntStateOf(0) }

    suspend fun start() {
        error = ""
        ticket = null
        qrImage = null
        approved = false
        runCatching {
            val created = client.services.qrStart()
            ticket = created
            qrImage = qrBitmap(QrLoginCodec.build(QrCredentials(created.ticket, created.secret), client.baseUrl))
            secondsLeft = created.expiresAt.toInt() - (System.currentTimeMillis() / 1000).toInt()
        }.onFailure { error = it.userFacingMessage() }
    }

    LaunchedEffect(generation) {
        start()
        // 轮询兑换；approved 中间态展示确认提示，authenticated 结束。
        // 二维码过期即停：继续轮询只会对失效 ticket 每 1.5s 空转请求。
        while (isActive) {
            delay(QR_POLL_MILLIS)
            if (secondsLeft <= 0) return@LaunchedEffect
            val current = ticket ?: continue
            runCatching { client.services.qrExchange(QrCredentials(current.ticket, current.secret)) }
                .onSuccess { status ->
                    when (status.state) {
                        "authenticated" -> {
                            approved = true
                            client.restoreSession()
                            onAuthenticated()
                        }
                        "approved" -> approved = true
                        else -> approved = false
                    }
                }
        }
    }
    LaunchedEffect(secondsLeft) {
        if (secondsLeft > 0) {
            delay(1_000)
            secondsLeft -= 1
        }
    }
    DisposableEffect(Unit) {
        onDispose {
            ticket?.let { current ->
                scope.launch {
                    runCatching { client.services.qrCancel(QrCredentials(current.ticket, current.secret)) }
                }
            }
        }
    }

    Scaffold(topBar = {
        androidx.compose.material3.TopAppBar(
            title = { Text("扫码登录", fontWeight = FontWeight.Bold) },
            navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "返回") } },
        )
    }) { padding ->
        Column(
            Modifier.padding(padding).fillMaxSize().padding(24.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            if (error.isNotBlank()) {
                Text(error, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(bottom = 12.dp))
                Button(onClick = { generation++ }) { Text("重新生成") }
                return@Column
            }
            Box(
                Modifier.size(260.dp).clip(RoundedCornerShape(24.dp)).background(Color.White),
                contentAlignment = Alignment.Center,
            ) {
                val image = qrImage
                when {
                    image != null && secondsLeft > 0 -> Image(image.asImageBitmap(), "登录二维码", Modifier.fillMaxSize())
                    approved && secondsLeft > 0 -> Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Icon(Icons.Default.Verified, null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(48.dp))
                        Text("已在其他设备确认，正在登录…", modifier = Modifier.padding(top = 8.dp))
                    }
                    else -> Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text("二维码已过期", fontWeight = FontWeight.Bold)
                        OutlinedButton(onClick = { generation++ }, modifier = Modifier.padding(top = 10.dp)) { Text("刷新") }
                    }
                }
            }
            Spacer(Modifier.height(16.dp))
            Text(
                when {
                    approved -> "已授权，正在登录…"
                    secondsLeft > 0 -> "使用另一台已登录的设备扫码，剩余 $secondsLeft 秒"
                    else -> "二维码已过期，请刷新"
                },
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (ticket == null && error.isBlank()) {
                CircularProgressIndicator(Modifier.padding(top = 12.dp))
            }
        }
    }
}

/**
 * 已登录设备的「扫码授权」：相机扫码 → inspect 展示设备 → approve。
 * 相机权限仅在进入本页时按需申请；离开即取消监听。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun QrApproveScreen(client: AniPlayerClient, onDone: () -> Unit, onBack: () -> Unit) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val scope = rememberCoroutineScope()
    var hasPermission by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED,
        )
    }
    var scanning by remember { mutableStateOf(hasPermission) }
    var credentials by remember { mutableStateOf<QrCredentials?>(null) }
    var inspecting by remember { mutableStateOf(false) }
    var device by remember { mutableStateOf("") }
    var approved by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    // 侧滑/系统返回：已授权态=完成, 其余=离开本页（与顶栏返回箭头一致）。
    androidx.activity.compose.BackHandler {
        if (approved) onDone() else onBack()
    }

    val permissionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        hasPermission = granted
        scanning = granted
        if (!granted) error = "需要相机权限才能扫描登录二维码"
    }
    LaunchedEffect(Unit) {
        if (!hasPermission) permissionLauncher.launch(Manifest.permission.CAMERA)
    }

    fun onScanned(raw: String) {
        if (credentials != null || inspecting) return
        val parsed = runCatching { QrLoginCodec.parse(raw) }.getOrElse { error = it.message ?: "二维码无效"; return }
        credentials = parsed
        inspecting = true
        scope.launch {
            runCatching { client.services.qrInspect(parsed) }
                .onSuccess { status -> device = status.device ?: "未知设备" }
                .onFailure { error = it.userFacingMessage() }
                .also { inspecting = false }
        }
    }

    Scaffold(topBar = {
        androidx.compose.material3.TopAppBar(
            title = { Text("扫码授权登录", fontWeight = FontWeight.Bold) },
            navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "返回") } },
        )
    }) { padding ->
        Column(Modifier.padding(padding).fillMaxSize().padding(20.dp), horizontalAlignment = Alignment.CenterHorizontally) {
            when {
                approved -> Column(
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.Center,
                    modifier = Modifier.fillMaxSize(),
                ) {
                    Icon(Icons.Default.Verified, null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(64.dp))
                    Text("已授权该设备登录", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 12.dp))
                    Button(onClick = onDone, modifier = Modifier.padding(top = 16.dp)) { Text("完成") }
                }
                credentials != null -> Column(
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.Center,
                    modifier = Modifier.fillMaxSize(),
                ) {
                    Icon(Icons.Default.QrCode2, null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(56.dp))
                    Text("确认授权登录？", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 12.dp))
                    Text("请求设备：$device", color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 4.dp))
                    if (inspecting) CircularProgressIndicator(Modifier.padding(top = 10.dp))
                    if (error.isNotBlank()) Text(error, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(top = 8.dp))
                    Row(Modifier.padding(top = 16.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        OutlinedButton(onClick = {
                            credentials?.let { scope.launch { runCatching { client.services.qrCancel(it) } } }
                            credentials = null
                            scanning = true
                        }) { Text("取消") }
                        Button(enabled = !inspecting, onClick = {
                            scope.launch {
                                credentials?.let { parsed ->
                                    runCatching { client.services.qrApprove(parsed) }
                                        .onSuccess { status ->
                                            if (status.state == "approved" || status.state == "authenticated") {
                                                approved = true
                                            } else {
                                                error = "授权未完成，请重试"
                                            }
                                        }
                                        .onFailure { error = it.userFacingMessage() }
                                }
                            }
                        }) { Text("确认授权") }
                    }
                }
                hasPermission && scanning -> Box(
                    Modifier.fillMaxWidth().height(360.dp).clip(RoundedCornerShape(20.dp)).background(Color.Black),
                ) {
                    CameraScanner(modifier = Modifier.fillMaxSize(), onScanned = ::onScanned)
                    Text(
                        "对准另一台设备上的 AniPlayer 登录二维码",
                        color = Color.White,
                        style = MaterialTheme.typography.labelMedium,
                        modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 16.dp),
                    )
                }
                else -> Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.fillMaxSize(), verticalArrangement = Arrangement.Center) {
                    Text(error.ifBlank { "需要相机权限才能扫码" }, color = MaterialTheme.colorScheme.error)
                    Button(onClick = { permissionLauncher.launch(Manifest.permission.CAMERA) }, modifier = Modifier.padding(top = 12.dp)) { Text("授予权限") }
                }
            }
        }
    }
}

@Composable
private fun CameraScanner(modifier: Modifier = Modifier, onScanned: (String) -> Unit) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val executor = remember { Executors.newSingleThreadExecutor() }
    val reader = remember { MultiFormatReader().apply { setHints(mapOf(DecodeHintType.TRY_HARDER to true)) } }
    val previewView = remember { PreviewView(context) }
    DisposableEffect(lifecycleOwner) {
        val providerFuture = ProcessCameraProvider.getInstance(context)
        providerFuture.addListener({
            val provider = providerFuture.get()
            val preview = Preview.Builder().build().also { it.setSurfaceProvider(previewView.surfaceProvider) }
            val analysis = ImageAnalysis.Builder()
                .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                .build()
                .also { it.setAnalyzer(executor) { image -> analyzeFrame(image, reader, onScanned) } }
            provider.unbindAll()
            runCatching {
                provider.bindToLifecycle(lifecycleOwner, CameraSelector.DEFAULT_BACK_CAMERA, preview, analysis)
            }
        }, ContextCompat.getMainExecutor(context))
        onDispose {
            runCatching { ProcessCameraProvider.getInstance(context).get().unbindAll() }
            executor.shutdown()
        }
    }
    androidx.compose.ui.viewinterop.AndroidView(factory = { previewView }, modifier = modifier)
}

/** 解析一帧 YUV；解码失败（无二维码）静默返回。 */
private fun analyzeFrame(image: ImageProxy, reader: MultiFormatReader, onScanned: (String) -> Unit) {
    val text = runCatching {
        val plane = image.planes[0]
        val buffer = plane.buffer
        val bytes = ByteArray(buffer.remaining())
        buffer.get(bytes)
        val rotated = image.imageInfo.rotationDegrees % 180 != 0
        val width = if (rotated) image.height else image.width
        val height = if (rotated) image.width else image.height
        val straight = if (rotated) rotateYuv90(bytes, image.width, image.height) else bytes
        val source = PlanarYUVLuminanceSource(straight, width, height, 0, 0, width, height, false)
        reader.decodeWithState(BinaryBitmap(HybridBinarizer(source))).text
    }.getOrNull()
    runCatching { reader.reset() }
    image.close()
    if (!text.isNullOrBlank()) onScanned(text)
}

private fun rotateYuv90(data: ByteArray, width: Int, height: Int): ByteArray {
    val out = ByteArray(data.size)
    var index = 0
    for (x in 0 until width) {
        for (y in height - 1 downTo 0) {
            out[index++] = data[y * width + x]
        }
    }
    return out
}
