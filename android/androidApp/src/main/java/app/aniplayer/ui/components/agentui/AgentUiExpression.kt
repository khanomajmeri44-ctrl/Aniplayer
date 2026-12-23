package app.aniplayer.ui.components.agentui

import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToLong

private const val MAX_EXPR_STEPS = 400
private const val MAX_TEMPLATE_DEPTH = 10
private val FORBIDDEN_MEMBER_KEYS = setOf("__proto__", "prototype", "constructor")

/**
 * 构建表达式求值作用域：同时支持 `state.xxx` 与顶层 `xxx`（与 Web 端 buildAgentUiScope 对齐）。
 */
fun buildAgentUiScope(
    state: Map<String, Any?>,
    locals: Map<String, Any?> = emptyMap(),
): Map<String, Any?> {
    val scope = linkedMapOf<String, Any?>()
    for ((k, v) in state) {
        if (k != "state" && k !in FORBIDDEN_MEMBER_KEYS) scope[k] = v
    }
    scope["state"] = state
    for ((k, v) in locals) {
        if (k !in FORBIDDEN_MEMBER_KEYS) scope[k] = v
    }
    return scope
}

fun readStatePath(state: Map<String, Any?>, path: String): Any? {
    if (!isSafeStatePath(path)) return null
    val clean = path.removePrefix("state.")
    var cur: Any? = state
    for (seg in clean.split('.')) {
        if (seg in FORBIDDEN_MEMBER_KEYS) return null
        cur = when (cur) {
            is Map<*, *> -> cur[seg]
            else -> return null
        }
    }
    return cur
}

fun writeStatePath(state: Map<String, Any?>, path: String, value: Any?): Map<String, Any?> {
    if (!isSafeStatePath(path)) return state
    val segments = path.removePrefix("state.").split('.')
    if (segments.isEmpty() || segments.any { it.isEmpty() || it in FORBIDDEN_MEMBER_KEYS || it.startsWith("_") }) {
        return state
    }
    fun update(current: Map<String, Any?>, index: Int): Map<String, Any?> {
        val next = LinkedHashMap(current)
        val key = segments[index]
        if (index == segments.lastIndex) {
            next[key] = toSafeUiValue(value)
        } else {
            @Suppress("UNCHECKED_CAST")
            val child = (current[key] as? Map<String, Any?>).orEmpty()
            next[key] = update(child, index + 1)
        }
        return next
    }
    return update(state, 0)
}

fun uiValueToString(value: Any?): String = when (value) {
    null -> ""
    is String -> value
    is Boolean -> value.toString()
    is Number -> {
        val d = value.toDouble()
        if (!d.isFinite()) "" else if (d % 1.0 == 0.0) d.toLong().toString() else d.toString()
    }
    else -> ""
}

fun uiValueToNumber(value: Any?, fallback: Double = 0.0): Double = when (value) {
    is Number -> value.toDouble().takeIf { it.isFinite() } ?: fallback
    is String -> value.trim().toDoubleOrNull()?.takeIf { it.isFinite() } ?: fallback
    is Boolean -> if (value) 1.0 else 0.0
    else -> fallback
}

fun uiValueTruthy(value: Any?): Boolean = when (value) {
    null -> false
    is Boolean -> value
    is Number -> value.toDouble().let { it.isFinite() && it != 0.0 }
    is String -> value.isNotEmpty()
    is List<*> -> true
    is Map<*, *> -> true
    else -> false
}

/**
 * 递归求值 props / 值中的 `{{ expr }}` 模板。
 * - 纯表达式 `{{ expr }}` 保留原始类型（数组、数值、布尔、对象）
 * - 混合字符串 `"评分 {{ it.score }} 分"` 拼接为字符串
 */
