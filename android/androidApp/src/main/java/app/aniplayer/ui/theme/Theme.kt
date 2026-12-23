package app.aniplayer.ui.theme

import android.content.Context
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONObject
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.toArgb

// 语义状态色与中性色: 与主题无关, 保持固定（状态色承载固定含义, 不随主题变）。
val ScoreOrange = Color(0xFFFF8F43)
val StatusLanded = Color(0xFF00AEEC)
val StatusDownloading = Color(0xFF2AC079)
val StatusMissing = Color(0xFFEE6595)
val StatusUpcoming = Color(0xFF9AA6B5)
val PageBackground = Color(0xFFF4F9FC)
val CardBorder = Color(0x1418191C)

/** 一套主题色的强调色组合; soft 底色由 primary 派生（10% 透明度）。 */
enum class ThemePalette(
    val label: String,
    val primary: Color,
    val primaryStrong: Color,
    val primaryText: Color,
    val primaryDeep: Color,
    val info: Color,
    /** 强调色之上的文字/图标色：亮色底（琥珀/橄榄/青柠等）配深色字保证对比度。 */
    val onPrimary: Color,
) {
    BLUE("淡蓝", Color(0xFF8ACDF3), Color(0xFF67B9E9), Color(0xFF087DAF), Color(0xFF194E70), Color(0xFF087DAF), Color(0xFF194E70)),
    PINK("樱粉", Color(0xFFF27BA4), Color(0xFFE0598A), Color(0xFFC13F6C), Color(0xFF9E2A52), Color(0xFFE85D8A), Color.White),
    MINT("薄荷", Color(0xFF4DBFA0), Color(0xFF33A787), Color(0xFF1F8A70), Color(0xFF14684F), Color(0xFF2AC079), Color.White),
    ORANGE("暖橙", Color(0xFFF79A4B), Color(0xFFE07E2B), Color(0xFFC06412), Color(0xFF964B08), Color(0xFFFF8F43), Color.White),
    VIOLET("紫罗兰", Color(0xFF9C82F2), Color(0xFF7F64E4), Color(0xFF6748C6), Color(0xFF4F359E), Color(0xFF8F7BEE), Color.White),
    ROSE("绯红", Color(0xFFE96A63), Color(0xFFD24A43), Color(0xFFB2322C), Color(0xFF8C211C), Color(0xFFEE7E78), Color.White),
    CYAN("青碧", Color(0xFF3FB8C4), Color(0xFF2A9DA9), Color(0xFF187F8B), Color(0xFF0E626C), Color(0xFF22B8C4), Color.White),
    AMBER("琥珀", Color(0xFFE5B13C), Color(0xFFCC971F), Color(0xFFA8790D), Color(0xFF835F06), Color(0xFFDCA81E), Color(0xFF3D2E00)),
    INDIGO("靛蓝", Color(0xFF6E7BE2), Color(0xFF5560CF), Color(0xFF4147B3), Color(0xFF31368F), Color(0xFF808AE8), Color.White),
    OLIVE("橄榄", Color(0xFF9CB257), Color(0xFF849C3C), Color(0xFF6A8029), Color(0xFF526418), Color(0xFFAEC468), Color(0xFF2C3305)),
    SLATE("石墨", Color(0xFF8C9AAB), Color(0xFF74879C), Color(0xFF5C708A), Color(0xFF475974), Color(0xFF9FAAB8), Color.White),
    LIME("青柠", Color(0xFFA4CE4E), Color(0xFF8DB738), Color(0xFF739827), Color(0xFF5A7A1A), Color(0xFFB4D65E), Color(0xFF27330A));

    val spec: ThemePaletteSpec
        get() = ThemePaletteSpec(label, primary, primaryStrong, primaryText, primaryDeep, info, onPrimary)
}

val ThemePalette.soft: Color get() = primary.copy(alpha = 0.1f)

