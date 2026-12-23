package app.aniplayer.ui.components.agentui

import app.aniplayer.shared.model.AgentUiStream
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.longOrNull
import java.net.URI

const val AGENT_UI_PROTOCOL_VERSION = 1
const val MAX_AGENT_UI_STREAM_CHARS = 130_000
const val MAX_AGENT_UI_NODES = 320
const val MAX_AGENT_UI_DEPTH = 18
const val MAX_AGENT_UI_ITEMS = 240

private val NODE_TYPES = setOf(
    "stack", "row", "grid", "card", "text", "image", "carousel", "chart",
    "svg", "svgG", "svgPath", "svgCircle", "svgEllipse", "svgRect", "svgLine", "svgPolyline", "svgPolygon", "svgText",
    "map", "button", "input", "slider", "select", "checkbox", "tabs", "progress", "badge", "divider", "html",
)

private val ACTION_TYPES = setOf("navigate", "external", "send", "copy", "set")
private val STATE_PATH_REGEX = Regex("^[A-Za-z_\$][A-Za-z0-9_\$-]*(?:\\.[A-Za-z_\$][A-Za-z0-9_\$-]*)*$")
private val LOCAL_IMAGE_REGEX = Regex("^/(?:static/|api/v1/media/image\\?|api/v1/agent/images/|api/v1/agent/ui/image\\?)")
private val EXPRESSION_FORBIDDEN = Regex("(?:__|constructor|prototype|\\beval\\b|\\bfunction\\b|=>|\\[[^\\]]*\\]\\s*=)", RegexOption.IGNORE_CASE)
private val FORBIDDEN_PROP_KEYS = setOf("html", "dangerouslySetInnerHTML", "onClick", "srcSet")
private val WHITESPACE_REGEX = Regex("\\s+")

private val lenientJson = Json {
    ignoreUnknownKeys = true
    isLenient = true
}

data class AgentUiAction(
    val type: String,
    val path: String? = null,
    val href: String? = null,
    val message: String? = null,
    val text: String? = null,
    val label: String? = null,
    val updates: Map<String, Any?>? = null,
)

data class AgentUiEach(
    val items: String,
    val alias: String,
)

data class AgentUiNode(
    val id: String,
    val type: String,
    val props: Map<String, Any?> = emptyMap(),
    val children: List<AgentUiNode> = emptyList(),
    val bind: String? = null,
    val action: AgentUiAction? = null,
    val each: AgentUiEach? = null,
)

data class AgentUiDocument(
    val version: Int = AGENT_UI_PROTOCOL_VERSION,
    val title: String? = null,
    val state: Map<String, Any?> = emptyMap(),
    val root: AgentUiNode,
)

data class AgentUiActionHandlers(
    val onNavigate: (String) -> Unit,
    val onExternalUrl: (String) -> Unit,
    val onSend: (String) -> Unit,
    val onCopy: (String) -> Unit,
    val onNotice: (String) -> Unit,
)

fun isSafeStatePath(value: String?): Boolean {
    if (value == null || value.length > 160 || !STATE_PATH_REGEX.matches(value)) return false
    return value.split('.').none { it.startsWith("_") }
}

fun isSafeExpressionString(value: String): Boolean {
    if (!value.contains("{{") && !value.contains("}}")) return true
    var cursor = 0
    var found = false
    while (cursor < value.length) {
        val open = value.indexOf("{{", cursor)
        val close = value.indexOf("}}", cursor)
        if (open == -1) return close == -1
        if (close != -1 && close < open) return false
        val end = value.indexOf("}}", open + 2)
        if (end == -1) return false
        val inner = value.substring(open + 2, end).trim()
        if (inner.isEmpty() || inner.contains("{{") || EXPRESSION_FORBIDDEN.containsMatchIn(inner)) return false
        found = true
        cursor = end + 2
    }
    return found
}

