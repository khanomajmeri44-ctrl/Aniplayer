package app.aniplayer.ui.playback

import android.content.Context
import android.graphics.Typeface
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.DanmakuFontEntry
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import java.io.File
import java.security.MessageDigest

/**
 * 字幕可用字体条目（内置系统字体 + 服务端上传字体 + 服务端系统字体）。
 */
data class SubtitleFontOption(
    val id: String,
    val label: String,
    val url: String = "",
    val source: String = "builtin",
)

data class PlayerSubtitleFontState(
    val options: List<SubtitleFontOption>,
    val selectedId: String,
    val typeface: Typeface?,
    val loading: Boolean,
)

internal val BUILTIN_SUBTITLE_FONTS = listOf(
    SubtitleFontOption(id = "", label = "系统默认", source = "builtin"),
    SubtitleFontOption(id = "system:sans-serif", label = "黑体 (Sans)", source = "builtin"),
    SubtitleFontOption(id = "system:serif", label = "宋体 (Serif)", source = "builtin"),
    SubtitleFontOption(id = "system:monospace", label = "等宽体", source = "builtin"),
)

internal fun builtinTypefaceForId(fontId: String): Typeface? = when (fontId) {
    "" -> null
    "system:sans-serif" -> Typeface.SANS_SERIF
    "system:serif" -> Typeface.SERIF
    "system:monospace" -> Typeface.MONOSPACE
    else -> null
}

internal fun mergeSubtitleFontOptions(
    serverFonts: List<DanmakuFontEntry>,
    uiFonts: List<app.aniplayer.shared.model.UiFontEntry>,
): List<SubtitleFontOption> {
    val seenIds = HashSet<String>()
    val result = ArrayList<SubtitleFontOption>(BUILTIN_SUBTITLE_FONTS.size + serverFonts.size + uiFonts.size)
    BUILTIN_SUBTITLE_FONTS.forEach {
        seenIds.add(it.id)
        result.add(it)
    }
    serverFonts.forEach { entry ->
        if (entry.id.isNotBlank() && entry.url.isNotBlank() && seenIds.add(entry.id)) {
            result.add(
                SubtitleFontOption(
                    id = entry.id,
                    label = entry.family.ifBlank { entry.name },
                    url = entry.url,
                    source = entry.source.ifBlank { "server" },
                ),
            )
        }
    }
    uiFonts.forEach { entry ->
        if (entry.id.isNotBlank() && entry.url.isNotBlank() && seenIds.add("ui:${entry.id}")) {
            result.add(
                SubtitleFontOption(
                    id = "ui:${entry.id}",
                    label = entry.name.ifBlank { entry.id },
                    url = entry.url,
                    source = "ui",
                ),
            )
        }
    }
    return result
}

@Composable
fun rememberPlayerSubtitleFontState(
    client: AniPlayerClient,
    context: Context,
    selectedFontId: String,
    serverFonts: List<DanmakuFontEntry>,
): PlayerSubtitleFontState {
    var uiFonts by remember(client) { mutableStateOf<List<app.aniplayer.shared.model.UiFontEntry>>(emptyList()) }
    LaunchedEffect(client) {
        uiFonts = runCatching { client.services.uiFonts().fonts }.getOrDefault(emptyList())
    }

    val options = remember(serverFonts, uiFonts) {
        mergeSubtitleFontOptions(serverFonts, uiFonts)
    }

    var typeface by remember(selectedFontId) { mutableStateOf(builtinTypefaceForId(selectedFontId)) }
    var loading by remember(selectedFontId) { mutableStateOf(false) }

    val selectedOption = options.firstOrNull { it.id == selectedFontId }
    LaunchedEffect(client, selectedFontId, selectedOption?.url) {
        if (selectedFontId.isBlank() || selectedFontId.startsWith("system:")) {
            typeface = builtinTypefaceForId(selectedFontId)
            loading = false
            return@LaunchedEffect
        }
        val option = selectedOption
        if (option == null || option.url.isBlank()) {
            typeface = null
            loading = false
            return@LaunchedEffect
        }
        loading = true
        try {
            typeface = loadSubtitleTypeface(context, client, option)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            typeface = null
        } finally {
            loading = false
        }
    }

    return PlayerSubtitleFontState(
        options = options,
        selectedId = selectedFontId,
        typeface = typeface,
        loading = loading,
    )
}

private suspend fun loadSubtitleTypeface(
    context: Context,
    client: AniPlayerClient,
    option: SubtitleFontOption,
): Typeface = withContext(Dispatchers.IO) {
    val cache = File(context.cacheDir, "subtitle-fonts").apply { mkdirs() }
    val key = MessageDigest.getInstance("SHA-256")
        .digest("${client.baseUrl}|${option.id}|${option.url}".toByteArray())
        .joinToString("") { "%02x".format(it) }
    val target = File(cache, "$key.font")
    // 缓存键摘的是 URL 而非内容: 401 HTML/截断响应曾被永久缓存, 解析失败
    // 仅静默回退后坏文件永不自愈。解析失败即删缓存重拉一次(仅一次防循环)。
    var cached = target.exists() && target.length() > 0L
    var loaded: Typeface? = if (cached) runCatching { Typeface.createFromFile(target) }.getOrNull() else null
    if (loaded == null) {
        if (cached) {
            target.delete()
            cached = false
        }
        val bytes = client.services.danmakuFontBytes(option.url)
        ensureActive()
        val temporary = File.createTempFile(key, ".part", cache)
        try {
            temporary.writeBytes(bytes)
            ensureActive()
            check(temporary.renameTo(target)) { "Cannot cache subtitle font" }
        } finally {
            temporary.delete()
        }
        loaded = runCatching { Typeface.createFromFile(target) }.getOrNull()
        if (loaded == null) {
            // 服务器内容本身不可解析: 不留坏缓存, 抛给调用方回退系统字体。
            target.delete()
            ensureActive()
            throw IllegalStateException("subtitle font content unparseable")
        }
    }
    ensureActive()
    checkNotNull(loaded)
}