/** 一套完整可应用的主题配色：预设来自 ThemePalette, 自定义来自小寻生成或用户调整（支持全端细粒度元素令牌）。 */
data class ThemePaletteSpec(
    val name: String,
    val primary: Color,
    val primaryStrong: Color,
    val primaryText: Color,
    val primaryDeep: Color,
    val info: Color,
    val onPrimary: Color,
    val bg: Color? = null,
    val surface: Color? = null,
    val ink: Color? = null,
    val muted: Color? = null,
    /** 可选：明暗模式（"light" / "dark" / "auto"）。 */
    val mode: String? = null,
    /** 可选：页面顶部/侧边氛围光晕色。 */
    val bgGradient: Color? = null,
    /** 可选：次级表面色（输入框、代码块、内嵌面板）。 */
    val surfaceAlt: Color? = null,
    /** 可选：卡片/控件边框与分割线色。 */
    val border: Color? = null,
    /** 可选：顶栏/底栏/侧栏导航底色。 */
    val navBg: Color? = null,
    /** 可选：导航选中态胶囊/指示条色。 */
    val navActive: Color? = null,
    /** 可选：主按钮背景色。 */
    val buttonBg: Color? = null,
    /** 可选：主按钮文字色。 */
    val buttonText: Color? = null,
    /** 可选：小寻对话页用户气泡背景色。 */
    val chatUserBg: Color? = null,
    /** 可选：小寻对话页助手气泡底色。 */
    val chatAssistantBg: Color? = null,
    /** 可选：卡片圆角（4-32dp）。 */
    val cardRadiusDp: Float? = null,
    /** 可选：按钮/胶囊圆角（4-48dp）。 */
    val buttonRadiusDp: Float? = null,
    /** 可选：卡片描边粗细（0-2.5dp）。 */
    val borderWidthDp: Float? = null,
    /** 可选：阴影强度（"none" / "soft" / "medium" / "strong"）。 */
    val shadowStrength: String? = null,
    /** 可选：氛围光晕强度（0-1）。 */
    val glowStrength: Float? = null,
    /** 可选：联动液态玻璃材质开关。 */
    val glass: Boolean? = null,
    /** 可选：Android TV 遥控器焦点框色。 */
    val tvFocusColor: Color? = null,
    /** 可选：Android TV 焦点外发光色。 */
    val tvFocusGlow: Color? = null,
    /** 可选：Android TV 焦点框宽度（2-5dp）。 */
    val tvFocusWidthDp: Float? = null,
    /** 可选：Android TV 焦点放大倍率（1.01-1.08）。 */
    val tvFocusScale: Float? = null,
    /** 可选：Android TV 首屏横幅渐变遮罩色。 */
    val tvHeroScrim: Color? = null,
    /** 可选：Android TV 展开侧栏专属底色。 */
    val tvSidebarBg: Color? = null,
)

/** 由主色派生其余层级（AI 只需给出主色, 其余自动生成协调的深浅）。 */
fun derivePaletteSpec(name: String, primary: Color): ThemePaletteSpec = ThemePaletteSpec(
    name = name,
    primary = primary,
    primaryStrong = lerp(primary, Color.Black, 0.12f),
    primaryText = lerp(primary, Color.Black, 0.32f),
    primaryDeep = lerp(primary, Color.Black, 0.5f),
    info = primary,
    onPrimary = if (primary.luminance() > 0.45f) Color(0xFF14181C) else Color.White,
)

/** 当前主题色的可观察状态: 全局唯一, 所有令牌经 getter 动态解析, 切换即全应用生效。 */
object ThemeState {
    var palette by mutableStateOf(ThemePalette.BLUE.spec)
        private set

    /** 界面字体（自定义字体功能）：当前生效 id 与字体族, 切换即全应用生效。 */
    val uiFontId: String get() = UiFontState.id
    val uiFontFamily: FontFamily get() = UiFontState.family

    /** 界面字号缩放（web ui_font_scale 同键, 0.85-1.3）。 */
    var uiFontScale by mutableStateOf(1f)
        private set

    private const val KEY_UI_FONT = "ui_font"
    private const val KEY_UI_FONT_SCALE = "ui_font_scale"

    /** 液态玻璃材质开关: API 31+ 默认开启 Apple 风格光学液态玻璃，与任意调色板叠加, 重启保持。 */
    var liquidGlass by mutableStateOf(android.os.Build.VERSION.SDK_INT >= 31)
        private set

    /** 自定义主题关联的官方启动图 key（如小寻指定的「启动图：amber」）。 */
    var customSplashKey by mutableStateOf("")
        private set

    /** 当前调色板的启动图 key（小写枚举名, 对应服务器 static/splash/splash_<key>.png）;
     * 预设返回自身 key；自定义主题优先返回配套启动图 key。 */
    val paletteKey: String
        get() = ThemePalette.entries.firstOrNull { it.spec.name == palette.name }?.name?.lowercase()
            ?: customSplashKey

