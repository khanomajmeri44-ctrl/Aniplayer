package app.aniplayer.ui.theme

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.graphics.luminance
import app.aniplayer.shared.AniPlayerClient
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import java.util.UUID
import org.json.JSONObject

sealed interface ThemeGenResult {
    /** 小寻返回了可用配色并已解析为完整主题。 */
    data class Ready(val spec: ThemePaletteSpec) : ThemeGenResult

    data class Failed(val message: String) : ThemeGenResult
}

private val RUNNING_THEME_STATES = setOf("queued", "planning", "researching", "composing")
private val HEX_COLOR = Regex("#[0-9A-Fa-f]{6}\\b")

private fun buildThemePrompt(description: String): String =
    "你是应用主题与 UI 元素设计师。用户想要的主题感觉：「$description」。" +
        "请为动画播放器（支持 WebUI、Android 手机与 Android TV）设计一套完整主题，只返回一行 JSON，不要任何解释或代码块标记，格式：" +
        "{\"name\":\"不超过6个字的主题名\",\"mode\":\"light或dark\",\"primary\":\"#RRGGBB\",\"strong\":\"#RRGGBB\"," +
        "\"text\":\"#RRGGBB\",\"deep\":\"#RRGGBB\",\"info\":\"#RRGGBB\",\"bg\":\"#RRGGBB\",\"surface\":\"#RRGGBB\"," +
        "\"ink\":\"#RRGGBB\",\"muted\":\"#RRGGBB\",\"border\":\"#RRGGBB\",\"navBg\":\"#RRGGBB\",\"navActive\":\"#RRGGBB\"," +
        "\"cardRadius\":18,\"buttonRadius\":12,\"borderWidth\":1,\"shadowStrength\":\"soft\",\"glowStrength\":0.2," +
        "\"tvFocusColor\":\"#RRGGBB\",\"tvFocusGlow\":\"#RRGGBB\"}。" +
        "所有颜色必须保证清晰可读对比度，可选字段按风格自由取舍。"

/**
 * 让小寻（AI agent）按用户描述生成一套主题配色。
 * 复用 agent 会话管线：发起运行 → 轮询到终态 → 取助手回复 → 解析配色。
 */
