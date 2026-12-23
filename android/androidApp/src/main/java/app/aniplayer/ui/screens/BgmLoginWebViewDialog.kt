package app.aniplayer.ui.screens

import android.graphics.Bitmap
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import app.aniplayer.bangumi.*
import app.aniplayer.ui.theme.topContentInsets
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive

@Composable
internal fun BgmLoginWebViewDialog(
    web: BangumiWeb,
    onLoginDetected: (PendingBangumiLogin) -> Unit,
    onDismiss: () -> Unit,
    onFailure: () -> Unit,
) {
    // Re-read immediately before creating the browser. A cancelled sheet may have
    // left a cookie between the button click and composition of this dialog.
    val capture = remember {
        runCatching {
            val initial = web.cookies()
            check(deviceLogin(initial) == DeviceLogin.Empty)
            BangumiLoginCapture(initial)
        }.getOrNull()
    }
    var failed by remember { mutableStateOf(false) }
    var agent by remember { mutableStateOf<String?>(null) }
    val latestLogin by rememberUpdatedState(onLoginDetected)
    val latestFailure by rememberUpdatedState(onFailure)
    LaunchedEffect(capture, failed) {
        if (capture == null || failed) {
            latestFailure()
            return@LaunchedEffect
        }
        while (isActive) {
            delay(600)
            val cookie = try {
                web.cookies()
            } catch (_: Exception) {
                latestFailure()
                return@LaunchedEffect
            }
            val result = capture.take(cookie, agent) ?: continue
            latestLogin(result)
            return@LaunchedEffect
        }
    }
    if (capture == null || failed) return
    Dialog(onDismissRequest = onDismiss, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Column(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.surface).topContentInsets()) {
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                IconButton(onClick = onDismiss) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回") }
                Text("登录 bgm.tv（登录后返回确认绑定）", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            }
            AndroidView(
                factory = { ctx ->
                    WebView(ctx).apply {
                        settings.allowFileAccess = false
                        settings.allowContentAccess = false
                        settings.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                        // Required by the site's interactive login and verification form.
                        settings.javaScriptEnabled = true
                        settings.domStorageEnabled = true
                        settings.useWideViewPort = true
                        settings.loadWithOverviewMode = true
                        agent = settings.userAgentString
                        webViewClient = object : WebViewClient() {
                            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
                                request.isForMainFrame && !isBangumiLoginPage(request.url.toString())

                            override fun onPageStarted(view: WebView, url: String?, favicon: Bitmap?) {
                                capture.pageChanged(null)
                                if (!isBangumiLoginPage(url)) {
                                    view.stopLoading()
                                    failed = true
                                }
                            }

                            override fun onPageCommitVisible(view: WebView, url: String?) {
                                capture.pageChanged(url)
                            }

                            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                                if (request.isForMainFrame) failed = true
                            }
                        }
                        loadUrl("https://bgm.tv/login")
                    }
                },
                modifier = Modifier.fillMaxWidth().weight(1f),
                onRelease = { webView ->
                    capture.pageChanged(null)
                    webView.stopLoading()
                    webView.destroy()
                },
            )
        }
    }
}