    /** 细粒度几何/材质令牌解析器：自定义主题指定时按边界钳制生效，未指定时保持各组件原生默认值。 */
    fun cardRadius(defaultDp: Float = 22f): Dp =
        (palette.cardRadiusDp ?: defaultDp).coerceIn(4f, 32f).dp

    fun buttonRadius(defaultDp: Float = 14f): Dp =
        (palette.buttonRadiusDp ?: defaultDp).coerceIn(4f, 48f).dp

    fun borderWidth(defaultDp: Float = 0.75f): Dp =
        (palette.borderWidthDp ?: defaultDp).coerceIn(0f, 2.5f).dp

    fun shadowScale(): Float = when (palette.shadowStrength?.lowercase()) {
        "none" -> 0f
        "soft" -> 0.55f
        "strong" -> 1.6f
        else -> 1f
    }

    /** 在 setContent 之前同步加载一次, 首帧即为用户所选主题。 */
    fun init(context: Context) {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        liquidGlass = prefs.getBoolean(KEY_GLASS, android.os.Build.VERSION.SDK_INT >= 31)
        // Font preferences belong to every palette, including the early custom branch.
        UiFontState.restore(prefs.getString(KEY_UI_FONT, "").orEmpty())
        uiFontScale = prefs.getFloat(KEY_UI_FONT_SCALE, 1f).coerceIn(0.85f, 1.3f)
        val custom = prefs.getString(KEY_CUSTOM, null)
        if (custom != null) {
            customSplashKey = prefs.getString(KEY_CUSTOM_SPLASH, "").orEmpty()
            val surfaceParts = prefs.getString(KEY_CUSTOM_SURFACES, null)
                ?.split(":")
                ?.map { it.toIntOrNull() }
            val extra = prefs.getString(KEY_CUSTOM_TOKENS, null)
            runCatching {
                val raw = custom.split(":").map { it.toInt() }
                val base = ThemePaletteSpec(
                    name = prefs.getString(KEY_CUSTOM_NAME, "小寻定制") ?: "小寻定制",
                    primary = Color(raw[0]), primaryStrong = Color(raw[1]),
                    primaryText = Color(raw[2]), primaryDeep = Color(raw[3]),
                    info = Color(raw[4]), onPrimary = Color(raw[5]),
                    bg = surfaceParts?.getOrNull(0)?.let(::Color),
                    surface = surfaceParts?.getOrNull(1)?.let(::Color),
                    ink = surfaceParts?.getOrNull(2)?.let(::Color),
                    muted = surfaceParts?.getOrNull(3)?.let(::Color),
                )
                palette = mergeCustomTokens(base, extra)
            }
            // 启动图标：优先使用配套启动图 key，否则按主色色相挑最近的内置图标变体。
            app.aniplayer.platform.AppIconSwitcher.request(
                context,
                customSplashKey.ifBlank { app.aniplayer.platform.AppIconSwitcher.nearestKeyFor(palette.primary) },
            )
            return
        }
        customSplashKey = ""
        val name = prefs.getString(KEY_PALETTE, null)
        palette = ThemePalette.entries.firstOrNull { it.name == name }?.spec ?: ThemePalette.BLUE.spec
        app.aniplayer.platform.AppIconSwitcher.request(context, palette.name.lowercase())
    }

    /** 设置界面字号缩放（本地即时生效; 调用方负责持久到用户偏好）。 */
    fun applyUiFontScale(context: Context, scale: Float) {
        uiFontScale = scale.coerceIn(0.85f, 1.3f)
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putFloat(KEY_UI_FONT_SCALE, uiFontScale).apply()
    }

    fun applyUiFont(
        context: Context, fontId: String?, serverBase: String?,
        catalog: List<app.aniplayer.shared.model.UiFontEntry>? = null,
    ) {
        UiFontState.select(context, fontId, serverBase, catalog)
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putString(KEY_UI_FONT, uiFontId).apply()
    }

    /** 选择预设主题：清除自定义, 记住预设名。 */
    fun select(palette: ThemePalette, context: Context) {
        this.palette = palette.spec
        this.customSplashKey = ""
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString(KEY_PALETTE, palette.name)
            .remove(KEY_CUSTOM)
            .remove(KEY_CUSTOM_NAME)
            .remove(KEY_CUSTOM_SPLASH)
            .remove(KEY_CUSTOM_SURFACES)
            .remove(KEY_CUSTOM_TOKENS)
            .apply()
        // 桌面图标跟随主题色：只记录期望 key, 退后台时统一翻转（防 ROM 杀进程）。
        app.aniplayer.platform.AppIconSwitcher.request(context, palette.name.lowercase())
    }