suspend fun generateThemeWithAgent(client: AniPlayerClient, description: String): ThemeGenResult {
    val search = try {
        client.services.agentSearch(
            app.aniplayer.shared.model.AgentSearchRequest(
                content = buildThemePrompt(description),
                threadId = "",
                clientActionKey = UUID.randomUUID().toString(),
                localSearch = false,
            ),
        )
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (error: Throwable) {
        return ThemeGenResult.Failed(error.message ?: "小寻暂时无法响应，请稍后重试")
    }
    var threadId = search.threadId
    var reply: String? = null
    // 终态（拿到非 running 的 run）必须 break 退出：repeat 里的 return@repeat
    // 是 continue，旧写法拿到回复后仍把已结束的 run 轮询满 45 轮（恒 ~67.5s）。
    var pollBudget = 45
    while (pollBudget > 0) {
        pollBudget -= 1
        delay(1_500)
        val payload = try {
            client.services.agentRun(search.run.id)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Throwable) {
            null
        } ?: continue
        threadId = payload.run.threadId.ifEmpty { threadId }
        if (payload.run.status in RUNNING_THEME_STATES) continue
        val thread = try {
            client.services.agentThread(threadId)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Throwable) {
            null
        }
        reply = thread?.messages?.lastOrNull { it.role != "user" }?.content
        break
    }
    val text = reply
        ?: return ThemeGenResult.Failed("小寻没有返回结果，请稍后重试")
    return parseThemeReply(text)
}

/** 聊天识别结果：配色 + 可选的配套启动图 key + 字体/字号缩放。 */
data class ChatThemeResult(
    val spec: ThemePaletteSpec,
    val splashKey: String?,
    /** 搭配的界面字体 id（与 web 契约一致：default/childfun/xiaolai/yozai 或上传字体 id）；null=不改字体。 */
    val font: String? = null,
    /** 可选：界面字号缩放（0.85-1.3）。 */
    val fontScale: Float? = null,
)

/** 官方启动图 key（与 static/splash/splash_<key>.png 一一对应）。 */
val CHAT_SPLASH_KEYS = listOf(
    "blue", "pink", "mint", "orange", "violet", "rose",
    "cyan", "amber", "indigo", "olive", "slate", "lime",
)

private val BUILTIN_FONTS = bundledUiFaces.keys

private data class SurfaceHints(
    val bg: Color? = null,
    val surface: Color? = null,
    val ink: Color? = null,
    val muted: Color? = null,
)

private fun extractProseSurfaceHints(reply: String): SurfaceHints {
    var bg: Color? = null
    var surface: Color? = null
    var ink: Color? = null
    var muted: Color? = null
    for (line in reply.lines()) {
        if (line.trimStart().startsWith("{")) continue
        val hex = HEX_COLOR.find(line)?.value?.let(::parseHex) ?: continue
        if (bg == null && Regex("(?:页面底|主背景|背景色|底色|背景为|背景是|背景[:：])").containsMatchIn(line)) bg = hex
        if (surface == null && Regex("(?:卡片底|卡片色|侧栏|表面色|容器底)").containsMatchIn(line)) surface = hex
        if (ink == null && Regex("(?:正文文字|正文墨色|主文字|标题正文)").containsMatchIn(line)) ink = hex
        if (muted == null && Regex("(?:次要文字|次要灰|辅助文字|说明文字)").containsMatchIn(line)) muted = hex
    }
    return SurfaceHints(bg, surface, ink, muted)
}

private data class JsonSpan(val start: Int, val end: Int, val json: JSONObject)

private fun extractJsonCandidateSpans(reply: String): List<JsonSpan> {
    val results = mutableListOf<JsonSpan>()
    var depth = 0
    var start = -1
    var inString = false
    var escaped = false
    for (i in reply.indices) {
        val ch = reply[i]
        if (inString) {
            if (escaped) escaped = false
            else if (ch == '\\') escaped = true
            else if (ch == '"') inString = false
            continue
        }
        if (ch == '"') {
            inString = true
            continue
        }
        if (ch == '{') {
            if (depth == 0) start = i
            depth += 1
        } else if (ch == '}') {
            if (depth > 0) {
                depth -= 1
                if (depth == 0 && start >= 0) {
                    runCatching { JSONObject(reply.substring(start, i + 1)) }.getOrNull()
                        ?.let { results.add(JsonSpan(start, i + 1, it)) }
                    start = -1
                }
            }
        }
    }
    return results
}

private fun extractJsonCandidates(reply: String): List<JSONObject> =
    extractJsonCandidateSpans(reply).map { it.json }

private val THEME_CONTRACT_LINE_RE = Regex("^\\s*[-*•]?\\s*[*`]*(?:启动图|字体)[*`]*\\s*[:：]\\s*[*`]*[A-Za-z0-9_-]{1,48}[*`]*\\s*$")
private val FENCE_OPEN_RE = Regex("```[A-Za-z0-9_-]*\\s*$")
private val FENCE_CLOSE_RE = Regex("^\\s*```")

/**
 * 隐藏主题设计回复中的机器协议载荷（主题 JSON 块、`启动图：<key>`、`字体：<id>`），
 * 仅保留面向用户的自然语言说明；若剥离后正文为空，则给出简洁引导语。
 */
fun stripThemeContractForDisplay(reply: String, parsed: ChatThemeResult? = parseThemeFromChat(reply)): String {
    if (parsed == null) return reply
    var text = reply
    val spans = extractJsonCandidateSpans(text).filter { parseHex(it.json.optString("primary")) != null }
    for (span in spans.asReversed()) {
        var start = span.start
        var end = span.end
        val openMatch = FENCE_OPEN_RE.find(text.substring(0, start))
        val closeMatch = FENCE_CLOSE_RE.find(text.substring(end))
        if (openMatch != null && closeMatch != null) {
            start -= openMatch.value.length
            end += closeMatch.value.length
        }
        text = text.substring(0, start) + text.substring(end)
    }
    val cleaned = text.lines()
        .filterNot { THEME_CONTRACT_LINE_RE.matches(it) }
        .joinToString("\n")
        .replace(Regex("\n{3,}"), "\n\n")
        .trim()
    return cleaned.ifEmpty { "已为你设计「${parsed.spec.name}」主题，点击下方按钮即可一键应用。" }
}

private fun parseJsonTheme(reply: String): ChatThemeResult? {
    val proseHints = extractProseSurfaceHints(reply)
    for (json in extractJsonCandidates(reply)) {
        val color = parseHex(json.optString("primary")) ?: continue
        val rawFont = json.optString("font").trim()
        val font = if (UI_FONT_ID.matches(rawFont)) rawFont else chatFontContract(reply)
        val fontScale = optClampedFloat(json, 0.85f, 1.3f, "fontScale", "font_scale")
        val rawSplash = json.optString("splash").ifBlank { json.optString("splashKey") }.trim().lowercase()
        val splash = rawSplash.takeIf { it in CHAT_SPLASH_KEYS } ?: splashKey(reply, color)
        val spec = buildSpec(json.optString("name").take(8).ifBlank { "小寻定制" }, color, json, proseHints)
        return ChatThemeResult(spec, splash, font, fontScale)
    }
    return null
}

private fun parseBulletListTheme(reply: String): ChatThemeResult? {
    val lines = reply.lines().filter { Regex("^\\s*[-*•]\\s+").containsMatchIn(it) }
    if (lines.size < 2) return null
    fun pick(patterns: List<Regex>): Color? {
        for (line in lines) {
            if (patterns.none { it.containsMatchIn(line) }) continue
            val hex = HEX_COLOR.find(line)?.value ?: continue
            return parseHex(hex)
        }
        return null
    }
    val primary = pick(listOf(Regex("主强调"), Regex("主色"), Regex("主题色"), Regex("强调色"))) ?: return null
    val strong = pick(listOf(Regex("深阶"), Regex("按压")))
    val text = pick(listOf(Regex("正文"), Regex("文字"), Regex("文本")))
    val info = pick(listOf(Regex("辅助"), Regex("信息"), Regex("链接"), Regex("副强调"), Regex("次强调")))
    val hints = extractProseSurfaceHints(reply)
    fun shade(fraction: Float): Color = lerp(primary, Color.Black, fraction)
    val spec = ThemePaletteSpec(
        name = "小寻定制",
        primary = primary,
        primaryStrong = strong ?: shade(0.12f),
        primaryText = text ?: shade(0.32f),
        primaryDeep = shade(0.5f),
        info = info ?: primary,
        onPrimary = if (primary.luminance() > 0.45f) Color(0xFF14181C) else Color.White,
        bg = hints.bg,
        surface = hints.surface,
        ink = hints.ink ?: text,
        muted = hints.muted,
    )
    return ChatThemeResult(spec, splashKey(reply, primary), chatFontContract(reply))
}

/**
 * 聊天回复 → 主题（用于对话内「一键应用」）：优先 JSON（支持多花括号扫描 + 字体/启动图契约），
 * 其次 markdown 配色表、CSS 变量配色、角色标签列表；都不像则返回 null（普通回复不出按钮）。
 */
fun parseThemeFromChat(reply: String): ChatThemeResult? {
    parseJsonTheme(reply)?.let { return it }
    parseTableTheme(reply)?.let { return it }
    val css = parseCssThemeColors(reply)
    if (css != null) {
        return ChatThemeResult(specFromCss(css), splashKey(reply, css.primary), chatFontContract(reply))
    }
    return parseBulletListTheme(reply)
}

/** markdown 配色表分支（与 web theme.ts 同源）：关键词只看「用途」列(首格)，色值只取
 * 其后的单元格。早期按整行子串匹配会被说明列文字带偏——「主强调色」不含「主色」子串、
 * 「背景主色」的说明含「深」字被 exclude 误杀，概率性解析失败导致应用按钮不出现。 */
private fun parseTableTheme(reply: String): ChatThemeResult? {
    val tableRows = reply.lines().filter { it.trimStart().startsWith("|") }
    if (tableRows.size < 2) return null
    val parsedRows = tableRows.map { line -> line.split("|").map { it.trim().replace("`", "") } }
    fun hexOfRow(cells: List<String>): String? {
        for (cell in cells.drop(1)) {
            val match = HEX_COLOR.find(cell)
            if (match != null) return match.value
        }
        return null
    }
    fun labelHex(preferred: List<Regex>, fallback: List<Regex> = emptyList()): Color? {
        var fallbackHex: Color? = null
        for (cells in parsedRows) {
            val hex = hexOfRow(cells) ?: continue
            val label = cells.getOrNull(1) ?: ""
            if (preferred.any { it.containsMatchIn(label) }) return parseHex(hex)
            if (fallbackHex == null && fallback.any { it.containsMatchIn(label) }) fallbackHex = parseHex(hex)
        }
        return fallbackHex
    }
    val primary = labelHex(
        listOf(Regex("主强调"), Regex("^主色"), Regex("强调色")),
        listOf(Regex("主色"), Regex("主题色"), Regex("强调")),
    ) ?: return null
    val strong = labelHex(listOf(Regex("深阶"), Regex("按压")))
    val text = labelHex(listOf(Regex("正文"), Regex("文字"), Regex("文本")))
    val info = labelHex(listOf(Regex("辅助"), Regex("信息"), Regex("链接"), Regex("副强调"), Regex("次强调")))
    val bg = labelHex(listOf(Regex("背景"), Regex("底色")))
    val surface = labelHex(listOf(Regex("卡片"), Regex("侧栏"), Regex("表面"), Regex("浅灰底")))
    val muted = labelHex(listOf(Regex("次要"), Regex("辅助文字"), Regex("说明")))
    fun shade(fraction: Float): Color = lerp(primary, Color.Black, fraction)
    val spec = ThemePaletteSpec(
        name = "小寻定制",
        primary = primary,
        primaryStrong = strong ?: shade(0.12f),
        primaryText = text ?: shade(0.32f),
        primaryDeep = shade(0.5f),
        info = info ?: primary,
        onPrimary = if (primary.luminance() > 0.45f) Color(0xFF14181C) else Color.White,
        bg = bg,
        surface = surface,
        ink = text,
        muted = muted,
    )
    return ChatThemeResult(spec, splashKey(reply, primary), chatFontContract(reply))
}

private fun chatFontContract(reply: String): String? {
    var font: String? = null
    Regex("字体[:：]\\s*[*`]*([A-Za-z0-9_-]{1,48})[*`]*").findAll(reply).forEach { match ->
        val candidate = match.groupValues[1]
        if (UI_FONT_ID.matches(candidate)) font = candidate
    }
    if (font != null) return font
    for (line in reply.lines()) {
        if (!line.contains("字体")) continue
        val m = Regex("(?<![A-Za-z0-9_-])(dengxian|rounded|yahei|fangsong|childfun|xiaolai|yozai)(?![A-Za-z0-9_-])", RegexOption.IGNORE_CASE).find(line)
        if (m != null) {
            val candidate = m.groupValues[1].lowercase()
            if (candidate in BUILTIN_FONTS) return candidate
        }
    }
    return null
}

/** CSS 变量配色兜底（与 web theme.ts 同源）：模型有时不按契约给 JSON/配色表，而是输出
 * ```css 的 --变量 清单。按变量名映射角色；主强调色必须能识别才认——否则盲抓首色会把
 * 背景色当主题色应用。 */
private val CSS_VAR_COLOR = Regex("--([A-Za-z0-9_-]+)\\s*:\\s*(#[0-9A-Fa-f]{6}\\b|#[0-9A-Fa-f]{3}\\b)")
private val CSS_STRONG = Regex("(accent|primary)[-_]?(strong|dark|hover|pressed|active)")
private val CSS_TEXT = Regex("(accent|primary)[-_]?text|text[-_]?accent")
private val CSS_DEEP = Regex("(accent|primary)[-_]?deep")
private val CSS_INFO = Regex("(^|[-_])(info|link)([-_]|$)|(accent|primary)[-_]?info")
private val CSS_PRIMARY = Regex("(^|[-_])(accent|primary|brand|main)([-_]|$)")
private val CSS_SURFACE = Regex("bg|background|surface|card|panel|border|outline")

private data class CssThemeColors(
    val primary: Color,
    val strong: Color? = null,
    val text: Color? = null,
    val deep: Color? = null,
    val info: Color? = null,
    val bg: Color? = null,
    val surface: Color? = null,
    val ink: Color? = null,
    val muted: Color? = null,
)

private fun expandHexShort(value: String): String {
    val text = value.removePrefix("#").lowercase()
    return if (text.length == 3) "#" + text.map { "$it$it" }.joinToString("") else "#$text"
}

private fun parseCssThemeColors(reply: String): CssThemeColors? {
    val vars = LinkedHashMap<String, Color>()
    for (match in CSS_VAR_COLOR.findAll(reply)) {
        val name = match.groupValues[1].lowercase()
        if (name !in vars) parseHex(expandHexShort(match.groupValues[2]))?.let { vars[name] = it }
    }
    if (vars.isEmpty()) return null
    fun pick(pattern: Regex): Color? = vars.entries.firstOrNull { pattern.containsMatchIn(it.key) }?.value
    val primary = vars.entries.firstOrNull { (name, _) ->
        CSS_PRIMARY.containsMatchIn(name) && !CSS_SURFACE.containsMatchIn(name) &&
            !CSS_STRONG.containsMatchIn(name) && !CSS_TEXT.containsMatchIn(name) &&
            !CSS_DEEP.containsMatchIn(name) && !CSS_INFO.containsMatchIn(name)
    }?.value ?: return null
    val bg = vars["bg"] ?: vars["background"] ?: vars["page-bg"]
    val surface = vars["surface"] ?: vars["card"] ?: vars["panel"]
    val ink = vars["ink"] ?: vars["text"] ?: vars["foreground"]
    val muted = vars["text-muted"] ?: vars["muted"]
    return CssThemeColors(primary, pick(CSS_STRONG), pick(CSS_TEXT), pick(CSS_DEEP), pick(CSS_INFO), bg, surface, ink, muted)
}

private fun specFromCss(css: CssThemeColors): ThemePaletteSpec {
    fun shade(fraction: Float): Color = lerp(css.primary, Color.Black, fraction)
    return ThemePaletteSpec(
        name = "小寻定制",
        primary = css.primary,
        primaryStrong = css.strong ?: shade(0.12f),
        primaryText = css.text ?: shade(0.32f),
        primaryDeep = css.deep ?: shade(0.5f),
        info = css.info ?: css.primary,
        onPrimary = if (css.primary.luminance() > 0.45f) Color(0xFF14181C) else Color.White,
        bg = css.bg,
        surface = css.surface,
        ink = css.ink,
        muted = css.muted,
    )
}

/** 从回复中识别官方启动图 key：「启动图：<key>」行。 */
private fun splashKey(reply: String, primary: Color): String? {
    Regex("启动图[:：\\s]*[*`]*([a-z]+)[*`]*", RegexOption.IGNORE_CASE).findAll(reply).forEach { match ->
        val key = match.groupValues[1].lowercase()
        if (key in CHAT_SPLASH_KEYS) return key
    }
    return null
}

/** 从回复解析配色 JSON; 解析失败时兜底抓取 CSS 变量/表格/列表/十六进制色。 */
fun parseThemeReply(reply: String): ThemeGenResult {
    parseJsonTheme(reply)?.let { return ThemeGenResult.Ready(it.spec) }
    val css = parseCssThemeColors(reply)
    if (css != null) return ThemeGenResult.Ready(specFromCss(css))
    parseTableTheme(reply)?.let { return ThemeGenResult.Ready(it.spec) }
    parseBulletListTheme(reply)?.let { return ThemeGenResult.Ready(it.spec) }
    // 有 CSS 变量却识别不出主强调色时不盲抓首色——首色通常是背景色，应用后整站发白。
    if (CSS_VAR_COLOR.containsMatchIn(reply)) {
        return ThemeGenResult.Failed("小寻返回了 CSS 变量但没标出主强调色（--accent/--primary），请换个描述再试")
    }
    val hexes = HEX_COLOR.findAll(reply).map { it.value }.toList()
    return if (hexes.isNotEmpty()) {
        ThemeGenResult.Ready(deriveSpec("小寻定制", parseHex(hexes.first())!!))
    } else {
        ThemeGenResult.Failed("小寻返回的配色无法解析，请换个描述再试")
    }
}

private fun optClampedFloat(obj: JSONObject?, min: Float, max: Float, vararg keys: String): Float? {
    if (obj == null) return null
    for (key in keys) {
        if (!obj.has(key) || obj.isNull(key)) continue
        val value = obj.opt(key)
        val num = when (value) {
            is Number -> value.toDouble()
            is String -> value.trim().toDoubleOrNull()
            else -> null
        } ?: continue
        if (!num.isFinite()) continue
        return (Math.round(num.coerceIn(min.toDouble(), max.toDouble()) * 100.0) / 100.0).toFloat()
    }
    return null
}

private fun optBool(obj: JSONObject?, vararg keys: String): Boolean? {
    if (obj == null) return null
    for (key in keys) {
        if (!obj.has(key) || obj.isNull(key)) continue
        val value = obj.opt(key)
        when (value) {
            is Boolean -> return value
            is String -> when (value.trim().lowercase()) {
                "true", "on", "1" -> return true
                "false", "off", "0" -> return false
            }
            else -> Unit
        }
    }
    return null
}

private fun buildSpec(name: String, primary: Color, json: JSONObject, hints: SurfaceHints = SurfaceHints()): ThemePaletteSpec {
    val tv = json.optJSONObject("tv")
    val chrome = json.optJSONObject("chrome")
    val chat = json.optJSONObject("chat")
    fun color(key: String, fallback: Color): Color =
        parseHex(json.optString(key)) ?: fallback
    fun optColorFrom(obj: JSONObject?, vararg keys: String): Color? =
        if (obj == null) null else keys.firstNotNullOfOrNull { key -> parseHex(obj.optString(key)) }
    fun optColor(vararg keys: String): Color? = optColorFrom(json, *keys)
    fun shade(base: Color, fraction: Float): Color = lerp(base, Color.Black, fraction)
    val mode = json.optString("mode").ifBlank { json.optString("colorScheme") }.trim().lowercase()
        .takeIf { it in setOf("light", "dark", "auto") }
    val shadowStrength = json.optString("shadowStrength").ifBlank { json.optString("shadow") }.trim().lowercase()
        .takeIf { it in setOf("none", "soft", "medium", "strong") }
    return ThemePaletteSpec(
        name = name,
        primary = primary,
        primaryStrong = color("strong", shade(primary, 0.12f)),
        primaryText = color("text", shade(primary, 0.32f)),
        primaryDeep = color("deep", shade(primary, 0.5f)),
        info = color("info", primary),
        onPrimary = if (primary.luminance() > 0.45f) Color(0xFF14181C) else Color.White,
        bg = optColor("bg", "background") ?: hints.bg,
        bgGradient = optColor("bgGradient", "bg_gradient", "glowColor"),
        surface = optColor("surface", "card") ?: hints.surface,
        surfaceAlt = optColor("surfaceAlt", "surface_alt", "surfaceSoft"),
        ink = optColor("ink", "bodyText") ?: hints.ink,
        muted = optColor("muted", "textMuted") ?: hints.muted,
        mode = mode,
        border = optColor("border", "borderColor", "line"),
        navBg = optColor("navBg", "nav_bg", "headerBg") ?: optColorFrom(chrome, "navBg", "headerBg"),
        navActive = optColor("navActive", "nav_active") ?: optColorFrom(chrome, "navActive"),
        buttonBg = optColor("buttonBg", "button_bg") ?: optColorFrom(chrome, "buttonBg"),
        buttonText = optColor("buttonText", "button_text") ?: optColorFrom(chrome, "buttonText"),
        chatUserBg = optColor("chatUserBg", "chat_user_bg") ?: optColorFrom(chat, "userBg"),
        chatAssistantBg = optColor("chatAssistantBg", "chat_assistant_bg") ?: optColorFrom(chat, "assistantBg"),
        cardRadiusDp = optClampedFloat(json, 4f, 32f, "cardRadius", "card_radius"),
        buttonRadiusDp = optClampedFloat(json, 4f, 999f, "buttonRadius", "button_radius"),
        borderWidthDp = optClampedFloat(json, 0f, 2.5f, "borderWidth", "border_width"),
        shadowStrength = shadowStrength,
        glowStrength = optClampedFloat(json, 0f, 1f, "glowStrength", "glow_strength"),
        glass = optBool(json, "glass", "liquidGlass"),
        tvFocusColor = optColor("tvFocusColor", "tv_focus_color") ?: optColorFrom(tv, "focusColor", "focus_color"),
        tvFocusGlow = optColor("tvFocusGlow", "tv_focus_glow") ?: optColorFrom(tv, "focusGlow", "focus_glow"),
        tvFocusWidthDp = optClampedFloat(json, 2f, 5f, "tvFocusWidth", "tv_focus_width")
            ?: optClampedFloat(tv, 2f, 5f, "focusWidth", "focus_width"),
        tvFocusScale = optClampedFloat(json, 1.01f, 1.08f, "tvFocusScale", "tv_focus_scale")
            ?: optClampedFloat(tv, 1.01f, 1.08f, "focusScale", "focus_scale"),
        tvHeroScrim = optColor("tvHeroScrim", "tv_hero_scrim") ?: optColorFrom(tv, "heroScrim", "hero_scrim"),
        tvSidebarBg = optColor("tvSidebarBg", "tv_sidebar_bg") ?: optColorFrom(tv, "sidebarBg", "sidebar_bg"),
    )
}

private fun deriveSpec(name: String, primary: Color): ThemePaletteSpec {
    fun shade(fraction: Float): Color = lerp(primary, Color.Black, fraction)
    return ThemePaletteSpec(
        name = name,
        primary = primary,
        primaryStrong = shade(0.12f),
        primaryText = shade(0.32f),
        primaryDeep = shade(0.5f),
        info = primary,
        onPrimary = if (primary.luminance() > 0.45f) Color(0xFF14181C) else Color.White,
    )
}

private fun parseHex(value: String): Color? {
    val text = value.trim().removePrefix("#")
    // 纯 Kotlin 解析 #RRGGBB / #AARRGGBB：不依赖 android.graphics, 本地单测可直接覆盖。
    val argb = when (text.length) {
        6 -> text.toLongOrNull(16)?.let { 0xFF000000L or it }
        8 -> text.toLongOrNull(16)
        else -> null
    } ?: return null
    return Color(argb)
}