fun isPureExpression(value: String): Boolean {
    val trimmed = value.trim()
    if (!trimmed.startsWith("{{") || !trimmed.endsWith("}}")) return false
    val inner = trimmed.substring(2, trimmed.length - 2)
    return !inner.contains("{{") && !inner.contains("}}") && isSafeExpressionString(trimmed)
}

fun isSafeLocalImageUrl(value: Any?): String? {
    val url = (value as? String)?.take(2_000)?.trim() ?: return null
    return if (LOCAL_IMAGE_REGEX.containsMatchIn(url)) url else null
}

fun isSafeInternalPath(value: Any?): String? {
    val path = (value as? String)?.take(500)?.trim() ?: return null
    if (!path.startsWith("/") || path.startsWith("//") || path.contains("\\")) return null
    if (path.any { it.code < 32 }) return null
    return path
}

fun isSafeExternalUrl(value: Any?): String? {
    val href = (value as? String)?.take(2_000)?.trim() ?: return null
    if (!href.startsWith("http://", ignoreCase = true) && !href.startsWith("https://", ignoreCase = true)) return null
    return try {
        val uri = URI(href)
        val scheme = uri.scheme?.lowercase()
        val host = uri.host
        if ((scheme == "http" || scheme == "https") && !host.isNullOrBlank() && uri.userInfo.isNullOrEmpty()) {
            uri.toString()
        } else {
            null
        }
    } catch (_: Throwable) {
        null
    }
}

private fun localImageOrExpr(value: Any?): String? {
    val raw = (value as? String)?.take(2_000)?.trim() ?: return null
    if (raw.isEmpty()) return null
    if (raw.contains("{{") || raw.contains("}}")) return if (isPureExpression(raw)) raw else null
    return isSafeLocalImageUrl(raw)
}

private fun internalPathOrExpr(value: Any?): String? {
    val raw = (value as? String)?.take(500)?.trim() ?: return null
    if (raw.isEmpty()) return null
    if (raw.contains("{{") || raw.contains("}}")) {
        if (!isSafeExpressionString(raw)) return null
        if (isPureExpression(raw)) return raw
        return isSafeInternalPath(raw)
    }
    return isSafeInternalPath(raw)
}

private fun externalUrlOrExpr(value: Any?): String? {
    val raw = (value as? String)?.take(2_000)?.trim() ?: return null
    if (raw.isEmpty()) return null
    if (raw.contains("{{") || raw.contains("}}")) {
        if (!isSafeExpressionString(raw)) return null
        if (isPureExpression(raw)) return raw
        val prefix = raw.substring(0, raw.indexOf("{{"))
        if (!prefix.startsWith("http://", ignoreCase = true) && !prefix.startsWith("https://", ignoreCase = true)) {
            return null
        }
        return try {
            val uri = URI(prefix)
            val scheme = uri.scheme?.lowercase()
            if ((scheme == "http" || scheme == "https") && !uri.host.isNullOrBlank() && uri.userInfo.isNullOrEmpty()) {
                raw
            } else {
                null
            }
        } catch (_: Throwable) {
            null
        }
    }
    return isSafeExternalUrl(raw)
}

fun jsonElementToUiValue(element: JsonElement?, depth: Int = 0): Any? {
    if (element == null || depth > 8) return null
    return when (element) {
        is JsonNull -> null
        is JsonPrimitive -> {
            if (element.isString) {
                element.content.take(8_000)
            } else {
                element.booleanOrNull
                    ?: element.longOrNull?.let { if (it in Int.MIN_VALUE..Int.MAX_VALUE) it.toDouble() else it.toDouble() }
                    ?: element.doubleOrNull?.takeIf { it.isFinite() }
                    ?: element.content.take(8_000)
            }
        }
        is JsonArray -> element.take(MAX_AGENT_UI_ITEMS).map { jsonElementToUiValue(it, depth + 1) }
        is JsonObject -> buildMap {
            var count = 0
            for ((k, v) in element) {
                if (count >= 80) break
                if (k == "__proto__" || k == "prototype" || k == "constructor") continue
                put(k.take(80), jsonElementToUiValue(v, depth + 1))
                count += 1
            }
        }
    }
}