    /** 应用自定义主题（如小寻生成的配色）：持久化, 重启后保持。 */
    fun applyCustom(spec: ThemePaletteSpec, context: Context, splashKey: String? = null) {
        palette = spec
        val normalizedSplash = splashKey?.trim()?.lowercase().orEmpty()
        customSplashKey = normalizedSplash
        val colors = listOf(spec.primary, spec.primaryStrong, spec.primaryText, spec.primaryDeep, spec.info, spec.onPrimary)
        val surfaces = listOf(spec.bg, spec.surface, spec.ink, spec.muted)
        val editor = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString(KEY_PALETTE, "CUSTOM")
            .putString(KEY_CUSTOM, colors.joinToString(":") { it.toArgb().toString() })
            .putString(KEY_CUSTOM_NAME, spec.name)
            .putString(KEY_CUSTOM_SPLASH, normalizedSplash)
        if (surfaces.any { it != null }) {
            editor.putString(KEY_CUSTOM_SURFACES, surfaces.joinToString(":") { it?.toArgb()?.toString().orEmpty() })
        } else {
            editor.remove(KEY_CUSTOM_SURFACES)
        }
        val encodedTokens = encodeCustomTokens(spec)
        if (encodedTokens != null) {
            editor.putString(KEY_CUSTOM_TOKENS, encodedTokens)
        } else {
            editor.remove(KEY_CUSTOM_TOKENS)
        }
        if (spec.glass != null) {
            liquidGlass = spec.glass
            editor.putBoolean(KEY_GLASS, spec.glass)
        }
        editor.apply()
        // 小寻定制主题优先沿用指定启动图色系，否则按主色色相挑最近的内置图标变体。
        app.aniplayer.platform.AppIconSwitcher.request(
            context,
            normalizedSplash.ifBlank { app.aniplayer.platform.AppIconSwitcher.nearestKeyFor(spec.primary) },
        )
    }

    fun loadCustom(context: Context): ThemePaletteSpec? {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val raw = prefs.getString(KEY_CUSTOM, null) ?: return null
        val surfaceParts = prefs.getString(KEY_CUSTOM_SURFACES, null)
            ?.split(":")
            ?.map { it.toIntOrNull() }
        val extra = prefs.getString(KEY_CUSTOM_TOKENS, null)
        return runCatching {
            val parts = raw.split(":").map { it.toInt() }
            val base = ThemePaletteSpec(
                name = prefs.getString(KEY_CUSTOM_NAME, "小寻定制") ?: "小寻定制",
                primary = Color(parts[0]), primaryStrong = Color(parts[1]),
                primaryText = Color(parts[2]), primaryDeep = Color(parts[3]),
                info = Color(parts[4]), onPrimary = Color(parts[5]),
                bg = surfaceParts?.getOrNull(0)?.let(::Color),
                surface = surfaceParts?.getOrNull(1)?.let(::Color),
                ink = surfaceParts?.getOrNull(2)?.let(::Color),
                muted = surfaceParts?.getOrNull(3)?.let(::Color),
            )
            mergeCustomTokens(base, extra)
        }.getOrNull()
    }

    private fun encodeCustomTokens(spec: ThemePaletteSpec): String? {
        val obj = JSONObject()
        spec.mode?.let { obj.put("mode", it) }
        spec.bgGradient?.let { obj.put("bgGradient", it.toArgb()) }
        spec.surfaceAlt?.let { obj.put("surfaceAlt", it.toArgb()) }
        spec.border?.let { obj.put("border", it.toArgb()) }
        spec.navBg?.let { obj.put("navBg", it.toArgb()) }
        spec.navActive?.let { obj.put("navActive", it.toArgb()) }
        spec.buttonBg?.let { obj.put("buttonBg", it.toArgb()) }
        spec.buttonText?.let { obj.put("buttonText", it.toArgb()) }
        spec.chatUserBg?.let { obj.put("chatUserBg", it.toArgb()) }
        spec.chatAssistantBg?.let { obj.put("chatAssistantBg", it.toArgb()) }
        spec.cardRadiusDp?.let { obj.put("cardRadiusDp", it.toDouble()) }
        spec.buttonRadiusDp?.let { obj.put("buttonRadiusDp", it.toDouble()) }
        spec.borderWidthDp?.let { obj.put("borderWidthDp", it.toDouble()) }
        spec.shadowStrength?.let { obj.put("shadowStrength", it) }
        spec.glowStrength?.let { obj.put("glowStrength", it.toDouble()) }
        spec.glass?.let { obj.put("glass", it) }
        spec.tvFocusColor?.let { obj.put("tvFocusColor", it.toArgb()) }
        spec.tvFocusGlow?.let { obj.put("tvFocusGlow", it.toArgb()) }
        spec.tvFocusWidthDp?.let { obj.put("tvFocusWidthDp", it.toDouble()) }
        spec.tvFocusScale?.let { obj.put("tvFocusScale", it.toDouble()) }
        spec.tvHeroScrim?.let { obj.put("tvHeroScrim", it.toArgb()) }
        spec.tvSidebarBg?.let { obj.put("tvSidebarBg", it.toArgb()) }
        return if (obj.length() > 0) obj.toString() else null
    }

