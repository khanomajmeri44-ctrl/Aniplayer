package app.aniplayer.ui.playback

import android.content.Context
import android.graphics.Typeface
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.text.font.FontFamily
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.DanmakuFontEntry
import app.aniplayer.shared.model.DanmakuSettings
import app.aniplayer.shared.model.PreferencesPatch
import app.aniplayer.shared.model.PreferencesPayload
import app.aniplayer.shared.playback.PlaybackPreferencesLoader
import kotlinx.coroutines.*
import java.io.File
import java.security.MessageDigest

/** Preference hydration, manual updates and font resource ownership for one player page. */
class PlayerDanmakuPreferences internal constructor(
    private val scope: CoroutineScope,
    private val persistPatch: suspend (PreferencesPatch) -> Unit,
    private val enabledState: MutableState<Boolean>,
) {
    var enabled by enabledState; private set
    var settings by mutableStateOf(DanmakuSettings()); private set
    private var enabledEdited = false
    private var settingsEdited = false
    private var persistJob: Job? = null
    internal fun hydrate(payload: PreferencesPayload) {
        if (!enabledEdited) payload.preferences.danmakuEnabled?.let { enabled = it }
        if (!settingsEdited) payload.preferences.danmakuSettings?.let { settings = it }
    }
    fun toggle() { enabledEdited = true; enabled = !enabled; persist() }
    fun updateSettings(value: DanmakuSettings) { settingsEdited = true; settings = value; persist() }
    private fun persist() {
        val patch = PreferencesPatch(danmakuEnabled = enabled.takeIf { enabledEdited }, danmakuSettings = settings.takeIf { settingsEdited })
        persistJob?.cancel()
        persistJob = scope.launch {
            try { persistPatch(patch) }
            catch (cancelled: CancellationException) { throw cancelled } catch (_: Exception) { }
        }
    }
}

class PlayerDanmakuBootstrap internal constructor(
    val preferences: PlayerDanmakuPreferences,
    val fonts: List<DanmakuFontEntry>,
    val fontFamily: FontFamily?,
)

@Composable
fun rememberPlayerDanmakuPreferences(client: AniPlayerClient, context: Context): PlayerDanmakuBootstrap {
    val scope = rememberCoroutineScope()
    val enabledState = rememberSaveable(client.baseUrl) { mutableStateOf(true) }
    val preferences = remember(client) { PlayerDanmakuPreferences(scope, { client.services.patchPreferences(it) }, enabledState) }
    val loader = remember(client) {
        PlaybackPreferencesLoader(scope, client::preferencesHydrated, { client.services.danmakuFonts().fonts })
    }
    DisposableEffect(loader) { onDispose { loader.close() } }
    LaunchedEffect(loader) { loader.start() }
    val resources by loader.state.collectAsStateWithLifecycle()
    LaunchedEffect(preferences, resources.preferences) { resources.preferences?.let(preferences::hydrate) }
    var family by remember(client, preferences.settings.fontId) { mutableStateOf<FontFamily?>(null) }
    val entry = resources.fonts.firstOrNull { it.id == preferences.settings.fontId }
    LaunchedEffect(client, entry) {
        family = null
        entry ?: return@LaunchedEffect
        try { family = loadDanmakuFont(context, client, entry) }
        catch (cancelled: CancellationException) { throw cancelled } catch (_: Exception) { family = null }
    }
    return PlayerDanmakuBootstrap(preferences, resources.fonts, family)
}

/** Disk access and Typeface construction stay off the UI thread; cancelled loads never publish. */
private suspend fun loadDanmakuFont(context: Context, client: AniPlayerClient, entry: DanmakuFontEntry): FontFamily =
    withContext(Dispatchers.IO) {
        val cache = File(context.cacheDir, "danmaku-fonts").apply { mkdirs() }
        val key = MessageDigest.getInstance("SHA-256").digest("${client.baseUrl}|${entry.id}|${entry.url}".toByteArray())
            .joinToString("") { "%02x".format(it) }
        val target = File(cache, "$key.font")
        if (!target.exists() || target.length() == 0L) {
            val bytes = client.services.danmakuFontBytes(entry.url)
            ensureActive()
            val temporary = File.createTempFile(key, ".part", cache)
            try {
                temporary.writeBytes(bytes)
                ensureActive()
                check(temporary.renameTo(target)) { "Cannot cache font" }
            } finally { temporary.delete() }
        }
        val typeface = Typeface.createFromFile(target)
        ensureActive()
        FontFamily(typeface)
    }
