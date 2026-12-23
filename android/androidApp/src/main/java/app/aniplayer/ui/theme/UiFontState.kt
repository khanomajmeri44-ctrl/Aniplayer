package app.aniplayer.ui.theme

import android.content.Context
import android.graphics.Typeface
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.font.FontFamily
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.UiFontEntry
import app.aniplayer.shared.store.AuthViewState
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch

internal fun localFont(id: String): FontFamily = when (id) {
    "fangsong" -> Typeface.create("FangSong", Typeface.NORMAL)
        .takeUnless { it == Typeface.DEFAULT }?.let { FontFamily(it) } ?: FontFamily.Serif
    "rounded" -> FontFamily(Typeface.create("sans-serif-rounded", Typeface.NORMAL))
    else -> FontFamily.Default
}

internal fun AniPlayerClient.signedInFontOwner(): String? =
    (authStore.state.value as? AuthViewState.SignedIn)?.user?.id?.takeIf { it.isNotBlank() }

/** Selection and ownership transitions run on Main. Network and file decoding run off Main. */
internal object UiFontState {
    var id by mutableStateOf("")
        private set
    var family by mutableStateOf<FontFamily>(FontFamily.Default)
        private set
    var pending by mutableStateOf(false)
        private set
    var problem by mutableStateOf("")
        private set

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var job: Job? = null
    private var cache: UiFontCache? = null
    private var client: AniPlayerClient? = null
    private var owner: String? = null
    private var revision = 0L

    private fun reset(selected: String): Long {
        revision++
        job?.cancel()
        job = null
        id = selected
        pending = false
        problem = ""
        family = localFont(selected)
        return revision
    }

    fun restore(id: String) {
        reset(id.takeIf { UI_FONT_ID.matches(it) }.orEmpty())
    }

    /** A different connection or user must never render a previous account's download. */
    suspend fun sync(context: Context, api: AniPlayerClient, userId: String?) {
        val next = userId?.takeIf { it.isNotBlank() }
        if (client !== api || owner != next) reset("")
        client = api.takeIf { next != null }
        owner = next
        if (next == null) return
        val guard = revision
        val originalScale = ThemeState.uiFontScale
        val preferences = try {
            api.services.preferences().preferences
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            return
        }
        currentCoroutineContext().ensureActive()
        if (api !== client || owner != next || api.signedInFontOwner() != next) return
        if (guard == revision) ThemeState.applyUiFont(context, preferences.uiFont.orEmpty(), api.baseUrl)
        if (originalScale == ThemeState.uiFontScale) {
            ThemeState.applyUiFontScale(context, (preferences.uiFontScale ?: 1.0).toFloat())
        }
    }

    fun select(context: Context, value: String?, base: String?, catalog: List<UiFontEntry>? = null) {
        val selected = value?.trim()?.takeIf { UI_FONT_ID.matches(it) }.orEmpty()
        val api = client
        val account = owner
        if (api != null && base != null && api.baseUrl != base) return
        val guard = reset(selected)
        val builtIn = bundledUiFaces[selected]
        if (selected.isEmpty() || (builtIn != null && builtIn.path == null)) return
        if (base.isNullOrBlank() || api == null || account == null || api.signedInFontOwner() != account) return
        val app = context.applicationContext
        pending = true
        job = scope.launch {
            try {
                val face = builtIn ?: (catalog ?: api.services.uiFonts().fonts).mapNotNull(::uploadedFace)
                    .singleOrNull { it.id == selected } ?: error("未找到字体")
                ensureActive()
                val store = cache ?: UiFontCache(app).also { cache = it }
                val typeface = store.load(base, account, face)
                ensureActive()
                if (guard == revision && client === api && account == api.signedInFontOwner()) {
                    family = FontFamily(typeface)
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                if (guard == revision) problem = "字体加载失败，暂时使用系统默认字体。可重新选择以重试。"
            } finally {
                if (guard == revision) pending = false
            }
        }
    }
}