    private fun mergeCustomTokens(base: ThemePaletteSpec, rawJson: String?): ThemePaletteSpec {
        if (rawJson.isNullOrBlank()) return base
        val obj = runCatching { JSONObject(rawJson) }.getOrNull() ?: return base
        fun optColor(key: String): Color? = if (obj.has(key) && !obj.isNull(key)) Color(obj.getInt(key)) else null
        fun optFloat(key: String): Float? = if (obj.has(key) && !obj.isNull(key)) obj.getDouble(key).toFloat() else null
        fun optStr(key: String): String? = obj.optString(key).takeIf { it.isNotBlank() }
        fun optBool(key: String): Boolean? = if (obj.has(key) && !obj.isNull(key)) obj.getBoolean(key) else null
        return base.copy(
            mode = optStr("mode"),
            bgGradient = optColor("bgGradient"),
            surfaceAlt = optColor("surfaceAlt"),
            border = optColor("border"),
            navBg = optColor("navBg"),
            navActive = optColor("navActive"),
            buttonBg = optColor("buttonBg"),
            buttonText = optColor("buttonText"),
            chatUserBg = optColor("chatUserBg"),
            chatAssistantBg = optColor("chatAssistantBg"),
            cardRadiusDp = optFloat("cardRadiusDp"),
            buttonRadiusDp = optFloat("buttonRadiusDp"),
            borderWidthDp = optFloat("borderWidthDp"),
            shadowStrength = optStr("shadowStrength"),
            glowStrength = optFloat("glowStrength"),
            glass = optBool("glass"),
            tvFocusColor = optColor("tvFocusColor"),
            tvFocusGlow = optColor("tvFocusGlow"),
            tvFocusWidthDp = optFloat("tvFocusWidthDp"),
            tvFocusScale = optFloat("tvFocusScale"),
            tvHeroScrim = optColor("tvHeroScrim"),
            tvSidebarBg = optColor("tvSidebarBg"),
        )
    }

    /** 切换液态玻璃材质：持久化, 与所选调色板无关（可叠加任意主题）。 */
    fun setLiquidGlass(enabled: Boolean, context: Context) {
        liquidGlass = enabled
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putBoolean(KEY_GLASS, enabled)
            .apply()
    }

    private const val PREFS = "theme_palette"
    private const val KEY_PALETTE = "palette"
    private const val KEY_CUSTOM = "custom_colors"
    private const val KEY_CUSTOM_NAME = "custom_name"
    private const val KEY_CUSTOM_SPLASH = "custom_splash_key"
    private const val KEY_CUSTOM_SURFACES = "custom_surfaces"
    private const val KEY_CUSTOM_TOKENS = "custom_tokens"
    private const val KEY_GLASS = "liquid_glass"
}

// 主题令牌: 曾是编译期常量, 主题系统改造后全部经 getter 动态解析
// （全应用既有代码继续 import 这些名字即可, 切换主题时自动重组跟随）。
val LightBlue: Color get() = ThemeState.palette.primary
val LightBlueStrong: Color get() = ThemeState.palette.primaryStrong
val LightBlueText: Color
    @Composable get() = MaterialTheme.colorScheme.secondary
val LightBlueDeep: Color get() = ThemeState.palette.primaryDeep
val LightBlueSoft: Color get() = ThemeState.palette.primary.copy(alpha = 0.1f)
val InfoBlue: Color get() = ThemeState.palette.info

