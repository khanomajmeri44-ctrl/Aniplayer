package app.aniplayer.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import app.aniplayer.BuildConfig
import app.aniplayer.R
import app.aniplayer.config.ServerEndpoint

/** Self-hosted builds have no implicit connection target. Reuse the regular login flow after selection. */
@Composable
internal fun ServerSetupScreen(connect: (String) -> Unit) {
    var address by rememberSaveable { mutableStateOf("") }
    var showError by rememberSaveable { mutableStateOf(false) }
    fun submit() {
        val endpoint = ServerEndpoint.select(address, "", BuildConfig.DEBUG)
        if (endpoint == null) showError = true else connect(endpoint)
    }
    Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
        Box(
            Modifier.safeDrawingPadding().imePadding().verticalScroll(rememberScrollState()).padding(24.dp),
            contentAlignment = Alignment.Center,
        ) {
            Column(
                Modifier.widthIn(max = 460.dp).fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(16.dp),
            ) {
                Image(
                    painterResource(R.drawable.login_hero), contentDescription = null,
                    modifier = Modifier.fillMaxWidth().height(178.dp).clip(RoundedCornerShape(24.dp)),
                    contentScale = ContentScale.Crop,
                )
                Text("AniPlayer", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
                Text("连接你的服务器", style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
                Text(
                    "在网页端创建管理员后，输入手机能访问的 HTTPS 地址。你也可以向管理员索取地址。",
                    style = MaterialTheme.typography.bodyLarge, color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                OutlinedTextField(
                    value = address, onValueChange = { address = it; showError = false },
                    label = { Text("服务器地址") }, placeholder = { Text("https://media.example.com") },
                    singleLine = true, isError = showError, modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(16.dp),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
                    keyboardActions = KeyboardActions(onGo = { submit() }),
                    supportingText = {
                        Text(if (showError) "请输入有效的 HTTPS 地址，请勿包含账号、密码、参数或片段。" else "稍后可以在登录页更改。")
                    },
                )
                Button(onClick = { submit() }, enabled = address.isNotBlank(), modifier = Modifier.fillMaxWidth().height(52.dp)) {
                    Text("继续登录")
                }
            }
        }
    }
}