fun evaluateTemplate(value: Any?, scope: Map<String, Any?>, depth: Int = 0): Any? {
    if (depth > MAX_TEMPLATE_DEPTH || value == null) return value
    return when (value) {
        is String -> {
            if (!value.contains("{{")) return value
            if (!isSafeExpressionString(value)) return ""
            val trimmed = value.trim()
            if (isPureExpression(trimmed)) {
                val expr = trimmed.substring(2, trimmed.length - 2).trim()
                return evaluateExpression(expr, scope)
            }
            val sb = StringBuilder()
            var cursor = 0
            while (cursor < value.length) {
                val open = value.indexOf("{{", cursor)
                if (open == -1) {
                    sb.append(value.substring(cursor))
                    break
                }
                sb.append(value.substring(cursor, open))
                val close = value.indexOf("}}", open + 2)
                if (close == -1) break
                val expr = value.substring(open + 2, close).trim()
                val evaluated = evaluateExpression(expr, scope)
                sb.append(uiValueToString(evaluated))
                cursor = close + 2
            }
            sb.toString()
        }
        is List<*> -> value.map { evaluateTemplate(it, scope, depth + 1) }
        is Map<*, *> -> buildMap {
            for ((k, v) in value) {
                val key = k as? String ?: continue
                put(key, evaluateTemplate(v, scope, depth + 1))
            }
        }
        else -> value
    }
}

private enum class TokKind {
    NUMBER, STRING, IDENT, OP, LPAREN, RPAREN, LBRACKET, RBRACKET, DOT, COMMA, QUESTION, COLON, EOF
}

private data class Tok(val kind: TokKind, val text: String)

private fun tokenizeExpression(input: String): List<Tok>? {
    val tokens = mutableListOf<Tok>()
    var i = 0
    val n = input.length
    while (i < n) {
        val ch = input[i]
        if (ch.isWhitespace()) {
            i += 1
            continue
        }
        when {
            ch.isDigit() -> {
                val start = i
                var dotSeen = false
                while (i < n && (input[i].isDigit() || (input[i] == '.' && !dotSeen))) {
                    if (input[i] == '.') dotSeen = true
                    i += 1
                }
                tokens.add(Tok(TokKind.NUMBER, input.substring(start, i)))
            }
            ch == '"' || ch == '\'' -> {
                val quote = ch
                i += 1
                val sb = StringBuilder()
                while (i < n && input[i] != quote) {
                    if (input[i] == '\\' && i + 1 < n) {
                        i += 1
                        sb.append(
                            when (input[i]) {
                                'n' -> '\n'
                                't' -> '\t'
                                'r' -> '\r'
                                else -> input[i]
                            },
                        )
                    } else {
                        sb.append(input[i])
                    }
                    i += 1
                }
                if (i >= n) return null
                i += 1
                tokens.add(Tok(TokKind.STRING, sb.toString()))
            }
            ch.isLetter() || ch == '_' || ch == '$' -> {
                val start = i
                while (i < n && (input[i].isLetterOrDigit() || input[i] == '_' || input[i] == '$')) {
                    i += 1
                }
                tokens.add(Tok(TokKind.IDENT, input.substring(start, i)))
            }
            else -> {
                val three = if (i + 3 <= n) input.substring(i, i + 3) else ""
                val two = if (i + 2 <= n) input.substring(i, i + 2) else ""
                when {
                    three == "===" || three == "!==" -> {
                        tokens.add(Tok(TokKind.OP, three))
                        i += 3
                    }
                    two in setOf("==", "!=", "<=", ">=", "&&", "||", "??") -> {
                        tokens.add(Tok(TokKind.OP, two))
                        i += 2
                    }
                    ch == '(' -> { tokens.add(Tok(TokKind.LPAREN, "(")); i += 1 }
                    ch == ')' -> { tokens.add(Tok(TokKind.RPAREN, ")")); i += 1 }
                    ch == '[' -> { tokens.add(Tok(TokKind.LBRACKET, "[")); i += 1 }
                    ch == ']' -> { tokens.add(Tok(TokKind.RBRACKET, "]")); i += 1 }
                    ch == '.' -> { tokens.add(Tok(TokKind.DOT, ".")); i += 1 }
                    ch == ',' -> { tokens.add(Tok(TokKind.COMMA, ",")); i += 1 }
                    ch == '?' -> { tokens.add(Tok(TokKind.QUESTION, "?")); i += 1 }
                    ch == ':' -> { tokens.add(Tok(TokKind.COLON, ":")); i += 1 }
                    ch in "+-*/%<>!" -> { tokens.add(Tok(TokKind.OP, ch.toString())); i += 1 }
                    else -> return null
                }
            }
        }
    }
    tokens.add(Tok(TokKind.EOF, ""))
    return tokens
}