// BLUE uses the approved neutral surfaces; other palettes retain a subtle tint.
private fun neutral(base: Color, p: ThemePaletteSpec, tint: Float): Color =
    if (p == ThemePalette.BLUE.spec) base else lerp(base, p.primary, tint)

/** Keep the chosen hue while giving content accents normal-text contrast on cards. */
private fun readableAccent(candidate: Color, background: Color): Color {
    fun contrast(color: Color): Float {
        val a = color.luminance()
        val b = background.luminance()
        return (maxOf(a, b) + .05f) / (minOf(a, b) + .05f)
    }
    if (contrast(candidate) >= 4.55f) return candidate
    val endpoint = if (background.luminance() > .179f) Color.Black else Color.White
    var low = 0f
    var high = 1f
    repeat(16) {
        val middle = (low + high) / 2f
        if (contrast(lerp(candidate, endpoint, middle)) >= 4.55f) high = middle else low = middle
    }
    return lerp(candidate, endpoint, high)
}

internal fun lightColors(p: ThemePaletteSpec): androidx.compose.material3.ColorScheme {
    val customLightBg = p.bg?.takeIf { it.luminance() > 0.45f }
    val bgColor = customLightBg ?: neutral(PageBackground, p, 0.035f)
    val surfaceColor = p.surface?.takeIf { it.luminance() > 0.45f }
        ?: if (customLightBg != null) lerp(customLightBg, Color.White, 0.45f) else neutral(Color.White, p, 0.025f)
    val surfaceContainerColor = p.surfaceAlt?.takeIf { it.luminance() > 0.45f }
        ?: if (customLightBg != null) lerp(customLightBg, p.primary, 0.06f) else neutral(Color(0xFFEAF3F8), p, 0.035f)
    val surfaceHighColor = if (customLightBg != null) lerp(customLightBg, p.primary, 0.09f) else neutral(Color(0xFFE4EFF6), p, 0.035f)
    val surfaceHighestColor = if (customLightBg != null) lerp(customLightBg, p.primary, 0.12f) else neutral(Color(0xFFDAE8F1), p, 0.035f)
    val onBg = p.ink?.let { readableAccent(it, bgColor) } ?: Color(0xFF203548)
    val onVariant = p.muted?.let { readableAccent(it, surfaceColor) } ?: Color(0xFF607689)
    val outlineColor = p.border ?: if (customLightBg != null) lerp(customLightBg, onBg, 0.28f) else neutral(Color(0xFFB3C9D8), p, 0.05f)
    val outlineVariantColor = p.border?.copy(alpha = 0.65f) ?: if (customLightBg != null) lerp(customLightBg, onBg, 0.14f) else neutral(Color(0xFFDCEAF3), p, 0.035f)
    return lightColorScheme(
        primary = p.primary,
        onPrimary = p.onPrimary,
        primaryContainer = lerp(surfaceColor, p.primary, 0.20f),
        onPrimaryContainer = p.primaryDeep,
        secondary = readableAccent(p.info, surfaceHighestColor),
        onSecondary = Color.White,
        secondaryContainer = lerp(surfaceColor, p.info, 0.10f),
        onSecondaryContainer = p.primaryDeep,
        tertiary = StatusDownloading,
        background = bgColor,
        onBackground = onBg,
        surface = surfaceColor,
        onSurface = onBg,
        surfaceVariant = surfaceContainerColor,
        onSurfaceVariant = onVariant,
        surfaceDim = if (customLightBg != null) lerp(customLightBg, Color.Black, 0.05f) else neutral(Color(0xFFE2EDF4), p, 0.035f),
        surfaceBright = Color.White,
        surfaceContainerLowest = Color.White,
        surfaceContainerLow = if (customLightBg != null) lerp(customLightBg, Color.White, 0.25f) else neutral(Color(0xFFF4F9FC), p, 0.025f),
        surfaceContainer = surfaceContainerColor,
        surfaceContainerHigh = surfaceHighColor,
        surfaceContainerHighest = surfaceHighestColor,
        outline = outlineColor,
        outlineVariant = outlineVariantColor,
        error = Color(0xFFAE4262),
        onError = Color.White,
        errorContainer = Color(0xFFFFE9EF),
        onErrorContainer = Color(0xFF7D2843),
    )
}

