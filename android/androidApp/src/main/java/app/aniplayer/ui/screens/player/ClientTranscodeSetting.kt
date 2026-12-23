package app.aniplayer.ui.screens.player

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.PreferencesPatch
import app.aniplayer.shared.store.AuthViewState
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

@Composable
internal fun ClientTranscodeSetting(client: AniPlayerClient, onError: (String) -> Unit) {
    val auth by client.authStore.state.collectAsStateWithLifecycle()
    val user = (auth as? AuthViewState.SignedIn)?.user
    val canChange = user != null && user.role != "guest" &&
        (user.isAdmin || user.role == "admin" || "playback.client_transcode" in user.permissions)
    var configured by remember(user?.id) { mutableStateOf<Boolean?>(null) }
    var saving by remember(user?.id) { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(client, user?.id) {
        if (user == null || user.role == "guest") return@LaunchedEffect
        try {
            configured = client.services.preferences().preferences.playerClientTranscode != false
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // Leave the control read-only until its saved value is known.
        }
    }
    Row(
        Modifier.fillMaxWidth().padding(vertical = 12.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text("客户端转码", color = Color.White, style = MaterialTheme.typography.titleMedium)
            Text(
                if (canChange) "原画需要兼容转换时优先使用本机" else "修改需要「修改客户端转码」权限",
                color = Color.White.copy(alpha = 0.68f),
                style = MaterialTheme.typography.bodySmall,
            )
        }
        Switch(
            checked = configured != false,
            enabled = canChange && configured != null && !saving,
            modifier = Modifier.semantics { contentDescription = "客户端转码" },
            onCheckedChange = { enabled ->
                if (canChange && configured != null && !saving) {
                    saving = true
                    scope.launch {
                        try {
                            configured = client.services.patchPreferences(
                                PreferencesPatch(playerClientTranscode = enabled, expectedUserId = user?.id),
                            ).preferences.playerClientTranscode != false
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (_: Exception) {
                            onError("客户端转码设置保存失败")
                        } finally {
                            saving = false
                        }
                    }
                }
            },
        )
    }
}