fun toSafeUiValue(value: Any?, depth: Int = 0): Any? {
    if (value == null || depth > 8) return null
    return when (value) {
        is JsonElement -> jsonElementToUiValue(value, depth)
        is Boolean -> value
        is Number -> value.toDouble().takeIf { it.isFinite() }
        is String -> value.take(8_000)
        is List<*> -> value.take(MAX_AGENT_UI_ITEMS).map { toSafeUiValue(it, depth + 1) }
        is Map<*, *> -> buildMap {
            var count = 0
            for ((rawK, v) in value) {
                if (count >= 80) break
                val k = rawK as? String ?: continue
                if (k == "__proto__" || k == "prototype" || k == "constructor") continue
                put(k.take(80), toSafeUiValue(v, depth + 1))
                count += 1
            }
        }
        else -> null
    }
}

private fun JsonObject.stringOrNull(key: String, limit: Int): String? {
    val prim = this[key] as? JsonPrimitive ?: return null
    if (!prim.isString && prim.content == "null") return null
    return prim.content.take(limit)
}

fun normalizeAgentUiAction(element: JsonElement?): AgentUiAction? {
    val obj = element as? JsonObject ?: return null
    val type = obj.stringOrNull("type", 24) ?: return null
    if (type !in ACTION_TYPES) return null
    val label = obj.stringOrNull("label", 80)?.trim()?.ifEmpty { null }
    return when (type) {
        "navigate" -> {
            val path = internalPathOrExpr(obj.stringOrNull("path", 500)) ?: return null
            AgentUiAction(type = type, path = path, label = label)
        }
        "external" -> {
            val href = externalUrlOrExpr(obj.stringOrNull("href", 2_000)) ?: return null
            AgentUiAction(type = type, href = href, label = label)
        }
        "send" -> {
            val msg = obj.stringOrNull("message", 1_000)?.trim() ?: return null
            if (msg.isEmpty() || !isSafeExpressionString(msg)) return null
            AgentUiAction(type = type, message = msg, label = label)
        }
        "copy" -> {
            val copyText = obj.stringOrNull("text", 2_000)?.trim() ?: return null
            if (copyText.isEmpty() || !isSafeExpressionString(copyText)) return null
            AgentUiAction(type = type, text = copyText, label = label)
        }
        "set" -> {
            val rawUpdates = obj["updates"] as? JsonObject ?: return null
            val safe = linkedMapOf<String, Any?>()
            var count = 0
            for ((key, item) in rawUpdates) {
                if (count >= 16) break
                count += 1
                if (!isSafeStatePath(key)) continue
                val cleaned = jsonElementToUiValue(item)
                if (cleaned is String && !isSafeExpressionString(cleaned)) continue
                safe[key] = cleaned
            }
            if (safe.isEmpty()) null else AgentUiAction(type = type, updates = safe, label = label)
        }
        else -> null
    }
}

private class NodeCounter(var value: Int = 0)