internal fun darkColors(p: ThemePaletteSpec): androidx.compose.material3.ColorScheme {
    val customDarkBg = p.bg?.takeIf { it.luminance() < 0.35f }
    val bgColor = customDarkBg ?: neutral(Color(0xFF14212D), p, 0.045f)
    val surfaceColor = p.surface?.takeIf { it.luminance() < 0.42f }
        ?: if (customDarkBg != null) lerp(customDarkBg, Color.White, 0.06f) else neutral(Color(0xFF1B2D3C), p, 0.045f)
    val surfaceContainerColor = p.surfaceAlt?.takeIf { it.luminance() < 0.48f }
        ?: if (customDarkBg != null) lerp(surfaceColor, Color.White, 0.06f) else neutral(Color(0xFF203546), p, 0.045f)
    val surfaceHighColor = if (customDarkBg != null) lerp(surfaceContainerColor, Color.White, 0.05f) else neutral(Color(0xFF243C4E), p, 0.045f)
    val surfaceHighestColor = if (customDarkBg != null) lerp(surfaceHighColor, Color.White, 0.06f) else neutral(Color(0xFF2D485C), p, 0.045f)
    val onBg = p.ink?.let { readableAccent(it, bgColor) } ?: Color(0xFFEDF6FC)
    val onVariant = p.muted?.let { readableAccent(it, surfaceColor) } ?: Color(0xFFADBFCE)
    val outlineColor = p.border ?: Color(0xFF638196)
    val outlineVariantColor = p.border?.copy(alpha = 0.55f) ?: Color(0xFF345266)
    return darkColorScheme(
        primary = p.primary,
        onPrimary = p.onPrimary,
        primaryContainer = lerp(surfaceHighColor, p.primary, 0.18f),
        onPrimaryContainer = lerp(Color(0xFFEDF6FC), p.primary, 0.15f),
        secondary = readableAccent(if (p == ThemePalette.BLUE.spec) p.primary else p.info, surfaceHighestColor),
        onSecondary = Color(0xFF14212D),
        secondaryContainer = lerp(surfaceHighColor, p.info, 0.16f),
        onSecondaryContainer = lerp(Color(0xFFEDF6FC), p.info, 0.15f),
        tertiary = Color(0xFF8BDFB7),
        background = bgColor,
        onBackground = onBg,
        surface = surfaceColor,
        onSurface = onBg,
        surfaceVariant = surfaceHighColor,
        onSurfaceVariant = onVariant,
        surfaceDim = bgColor,
        surfaceBright = if (customDarkBg != null) lerp(surfaceHighestColor, Color.White, 0.06f) else neutral(Color(0xFF304B5F), p, 0.045f),
        surfaceContainerLowest = if (customDarkBg != null) lerp(bgColor, Color.Black, 0.25f) else neutral(Color(0xFF10202B), p, 0.035f),
        surfaceContainerLow = surfaceColor,
        surfaceContainer = surfaceContainerColor,
        surfaceContainerHigh = surfaceHighColor,
        surfaceContainerHighest = surfaceHighestColor,
        outline = outlineColor,
        outlineVariant = outlineVariantColor,
        error = Color(0xFFF2A5BB),
        onError = Color(0xFF5E1930),
        errorContainer = Color(0xFF582B3C),
        onErrorContainer = Color(0xFFFFDFE8),
    )
}

@Composable
fun AniPlayerTheme(content: @Composable () -> Unit) {
    // 播放器页强制深色遮罩由局部 Surface 处理；自定义主题声明 mode=dark/light 时优先遵循，否则跟随系统明暗。
    val palette = ThemeState.palette
    val dark = when (palette.mode?.lowercase()) {
        "dark" -> true
        "light" -> false
        else -> isSystemInDarkTheme()
    }
    val view = androidx.compose.ui.platform.LocalView.current
    androidx.compose.runtime.SideEffect {
        var context = view.context
        while (context is android.content.ContextWrapper && context !is android.app.Activity) context = context.baseContext
        (context as? android.app.Activity)?.window?.let { window ->
            app.aniplayer.platform.AppSystemBars.apply(window, view, dark)
            androidx.core.view.WindowCompat.getInsetsController(window, view).apply {
                // Before edge-to-edge enforcement the system can keep an opaque
                // black navigation bar; choose icons against its actual background.
                @Suppress("DEPRECATION")
                val lightNavigationBackground = android.os.Build.VERSION.SDK_INT >= 29 ||
                    androidx.compose.ui.graphics.Color(window.navigationBarColor).luminance() > 0.179f
                isAppearanceLightNavigationBars = !dark && lightNavigationBackground
            }
        }
    }
    // 界面字体（自定义字体功能）: 把用户所选字体族注入全部文字样式令牌。
    val fontFamily = ThemeState.uiFontFamily
    val fontScale = ThemeState.uiFontScale
    MaterialTheme(
        colorScheme = if (dark) darkColors(palette) else lightColors(palette),
        typography = androidx.compose.runtime.remember(fontFamily, fontScale) { typographyWith(fontFamily, fontScale) },
        content = content,
    )
}

