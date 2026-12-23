package app.aniplayer.ui.theme

import android.content.Context
import android.content.pm.PackageManager
import android.content.res.Configuration
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalWindowInfo
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

/** 运行时形态分类：按屏幕分辨率（结合 TV 硬件特征与可选手动覆盖）自动切换。 */
enum class DeviceFormFactor(val label: String) {
    PHONE("手机"),
    PAD("平板 Pad"),
    TV("电视 TV"),
}

/** 用户可选的布局模式覆盖，默认 AUTO 按分辨率自动切换。 */
enum class LayoutModePreference(val key: String, val label: String) {
    AUTO("auto", "自动（按分辨率）"),
    PHONE("phone", "手机布局"),
    PAD("pad", "平板 Pad"),
    TV("tv", "电视 TV");

    companion object {
        fun fromKey(key: String?): LayoutModePreference =
            entries.firstOrNull { it.key == key } ?: AUTO
    }
}

/** 全局可观察的布局模式覆盖状态（供设置页即时切换并持久化）。 */
object AdaptiveLayoutPrefs {
    private const val PREFS = "aniplayer_adaptive_layout"
    private const val KEY_MODE = "layout_mode"

    var overrideMode by mutableStateOf(LayoutModePreference.AUTO)
        private set

    private var initialized = false

    fun init(context: Context) {
        if (initialized) return
        initialized = true
        val saved = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getString(KEY_MODE, LayoutModePreference.AUTO.key)
        overrideMode = LayoutModePreference.fromKey(saved)
    }

    fun setMode(context: Context, mode: LayoutModePreference) {
        overrideMode = mode
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_MODE, mode.key)
            .apply()
    }
}

/** 面向各页面的完整响应式规格，全部由纯函数派生，便于单测锁定各分辨率断点。 */
@Immutable
data class AdaptiveLayoutSpec(
    val formFactor: DeviceFormFactor,
    val widthDp: Int,
    val heightDp: Int,
    val isLandscape: Boolean,
    val useNavigationRail: Boolean,
    val expandedSidebar: Boolean,
    val navigationRailWidth: Dp,
    val pageMaxWidth: Dp,
    val pageHorizontalPadding: Dp,
    val posterGridColumns: Int,
    val episodeGridMinCellWidth: Dp,
    val twoPaneDetail: Boolean,
    val twoPaneTasks: Boolean,
    val twoPaneAccount: Boolean,
    val twoPaneLogin: Boolean,
    val allowPortraitLock: Boolean,
    val playerDefaultFullscreen: Boolean,
    val focusFirst: Boolean,
    val cardSpacing: Dp,
) {
    val isPhone: Boolean get() = formFactor == DeviceFormFactor.PHONE
    val isPad: Boolean get() = formFactor == DeviceFormFactor.PAD
    val isTv: Boolean get() = formFactor == DeviceFormFactor.TV
}

/**
 * 纯函数分辨率分类器：
 * - 窄屏或手机横屏（短边 < 480dp 且非 TV 硬件）→ [DeviceFormFactor.PHONE]
 * - 电视硬件（Leanback / UI_MODE_TYPE_TELEVISION / 无触控）且宽度 >= 600dp → [DeviceFormFactor.TV]
 * - 16:9 大屏横屏分辨率（widthDp >= 960 且宽高比 >= 1.70，覆盖 720p/1080p/4K 电视盒）→ [DeviceFormFactor.TV]
 * - 其余宽屏（widthDp >= 600 且短边 >= 480，如 800×1280 竖屏平板、1280×800 横屏 16:10 平板）→ [DeviceFormFactor.PAD]
 */