private fun normalizeNode(element: JsonElement?, depth: Int, counter: NodeCounter): AgentUiNode? {
    if (depth > MAX_AGENT_UI_DEPTH || counter.value >= MAX_AGENT_UI_NODES) return null
    val obj = element as? JsonObject ?: return null
    val type = obj.stringOrNull("type", 24) ?: return null
    if (type !in NODE_TYPES) return null
    counter.value += 1
    val props = linkedMapOf<String, Any?>()
    val rawProps = obj["props"] as? JsonObject
    if (rawProps != null) {
        var count = 0
        for ((rawKey, item) in rawProps) {
            if (count >= 100) break
            count += 1
            val key = rawKey.take(60)
            if (key in FORBIDDEN_PROP_KEYS) continue
            if (key == "src" || key == "poster") {
                val url = localImageOrExpr((item as? JsonPrimitive)?.content)
                if (url != null) props[key] = url
            } else {
                val cleaned = jsonElementToUiValue(item)
                if (cleaned is String && !isSafeExpressionString(cleaned)) {
                    props[key] = ""
                } else {
                    props[key] = cleaned
                }
            }
        }
    }
    if (type == "html") {
        props["html"] = ""
        val h = (props["height"] as? Number)?.toDouble() ?: 360.0
        props["height"] = h.coerceIn(160.0, 900.0)
    }
    val id = obj.stringOrNull("id", 80)?.ifBlank { null } ?: "n${counter.value}"
    val bind = obj.stringOrNull("bind", 160)?.takeIf { isSafeStatePath(it) }
    val action = normalizeAgentUiAction(obj["action"])
    val eachObj = obj["each"] as? JsonObject
    val each = if (eachObj != null) {
        val itemsExpr = eachObj.stringOrNull("items", 1_200)
        val alias = eachObj.stringOrNull("as", 80)
        if (itemsExpr != null && isSafeExpressionString(itemsExpr) && alias != null && isSafeStatePath(alias) && !alias.contains('.')) {
            AgentUiEach(items = itemsExpr, alias = alias)
        } else {
            null
        }
    } else {
        null
    }
    val rawChildren = obj["children"] as? JsonArray
    val children = if (rawChildren != null) {
        rawChildren.take(MAX_AGENT_UI_NODES).mapNotNull { normalizeNode(it, depth + 1, counter) }
    } else {
        emptyList()
    }
    return AgentUiNode(
        id = id,
        type = type,
        props = props,
        children = children,
        bind = bind,
        action = action,
        each = each,
    )
}

fun normalizeAgentUiDocument(element: JsonElement?): AgentUiDocument? {
    val obj = element as? JsonObject ?: return null
    val version = (obj["version"] as? JsonPrimitive)?.doubleOrNull?.toInt() ?: AGENT_UI_PROTOCOL_VERSION
    if (version != AGENT_UI_PROTOCOL_VERSION) return null
    val root = normalizeNode(obj["root"], 0, NodeCounter()) ?: return null
    val title = obj.stringOrNull("title", 160)?.ifBlank { null }
    val rawState = obj["state"] as? JsonObject
    val state = if (rawState != null) {
        @Suppress("UNCHECKED_CAST")
        (jsonElementToUiValue(rawState) as? Map<String, Any?>).orEmpty()
    } else {
        emptyMap()
    }
    return AgentUiDocument(
        version = AGENT_UI_PROTOCOL_VERSION,
        title = title,
        state = state,
        root = root,
    )
}

fun normalizeAgentUiTitle(doc: AgentUiDocument): String =
    (doc.title ?: "").replace(WHITESPACE_REGEX, " ").trim().lowercase()

/**
 * 合并同一回合里标题重复的可视化卡片（保留最后一份，与 Web 端 dedupeUiDocuments 对齐）。
 */
fun dedupeAgentUiDocuments(docs: List<AgentUiDocument>): List<AgentUiDocument> {
    val result = mutableListOf<AgentUiDocument>()
    val seenKeys = mutableListOf<String>()
    for (doc in docs) {
        val titleKey = normalizeAgentUiTitle(doc)
        val dedupeKey = if (titleKey.isNotEmpty()) "title:$titleKey" else "doc:${doc.hashCode()}"
        val idx = seenKeys.indexOf(dedupeKey)
        if (idx >= 0) {
            result[idx] = doc
        } else {
            seenKeys.add(dedupeKey)
            result.add(doc)
        }
    }
    return result
}

private val TRAILING_COMMA_REGEX = Regex(",\\s*$")
private val TRAILING_COLON_REGEX = Regex(":\\s*$")
private val TRAILING_KEY_REGEX = Regex("\"([^\"]+)\"\\s*$")
private val TRAILING_LITERAL_REGEX = Regex("(?:true|false|null|-?\\d+(?:\\.\\d*)?(?:[eE][+-]?\\d*)?)\\s*$")