/** 默认文字令牌整体替换字体族与全局缩放: 界面所有 MaterialTheme.typography 消费端统一生效。 */
private fun typographyWith(family: FontFamily, scale: Float): androidx.compose.material3.Typography {
    val base = androidx.compose.material3.Typography().let { defaults ->
        androidx.compose.material3.Typography(
            displayLarge = defaults.displayLarge.copy(fontSize = 40.sp, lineHeight = 48.sp),
            displayMedium = defaults.displayMedium.copy(fontSize = 34.sp, lineHeight = 42.sp),
            displaySmall = defaults.displaySmall.copy(fontSize = 28.sp, lineHeight = 36.sp, fontWeight = FontWeight.Bold),
            headlineLarge = defaults.headlineLarge.copy(fontSize = 28.sp, lineHeight = 36.sp, fontWeight = FontWeight.Bold),
            headlineMedium = defaults.headlineMedium.copy(fontSize = 24.sp, lineHeight = 32.sp, fontWeight = FontWeight.Bold),
            headlineSmall = defaults.headlineSmall.copy(fontSize = 22.sp, lineHeight = 30.sp, fontWeight = FontWeight.SemiBold),
            titleLarge = defaults.titleLarge.copy(fontSize = 18.sp, lineHeight = 26.sp, fontWeight = FontWeight.SemiBold),
            titleMedium = defaults.titleMedium.copy(fontSize = 16.sp, lineHeight = 24.sp, fontWeight = FontWeight.SemiBold),
            titleSmall = defaults.titleSmall.copy(fontSize = 14.sp, lineHeight = 22.sp, fontWeight = FontWeight.SemiBold),
            bodyLarge = defaults.bodyLarge.copy(fontSize = 16.sp, lineHeight = 26.sp),
            bodyMedium = defaults.bodyMedium.copy(fontSize = 14.sp, lineHeight = 22.4.sp),
            bodySmall = defaults.bodySmall.copy(fontSize = 12.sp, lineHeight = 18.sp),
            labelLarge = defaults.labelLarge.copy(fontSize = 14.sp, lineHeight = 20.sp),
            labelMedium = defaults.labelMedium.copy(fontSize = 12.sp, lineHeight = 18.sp),
            labelSmall = defaults.labelSmall.copy(fontSize = 11.sp, lineHeight = 16.sp),
        )
    }
    fun scaled(style: androidx.compose.ui.text.TextStyle) = style.copy(
        fontFamily = family,
        fontSize = style.fontSize * scale,
        lineHeight = style.lineHeight * scale,
    )
    return androidx.compose.material3.Typography(
        displayLarge = scaled(base.displayLarge),
        displayMedium = scaled(base.displayMedium),
        displaySmall = scaled(base.displaySmall),
        headlineLarge = scaled(base.headlineLarge),
        headlineMedium = scaled(base.headlineMedium),
        headlineSmall = scaled(base.headlineSmall),
        titleLarge = scaled(base.titleLarge),
        titleMedium = scaled(base.titleMedium),
        titleSmall = scaled(base.titleSmall),
        bodyLarge = scaled(base.bodyLarge),
        bodyMedium = scaled(base.bodyMedium),
        bodySmall = scaled(base.bodySmall),
        labelLarge = scaled(base.labelLarge),
        labelMedium = scaled(base.labelMedium),
        labelSmall = scaled(base.labelSmall),
    )
}

/** 对比度保护：确保前景色在指定底色上至少达到 minContrast，避免蓝底蓝字/深底深字。 */
fun readableOnColor(background: Color, preferred: Color, minContrast: Float = 4.2f): Color {
    fun ratio(a: Color, b: Color): Float {
        val l1 = maxOf(a.luminance(), b.luminance())
        val l2 = minOf(a.luminance(), b.luminance())
        return (l1 + 0.05f) / (l2 + 0.05f)
    }
    if (ratio(preferred, background) >= minContrast) return preferred
    val dark = Color(0xFF14181C)
    return if (ratio(Color.White, background) >= ratio(dark, background)) Color.White else dark
}