private class ExprParser(
    private val tokens: List<Tok>,
    private val scope: Map<String, Any?>,
) {
    private var pos = 0
    private var steps = 0

    private fun peek(): Tok = tokens[min(pos, tokens.lastIndex)]
    private fun next(): Tok {
        steps += 1
        if (steps > MAX_EXPR_STEPS) throw IllegalStateException("Expression budget exceeded")
        return tokens[pos++]
    }

    private fun matchOp(vararg ops: String): String? {
        val tok = peek()
        if (tok.kind == TokKind.OP && tok.text in ops) {
            next()
            return tok.text
        }
        return null
    }

    fun parse(): Any? {
        val v = parseTernary()
        return if (peek().kind == TokKind.EOF) v else null
    }

    private fun parseTernary(): Any? {
        val cond = parseNullish()
        if (peek().kind == TokKind.QUESTION) {
            next()
            val whenTrue = parseTernary()
            if (peek().kind != TokKind.COLON) return null
            next()
            val whenFalse = parseTernary()
            return if (uiValueTruthy(cond)) whenTrue else whenFalse
        }
        return cond
    }

    private fun parseNullish(): Any? {
        var left = parseOr()
        while (matchOp("??") != null) {
            val right = parseOr()
            left = left ?: right
        }
        return left
    }

    private fun parseOr(): Any? {
        var left = parseAnd()
        while (matchOp("||") != null) {
            val right = parseAnd()
            left = if (uiValueTruthy(left)) left else right
        }
        return left
    }

    private fun parseAnd(): Any? {
        var left = parseEquality()
        while (matchOp("&&") != null) {
            val right = parseEquality()
            left = if (uiValueTruthy(left)) right else left
        }
        return left
    }

    private fun parseEquality(): Any? {
        var left = parseCompare()
        while (true) {
            val op = matchOp("==", "===", "!=", "!==") ?: break
            val right = parseCompare()
            val eq = uiEquals(left, right)
            left = if (op.startsWith("!")) !eq else eq
        }
        return left
    }

    private fun parseCompare(): Any? {
        var left = parseAdditive()
        while (true) {
            val op = matchOp("<", "<=", ">", ">=") ?: break
            val right = parseAdditive()
            val l = uiValueToNumber(left, Double.NaN)
            val r = uiValueToNumber(right, Double.NaN)
            left = if (l.isNaN() || r.isNaN()) {
                val ls = uiValueToString(left)
                val rs = uiValueToString(right)
                when (op) {
                    "<" -> ls < rs
                    "<=" -> ls <= rs
                    ">" -> ls > rs
                    else -> ls >= rs
                }
            } else {
                when (op) {
                    "<" -> l < r
                    "<=" -> l <= r
                    ">" -> l > r
                    else -> l >= r
                }
            }
        }
        return left
    }

    private fun parseAdditive(): Any? {
        var left = parseMultiplicative()
        while (true) {
            val op = matchOp("+", "-") ?: break
            val right = parseMultiplicative()
            left = if (op == "+") {
                if (left is String || right is String) {
                    uiValueToString(left) + uiValueToString(right)
                } else {
                    uiValueToNumber(left) + uiValueToNumber(right)
                }
            } else {
                uiValueToNumber(left) - uiValueToNumber(right)
            }
        }
        return left
    }

    private fun parseMultiplicative(): Any? {
        var left = parseUnary()
        while (true) {
            val op = matchOp("*", "/", "%") ?: break
            val right = parseUnary()
            val l = uiValueToNumber(left)
            val r = uiValueToNumber(right)
            left = when (op) {
                "*" -> l * r
                "/" -> if (r == 0.0) 0.0 else l / r
                else -> if (r == 0.0) 0.0 else l % r
            }
        }
        return left
    }

    private fun parseUnary(): Any? {
        val op = matchOp("!", "-", "+")
        if (op != null) {
            val v = parseUnary()
            return when (op) {
                "!" -> !uiValueTruthy(v)
                "-" -> -uiValueToNumber(v)
                else -> uiValueToNumber(v)
            }
        }
        return parsePostfix()
    }

    private fun parsePostfix(): Any? {
        var current = parsePrimary()
        while (true) {
            when (peek().kind) {
                TokKind.DOT -> {
                    next()
                    val propTok = next()
                    if (propTok.kind != TokKind.IDENT) return null
                    val prop = propTok.text
                    if (prop in FORBIDDEN_MEMBER_KEYS) return null
                    if (peek().kind == TokKind.LPAREN) {
                        val args = parseArgList()
                        current = callSafeMethod(current, prop, args)
                    } else {
                        current = readMember(current, prop)
                    }
                }
                TokKind.LBRACKET -> {
                    next()
                    val idxVal = parseTernary()
                    if (peek().kind != TokKind.RBRACKET) return null
                    next()
                    current = readIndex(current, idxVal)
                }
                else -> break
            }
        }
        return current
    }

    private fun parseArgList(): List<Any?> {
        next() // '('
        val args = mutableListOf<Any?>()
        if (peek().kind != TokKind.RPAREN) {
            while (args.size < 8) {
                args.add(parseTernary())
                if (peek().kind == TokKind.COMMA) {
                    next()
                } else {
                    break
                }
            }
        }
        if (peek().kind == TokKind.RPAREN) next()
        return args
    }

    private fun parsePrimary(): Any? {
        val tok = next()
        return when (tok.kind) {
            TokKind.NUMBER -> tok.text.toDoubleOrNull() ?: 0.0
            TokKind.STRING -> tok.text
            TokKind.IDENT -> when (tok.text) {
                "true" -> true
                "false" -> false
                "null", "undefined" -> null
                "Math" -> MathNamespace
                "Number" -> if (peek().kind == TokKind.LPAREN) uiValueToNumber(parseArgList().firstOrNull()) else null
                "String" -> if (peek().kind == TokKind.LPAREN) uiValueToString(parseArgList().firstOrNull()) else null
                "Boolean" -> if (peek().kind == TokKind.LPAREN) uiValueTruthy(parseArgList().firstOrNull()) else null
                else -> {
                    if (tok.text in FORBIDDEN_MEMBER_KEYS) null else scope[tok.text]
                }
            }
            TokKind.LPAREN -> {
                val inner = parseTernary()
                if (peek().kind == TokKind.RPAREN) next()
                inner
            }
            TokKind.LBRACKET -> {
                val items = mutableListOf<Any?>()
                if (peek().kind != TokKind.RBRACKET) {
                    while (items.size < MAX_AGENT_UI_ITEMS) {
                        items.add(parseTernary())
                        if (peek().kind == TokKind.COMMA) next() else break
                    }
                }
                if (peek().kind == TokKind.RBRACKET) next()
                items
            }
            else -> null
        }
    }

    private fun readMember(target: Any?, prop: String): Any? = when (target) {
        is Map<*, *> -> target[prop]
        is List<*> -> if (prop == "length") target.size.toDouble() else null
        is String -> if (prop == "length") target.length.toDouble() else null
        else -> null
    }

    private fun readIndex(target: Any?, idx: Any?): Any? = when (target) {
        is List<*> -> {
            val i = uiValueToNumber(idx, -1.0).toInt()
            if (i in target.indices) target[i] else null
        }
        is Map<*, *> -> {
            val k = uiValueToString(idx)
            if (k in FORBIDDEN_MEMBER_KEYS) null else target[k]
        }
        is String -> {
            val i = uiValueToNumber(idx, -1.0).toInt()
            if (i in target.indices) target[i].toString() else null
        }
        else -> null
    }

    private fun callSafeMethod(target: Any?, method: String, args: List<Any?>): Any? = when (target) {
        MathNamespace -> {
            val a = uiValueToNumber(args.getOrNull(0))
            val b = uiValueToNumber(args.getOrNull(1))
            when (method) {
                "round" -> a.roundToLong().toDouble()
                "floor" -> floor(a)
                "ceil" -> ceil(a)
                "abs" -> abs(a)
                "min" -> if (args.size >= 2) min(a, b) else a
                "max" -> if (args.size >= 2) max(a, b) else a
                else -> null
            }
        }
        is String -> when (method) {
            "toLowerCase" -> target.lowercase()
            "toUpperCase" -> target.uppercase()
            "trim" -> target.trim()
            "includes" -> target.contains(uiValueToString(args.firstOrNull()))
            "startsWith" -> target.startsWith(uiValueToString(args.firstOrNull()))
            "endsWith" -> target.endsWith(uiValueToString(args.firstOrNull()))
            "slice" -> {
                val start = uiValueToNumber(args.getOrNull(0), 0.0).toInt().let {
                    if (it < 0) (target.length + it).coerceAtLeast(0) else it.coerceAtMost(target.length)
                }
                val end = args.getOrNull(1)?.let { v ->
                    uiValueToNumber(v, target.length.toDouble()).toInt().let {
                        if (it < 0) (target.length + it).coerceAtLeast(0) else it.coerceAtMost(target.length)
                    }
                } ?: target.length
                if (start <= end) target.substring(start, end) else ""
            }
            else -> null
        }
        is List<*> -> when (method) {
            "includes" -> args.firstOrNull()?.let { needle -> target.any { uiEquals(it, needle) } } ?: false
            "join" -> {
                val sep = if (args.isEmpty()) "," else uiValueToString(args.firstOrNull())
                target.joinToString(sep) { uiValueToString(it) }
            }
            "slice" -> {
                val start = uiValueToNumber(args.getOrNull(0), 0.0).toInt().let {
                    if (it < 0) (target.size + it).coerceAtLeast(0) else it.coerceAtMost(target.size)
                }
                val end = args.getOrNull(1)?.let { v ->
                    uiValueToNumber(v, target.size.toDouble()).toInt().let {
                        if (it < 0) (target.size + it).coerceAtLeast(0) else it.coerceAtMost(target.size)
                    }
                } ?: target.size
                if (start <= end) target.subList(start, end) else emptyList<Any?>()
            }
            else -> null
        }
        is Number -> when (method) {
            "toFixed" -> {
                val digits = uiValueToNumber(args.firstOrNull(), 0.0).toInt().coerceIn(0, 6)
                "%.${digits}f".format(java.util.Locale.US, target.toDouble())
            }
            else -> null
        }
        else -> null
    }

    private fun uiEquals(a: Any?, b: Any?): Boolean {
        if (a == null && b == null) return true
        if (a == null || b == null) return false
        if (a is Number && b is Number) return a.toDouble() == b.toDouble()
        return a == b
    }

    private object MathNamespace
}

fun evaluateExpression(expression: String, scope: Map<String, Any?>): Any? {
    val trimmed = expression.trim()
    if (trimmed.isEmpty() || trimmed.length > 1_200 || !isSafeExpressionString("{{$trimmed}}")) return null
    val tokens = tokenizeExpression(trimmed) ?: return null
    return runCatching { ExprParser(tokens, scope).parse() }.getOrNull()
}