/**
 * 尽力修补流式不完整 JSON 前缀（与前端 agentUiStream.ts 语义一致），
 * 让模型边流式输出 render_ui 参数，手机端边实时渲染预览卡片。
 */
fun repairIncompleteJson(raw: String): JsonElement? {
    val source = raw.trim().take(MAX_AGENT_UI_STREAM_CHARS)
    if (!source.startsWith("{")) return null
    runCatching { lenientJson.parseToJsonElement(source) }.getOrNull()?.let { return it }

    val stack = mutableListOf<Char>()
    var inString = false
    var escaped = false
    for (ch in source) {
        if (inString) {
            if (escaped) {
                escaped = false
            } else if (ch == '\\') {
                escaped = true
            } else if (ch == '"') {
                inString = false
            }
            continue
        }
        when (ch) {
            '"' -> inString = true
            '{', '[' -> stack.add(ch)
            '}' -> if (stack.lastOrNull() == '{') stack.removeAt(stack.lastIndex)
            ']' -> if (stack.lastOrNull() == '[') stack.removeAt(stack.lastIndex)
        }
    }

    var candidate = source
    if (inString) {
        if (escaped) candidate = candidate.dropLast(1)
        candidate += "\""
    }

    val closing = buildString {
        for (i in stack.lastIndex downTo 0) {
            append(if (stack[i] == '{') '}' else ']')
        }
    }

    val attempts = mutableListOf(candidate + closing)
    val strippedComma = candidate.replace(TRAILING_COMMA_REGEX, "")
    if (strippedComma != candidate) attempts.add(strippedComma + closing)
    if (TRAILING_COLON_REGEX.containsMatchIn(strippedComma)) {
        attempts.add(strippedComma + "null" + closing)
    }
    if (stack.lastOrNull() == '{' && TRAILING_KEY_REGEX.containsMatchIn(strippedComma)) {
        attempts.add(strippedComma + ":null" + closing)
    }
    // 尝试截掉未收尾的末尾 token（例如半个关键字/半个键名）
    val lastDelim = maxOf(strippedComma.lastIndexOf(','), strippedComma.lastIndexOf('{'), strippedComma.lastIndexOf('['))
    if (lastDelim > 0) {
        val cut = strippedComma.substring(0, lastDelim).replace(TRAILING_COMMA_REGEX, "")
        // 重新计算截断后的括号栈
        val cutStack = mutableListOf<Char>()
        var sIn = false
        var sEsc = false
        for (ch in cut) {
            if (sIn) {
                if (sEsc) sEsc = false else if (ch == '\\') sEsc = true else if (ch == '"') sIn = false
            } else {
                when (ch) {
                    '"' -> sIn = true
                    '{', '[' -> cutStack.add(ch)
                    '}' -> if (cutStack.lastOrNull() == '{') cutStack.removeAt(cutStack.lastIndex)
                    ']' -> if (cutStack.lastOrNull() == '[') cutStack.removeAt(cutStack.lastIndex)
                }
            }
        }
        val cutClosing = buildString {
            for (i in cutStack.lastIndex downTo 0) {
                append(if (cutStack[i] == '{') '}' else ']')
            }
        }
        attempts.add(cut + cutClosing)
    }

    for (attempt in attempts) {
        runCatching { lenientJson.parseToJsonElement(attempt) }.getOrNull()?.let { return it }
    }
    return null
}

fun parseStreamingAgentUi(stream: AgentUiStream?): AgentUiDocument? {
    if (stream == null || stream.tool != "render_ui") return null
    val args = stream.arguments.trim()
    if (args.length < 12) return null
    val repaired = repairIncompleteJson(args) as? JsonObject ?: return null
    val docCandidate = (repaired["document"] as? JsonObject) ?: repaired
    return normalizeAgentUiDocument(docCandidate)
}