fun resolveAdaptiveLayoutSpec(
    widthDp: Int,
    heightDp: Int,
    isTelevisionDevice: Boolean = false,
    overrideMode: LayoutModePreference = LayoutModePreference.AUTO,
): AdaptiveLayoutSpec {
    val safeWidth = widthDp.coerceAtLeast(320)
    val safeHeight = heightDp.coerceAtLeast(320)
    val minSide = minOf(safeWidth, safeHeight)
    val aspectRatio = safeWidth.toFloat() / safeHeight.toFloat()
    val isLandscape = safeWidth > safeHeight

    val resolvedFormFactor = when (overrideMode) {
        LayoutModePreference.PHONE -> DeviceFormFactor.PHONE
        LayoutModePreference.PAD -> DeviceFormFactor.PAD
        LayoutModePreference.TV -> DeviceFormFactor.TV
        LayoutModePreference.AUTO -> when {
            isTelevisionDevice && safeWidth >= 600 -> DeviceFormFactor.TV
            safeWidth < 600 || minSide < 480 -> DeviceFormFactor.PHONE
            safeWidth >= 960 && aspectRatio >= 1.70f -> DeviceFormFactor.TV
            else -> DeviceFormFactor.PAD
        }
    }

    val useRail = resolvedFormFactor != DeviceFormFactor.PHONE
    val expandedSidebar = resolvedFormFactor == DeviceFormFactor.TV ||
        (resolvedFormFactor == DeviceFormFactor.PAD && safeWidth >= 1180)
    val railWidth = when {
        !useRail -> 0.dp
        resolvedFormFactor == DeviceFormFactor.TV -> 212.dp
        expandedSidebar -> 196.dp
        else -> 84.dp
    }
    val contentWidth = (safeWidth - railWidth.value.toInt()).coerceAtLeast(320)

    val posterCols = when (resolvedFormFactor) {
        DeviceFormFactor.PHONE -> if (safeWidth >= 600) 3 else 2
        DeviceFormFactor.PAD -> when {
            contentWidth >= 1040 -> 5
            contentWidth >= 760 -> 4
            else -> 3
        }
        DeviceFormFactor.TV -> when {
            contentWidth >= 1120 -> 6
            contentWidth >= 820 -> 5
            else -> 4
        }
    }

    return AdaptiveLayoutSpec(
        formFactor = resolvedFormFactor,
        widthDp = safeWidth,
        heightDp = safeHeight,
        isLandscape = isLandscape,
        useNavigationRail = useRail,
        expandedSidebar = expandedSidebar,
        navigationRailWidth = railWidth,
        pageMaxWidth = when (resolvedFormFactor) {
            DeviceFormFactor.PHONE -> 720.dp
            DeviceFormFactor.PAD -> 1440.dp
            DeviceFormFactor.TV -> Dp.Unspecified
        },
        pageHorizontalPadding = when (resolvedFormFactor) {
            DeviceFormFactor.PHONE -> if (safeWidth < 360) 16.dp else 20.dp
            DeviceFormFactor.PAD -> 24.dp
            DeviceFormFactor.TV -> 32.dp
        },
        posterGridColumns = posterCols,
        episodeGridMinCellWidth = when (resolvedFormFactor) {
            DeviceFormFactor.PHONE -> 108.dp
            DeviceFormFactor.PAD -> 136.dp
            DeviceFormFactor.TV -> 164.dp
        },
        twoPaneDetail = resolvedFormFactor != DeviceFormFactor.PHONE && safeWidth >= 780,
        twoPaneTasks = resolvedFormFactor != DeviceFormFactor.PHONE && contentWidth >= 720,
        twoPaneAccount = resolvedFormFactor != DeviceFormFactor.PHONE && contentWidth >= 720,
        twoPaneLogin = resolvedFormFactor != DeviceFormFactor.PHONE && safeWidth >= 800 && safeHeight >= 460,
        allowPortraitLock = resolvedFormFactor == DeviceFormFactor.PHONE,
        playerDefaultFullscreen = resolvedFormFactor == DeviceFormFactor.TV,
        focusFirst = resolvedFormFactor == DeviceFormFactor.TV,
        cardSpacing = when (resolvedFormFactor) {
            DeviceFormFactor.PHONE -> 12.dp
            DeviceFormFactor.PAD -> 16.dp
            DeviceFormFactor.TV -> 18.dp
        },
    )
}

/** 硬件层 TV 探测：Leanback 特性、TELEVISION uiMode 或无触控屏。 */
fun detectTelevisionDevice(context: Context, configuration: Configuration): Boolean {
    val uiModeTv = (configuration.uiMode and Configuration.UI_MODE_TYPE_MASK) == Configuration.UI_MODE_TYPE_TELEVISION
    if (uiModeTv) return true
    val pm = context.packageManager
    val hasLeanback = runCatching { pm.hasSystemFeature(PackageManager.FEATURE_LEANBACK) }.getOrDefault(false)
    if (hasLeanback) return true
    val hasTouch = runCatching { pm.hasSystemFeature(PackageManager.FEATURE_TOUCHSCREEN) }.getOrDefault(true)
    return !hasTouch
}

val LocalAdaptiveLayout = compositionLocalOf {
    resolveAdaptiveLayoutSpec(widthDp = 412, heightDp = 915)
}

@Composable
fun rememberAdaptiveLayoutSpec(): AdaptiveLayoutSpec {
    val context = LocalContext.current
    val config = LocalConfiguration.current
    val overrideMode = AdaptiveLayoutPrefs.overrideMode
    val isTvHardware = remember(context, config.uiMode) {
        detectTelevisionDevice(context, config)
    }
    val window = LocalWindowInfo.current.containerDpSize
    return remember(window, isTvHardware, overrideMode) {
        resolveAdaptiveLayoutSpec(
            widthDp = window.width.value.toInt(),
            heightDp = window.height.value.toInt(),
            isTelevisionDevice = isTvHardware,
            overrideMode = overrideMode,
        )
    }
}
