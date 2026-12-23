package app.aniplayer.ui.components.agentui

import android.graphics.Paint
import android.graphics.Typeface
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.asComposePath
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Fill
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.core.graphics.PathParser
import java.util.Locale
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow

private val CHART_PALETTE = listOf(
    Color(0xFF5BAEE3),
    Color(0xFF4C8FD6),
    Color(0xFF73C5B4),
    Color(0xFFF0A65B),
    Color(0xFFC67FD6),
    Color(0xFFEF7B91),
    Color(0xFF7898E8),
    Color(0xFF68B86D),
)

private data class ChartDatum(
    val label: String,
    val x: Double,
    val y: Double,
)

private fun parseNum(value: Any?): Double? = when (value) {
    is Number -> value.toDouble().takeIf { it.isFinite() }
    is String -> value.trim().toDoubleOrNull()?.takeIf { it.isFinite() }
    else -> null
}

private fun formatChartNum(value: Double): String {
    if (!value.isFinite()) return "0"
    return if (value % 1.0 == 0.0) value.toLong().toString() else String.format(Locale.US, "%.1f", value)
}

private fun normalizeChartData(rawData: Any?, xKey: String, yKey: String, labelKey: String): List<ChartDatum> {
    val list = rawData as? List<*> ?: return emptyList()
    val rows = mutableListOf<ChartDatum>()
    for (i in 0 until min(list.size, MAX_AGENT_UI_ITEMS)) {
        val entry = list[i]
        if (entry is Number && entry.toDouble().isFinite()) {
            rows.add(ChartDatum(label = "#${i + 1}", x = i.toDouble(), y = entry.toDouble()))
            continue
        }
        val obj = entry as? Map<*, *> ?: continue
        val yVal = parseNum(obj[yKey] ?: obj["value"] ?: obj["y"] ?: obj["score"] ?: obj["count"]) ?: continue
        val rawX = obj[xKey] ?: obj["x"] ?: obj["name"] ?: obj["label"] ?: "#${i + 1}"
        val xNum = parseNum(rawX)
        val rawLabel = obj[labelKey] ?: obj["label"] ?: obj["name"] ?: obj[xKey]
        val label = uiValueToString(rawLabel).trim().ifEmpty { "#${i + 1}" }.take(32)
        rows.add(ChartDatum(label = label, x = xNum ?: i.toDouble(), y = yVal))
    }
    return rows
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun AgentUiChart(props: Map<String, Any?>) {
    val kindRaw = uiValueToString(props["kind"]).lowercase().ifEmpty { "bar" }
    val kind = if (kindRaw in setOf("bar", "line", "pie", "scatter")) kindRaw else "bar"
    val xKey = uiValueToString(props["x"]).ifEmpty { "x" }
    val yKey = uiValueToString(props["y"]).ifEmpty { "y" }
    val labelKey = uiValueToString(props["label"]).ifEmpty { "label" }
    val title = uiValueToString(props["title"])
    val data = remember(props["data"], xKey, yKey, labelKey) {
        normalizeChartData(props["data"], xKey, yKey, labelKey)
    }
    var activeIndex by remember(data) { mutableStateOf<Int?>(null) }
    val scheme = MaterialTheme.colorScheme

    Surface(
        shape = RoundedCornerShape(16.dp),
        color = scheme.surfaceContainerLow.copy(alpha = 0.72f),
        border = BorderStroke(0.75.dp, scheme.outlineVariant.copy(alpha = 0.55f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(
            modifier = Modifier.padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (data.isEmpty()) {
                if (title.isNotEmpty()) {
                    Text(title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                }
                Text("暂无可绘制的数值数据", style = MaterialTheme.typography.bodySmall, color = scheme.onSurfaceVariant)
                return@Column
            }

            val active = activeIndex?.let { data.getOrNull(it) }
            val pieTotal = if (kind == "pie") data.sumOf { max(0.0, it.y) } else 0.0
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (title.isNotEmpty()) {
                    Text(
                        title,
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                } else {
                    Spacer(Modifier.weight(1f))
                }
                if (active != null) {
                    val tip = if (kind == "pie" && pieTotal > 0.0) {
                        val pct = ((max(0.0, active.y) / pieTotal) * 100.0).toInt()
                        "${active.label}: ${formatChartNum(active.y)} ($pct%)"
                    } else {
                        "${active.label}: ${formatChartNum(active.y)}"
                    }
                    Surface(
                        shape = RoundedCornerShape(50),
                        color = scheme.primaryContainer.copy(alpha = 0.65f),
                    ) {
                        Text(
                            tip,
                            style = MaterialTheme.typography.labelSmall,
                            color = scheme.onPrimaryContainer,
                            modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                        )
                    }
                }
            }

            if (kind == "pie") {
                if (pieTotal <= 0.0) {
                    Text("饼图数据总和为 0", style = MaterialTheme.typography.bodySmall, color = scheme.onSurfaceVariant)
                    return@Column
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    val dividerColor = scheme.surface
                    Canvas(modifier = Modifier.size(136.dp)) {
                        val diameter = min(size.width, size.height) - 8f
                        val topLeft = Offset((size.width - diameter) / 2f, (size.height - diameter) / 2f)
                        val arcSize = Size(diameter, diameter)
                        var startAngle = -90f
                        data.forEachIndexed { idx, item ->
                            val ratio = (max(0.0, item.y) / pieTotal).toFloat()
                            val sweep = ratio * 360f
                            val color = CHART_PALETTE[idx % CHART_PALETTE.size]
                            val alpha = if (activeIndex == null || activeIndex == idx) 0.94f else 0.4f
                            drawArc(
                                color = color.copy(alpha = alpha),
                                startAngle = startAngle,
                                sweepAngle = sweep,
                                useCenter = true,
                                topLeft = topLeft,
                                size = arcSize,
                            )
                            drawArc(
                                color = dividerColor,
                                startAngle = startAngle,
                                sweepAngle = sweep,
                                useCenter = true,
                                topLeft = topLeft,
                                size = arcSize,
                                style = Stroke(width = 2.5f),
                            )
                            startAngle += sweep
                        }
                    }
                    Column(
                        modifier = Modifier.weight(1f),
                        verticalArrangement = Arrangement.spacedBy(5.dp),
                    ) {
                        data.take(10).forEachIndexed { idx, item ->
                            val color = CHART_PALETTE[idx % CHART_PALETTE.size]
                            val selected = activeIndex == idx
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(8.dp))
                                    .background(if (selected) scheme.primaryContainer.copy(alpha = 0.45f) else Color.Transparent)
                                    .clickable { activeIndex = if (selected) null else idx }
                                    .padding(horizontal = 6.dp, vertical = 3.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                Box(Modifier.size(8.dp).clip(CircleShape).background(color))
                                Text(
                                    item.label,
                                    style = MaterialTheme.typography.labelSmall,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                                Text(
                                    formatChartNum(item.y),
                                    style = MaterialTheme.typography.labelSmall,
                                    fontWeight = FontWeight.Bold,
                                    color = scheme.onSurface,
                                )
                            }
                        }
                    }
                }
            } else {
                val gridColor = scheme.outlineVariant.copy(alpha = 0.45f)
                val labelColorArgb = scheme.onSurfaceVariant.toArgb()
                val lineColor = Color(0xFF4C9AC9)
                val dotFill = scheme.surface
                Canvas(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(190.dp),
                ) {
                    val padLeft = 42.dp.toPx()
                    val padRight = 12.dp.toPx()
                    val padTop = 12.dp.toPx()
                    val padBottom = 26.dp.toPx()
                    val plotW = max(1f, size.width - padLeft - padRight)
                    val plotH = max(1f, size.height - padTop - padBottom)

                    val minY = min(0.0, data.minOf { it.y })
                    val maxY = max(1.0, data.maxOf { it.y })
                    val spanY = if (maxY - minY == 0.0) 1.0 else maxY - minY
                    fun toY(v: Double): Float = (padTop + plotH - ((v - minY) / spanY) * plotH).toFloat()

                    val minX = data.minOf { it.x }
                    val maxX = data.maxOf { it.x }
                    val spanX = if (maxX - minX == 0.0) 1.0 else maxX - minX

                    val axisPaint = Paint().apply {
                        isAntiAlias = true
                        color = labelColorArgb
                        textSize = 10.dp.toPx()
                        textAlign = Paint.Align.RIGHT
                    }
                    val xPaint = Paint().apply {
                        isAntiAlias = true
                        color = labelColorArgb
                        textSize = 10.dp.toPx()
                        textAlign = Paint.Align.CENTER
                    }

                    val dash = PathEffect.dashPathEffect(floatArrayOf(6f, 6f), 0f)
                    listOf(0.0, 0.25, 0.5, 0.75, 1.0).forEach { t ->
                        val tick = minY + spanY * t
                        val yPos = toY(tick)
                        drawLine(
                            color = gridColor,
                            start = Offset(padLeft, yPos),
                            end = Offset(size.width - padRight, yPos),
                            strokeWidth = 1f,
                            pathEffect = dash,
                        )
                        drawIntoCanvas { canvas ->
                            canvas.nativeCanvas.drawText(
                                formatChartNum(tick),
                                padLeft - 6.dp.toPx(),
                                yPos + 3.5.dp.toPx(),
                                axisPaint,
                            )
                        }
                    }

                    val stride = max(1, ceil(data.size / 6.0).toInt())

                    when (kind) {
                        "bar" -> {
                            val slot = plotW / data.size
                            val barW = (slot * 0.64f).coerceIn(6.dp.toPx(), 34.dp.toPx())
                            val zeroY = toY(0.0)
                            data.forEachIndexed { idx, item ->
                                val xPos = padLeft + idx * slot + (slot - barW) / 2f
                                val yVal = toY(item.y)
                                val top = min(zeroY, yVal)
                                val barH = max(3f, abs(zeroY - yVal))
                                val color = CHART_PALETTE[idx % CHART_PALETTE.size]
                                val alpha = if (activeIndex == null || activeIndex == idx) 0.92f else 0.42f
                                drawRoundRect(
                                    color = color.copy(alpha = alpha),
                                    topLeft = Offset(xPos, top),
                                    size = Size(barW, barH),
                                    cornerRadius = CornerRadius(4.dp.toPx(), 4.dp.toPx()),
                                )
                                if (idx % stride == 0) {
                                    val shortLabel = if (item.label.length > 6) item.label.take(5) + "…" else item.label
                                    drawIntoCanvas { canvas ->
                                        canvas.nativeCanvas.drawText(
                                            shortLabel,
                                            xPos + barW / 2f,
                                            size.height - 6.dp.toPx(),
                                            xPaint,
                                        )
                                    }
                                }
                            }
                        }

                        "line" -> {
                            val step = if (data.size > 1) plotW / (data.size - 1) else 0f
                            val pts = data.mapIndexed { idx, item ->
                                val cx = if (data.size == 1) padLeft + plotW / 2f else padLeft + idx * step
                                Offset(cx, toY(item.y))
                            }
                            if (pts.size >= 2) {
                                val path = Path().apply {
                                    moveTo(pts.first().x, pts.first().y)
                                    pts.drop(1).forEach { lineTo(it.x, it.y) }
                                }
                                drawPath(
                                    path = path,
                                    color = lineColor,
                                    style = Stroke(width = 2.5.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round),
                                )
                            }
                            pts.forEachIndexed { idx, pt ->
                                val r = if (activeIndex == idx) 5.dp.toPx() else 3.5.dp.toPx()
                                drawCircle(color = dotFill, radius = r, center = pt)
                                drawCircle(color = lineColor, radius = r, center = pt, style = Stroke(width = 2.dp.toPx()))
                                if (idx % stride == 0) {
                                    val item = data[idx]
                                    val shortLabel = if (item.label.length > 6) item.label.take(5) + "…" else item.label
                                    drawIntoCanvas { canvas ->
                                        canvas.nativeCanvas.drawText(
                                            shortLabel,
                                            pt.x,
                                            size.height - 6.dp.toPx(),
                                            xPaint,
                                        )
                                    }
                                }
                            }
                        }

                        "scatter" -> {
                            data.forEachIndexed { idx, item ->
                                val cx = if (data.size == 1) {
                                    padLeft + plotW / 2f
                                } else {
                                    padLeft + (((item.x - minX) / spanX) * plotW).toFloat()
                                }
                                val cy = toY(item.y)
                                val color = CHART_PALETTE[idx % CHART_PALETTE.size]
                                val alpha = if (activeIndex == null || activeIndex == idx) 0.9f else 0.38f
                                val r = if (activeIndex == idx) 6.dp.toPx() else 4.2.dp.toPx()
                                drawCircle(color = color.copy(alpha = alpha), radius = r, center = Offset(cx, cy))
                            }
                        }
                    }
                }
                // 紧凑交互式图例条：移动端点击任意一项高亮查看精确值
                if (data.size <= 12) {
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        data.forEachIndexed { idx, item ->
                            val selected = activeIndex == idx
                            val color = if (kind == "line") lineColor else CHART_PALETTE[idx % CHART_PALETTE.size]
                            Surface(
                                onClick = { activeIndex = if (selected) null else idx },
                                shape = RoundedCornerShape(50),
                                color = if (selected) scheme.primaryContainer else scheme.surface.copy(alpha = 0.72f),
                                border = BorderStroke(
                                    0.75.dp,
                                    if (selected) scheme.primary.copy(alpha = 0.5f) else scheme.outlineVariant.copy(alpha = 0.5f),
                                ),
                            ) {
                                Row(
                                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                                ) {
                                    Box(Modifier.size(7.dp).clip(CircleShape).background(color))
                                    Text(
                                        "${item.label} ${formatChartNum(item.y)}",
                                        style = MaterialTheme.typography.labelSmall,
                                        color = if (selected) scheme.onPrimaryContainer else scheme.onSurfaceVariant,
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

private fun parseSvgColor(raw: Any?, fallback: Color? = null): Color? {
    val s = (raw as? String)?.trim() ?: return fallback
    if (s.isEmpty() || s.equals("none", ignoreCase = true) || s.equals("transparent", ignoreCase = true)) {
        return Color.Transparent
    }
    return runCatching { Color(android.graphics.Color.parseColor(s)) }.getOrDefault(fallback)
}

private fun DrawScope.drawSvgNode(
    node: AgentUiNode,
    scope: Map<String, Any?>,
    scaleX: Float,
    scaleY: Float,
    offsetX: Float,
    offsetY: Float,
    depth: Int,
) {
    if (depth > 12) return
    @Suppress("UNCHECKED_CAST")
    val props = (evaluateTemplate(node.props, scope) as? Map<String, Any?>).orEmpty()
    val alpha = (parseNum(props["opacity"])?.toFloat() ?: 1f).coerceIn(0f, 1f)
    val fill = parseSvgColor(props["fill"])
    val stroke = parseSvgColor(props["stroke"])
    val strokeW = ((parseNum(props["strokeWidth"])?.toFloat() ?: 1.5f) * min(scaleX, scaleY)).coerceAtLeast(1f)

    fun sx(v: Double): Float = ((v - offsetX) * scaleX).toFloat()
    fun sy(v: Double): Float = ((v - offsetY) * scaleY).toFloat()

    when (node.type) {
        "svgG" -> node.children.forEach { drawSvgNode(it, scope, scaleX, scaleY, offsetX, offsetY, depth + 1) }
        "svgRect" -> {
            val x = parseNum(props["x"]) ?: 0.0
            val y = parseNum(props["y"]) ?: 0.0
            val w = parseNum(props["width"]) ?: 0.0
            val h = parseNum(props["height"]) ?: 0.0
            val rx = ((parseNum(props["rx"]) ?: 0.0) * scaleX).toFloat()
            val ry = ((parseNum(props["ry"]) ?: parseNum(props["rx"]) ?: 0.0) * scaleY).toFloat()
            val tl = Offset(sx(x), sy(y))
            val sz = Size((w * scaleX).toFloat(), (h * scaleY).toFloat())
            if (fill != null && fill != Color.Transparent) {
                drawRoundRect(fill.copy(alpha = fill.alpha * alpha), tl, sz, CornerRadius(rx, ry))
            }
            if (stroke != null && stroke != Color.Transparent) {
                drawRoundRect(stroke.copy(alpha = stroke.alpha * alpha), tl, sz, CornerRadius(rx, ry), style = Stroke(strokeW))
            }
        }
        "svgCircle" -> {
            val cx = sx(parseNum(props["cx"]) ?: 0.0)
            val cy = sy(parseNum(props["cy"]) ?: 0.0)
            val r = ((parseNum(props["r"]) ?: 0.0) * min(scaleX, scaleY)).toFloat()
            if (fill != null && fill != Color.Transparent) {
                drawCircle(fill.copy(alpha = fill.alpha * alpha), radius = r, center = Offset(cx, cy))
            }
            if (stroke != null && stroke != Color.Transparent) {
                drawCircle(stroke.copy(alpha = stroke.alpha * alpha), radius = r, center = Offset(cx, cy), style = Stroke(strokeW))
            }
        }
        "svgEllipse" -> {
            val cx = sx(parseNum(props["cx"]) ?: 0.0)
            val cy = sy(parseNum(props["cy"]) ?: 0.0)
            val rx = ((parseNum(props["rx"]) ?: 0.0) * scaleX).toFloat()
            val ry = ((parseNum(props["ry"]) ?: 0.0) * scaleY).toFloat()
            val tl = Offset(cx - rx, cy - ry)
            val sz = Size(rx * 2f, ry * 2f)
            if (fill != null && fill != Color.Transparent) {
                drawOval(fill.copy(alpha = fill.alpha * alpha), topLeft = tl, size = sz)
            }
            if (stroke != null && stroke != Color.Transparent) {
                drawOval(stroke.copy(alpha = stroke.alpha * alpha), topLeft = tl, size = sz, style = Stroke(strokeW))
            }
        }
        "svgLine" -> {
            val p1 = Offset(sx(parseNum(props["x1"]) ?: 0.0), sy(parseNum(props["y1"]) ?: 0.0))
            val p2 = Offset(sx(parseNum(props["x2"]) ?: 0.0), sy(parseNum(props["y2"]) ?: 0.0))
            val c = stroke ?: fill ?: Color(0xFF4C9AC9)
            drawLine(c.copy(alpha = c.alpha * alpha), p1, p2, strokeWidth = strokeW, cap = StrokeCap.Round)
        }
        "svgPolyline", "svgPolygon" -> {
            val ptsRaw = uiValueToString(props["points"]).trim()
            val nums = Regex("-?\\d+(?:\\.\\d+)?").findAll(ptsRaw).mapNotNull { it.value.toDoubleOrNull() }.toList()
            if (nums.size >= 4) {
                val path = Path().apply {
                    moveTo(sx(nums[0]), sy(nums[1]))
                    var i = 2
                    while (i + 1 < nums.size) {
                        lineTo(sx(nums[i]), sy(nums[i + 1]))
                        i += 2
                    }
                    if (node.type == "svgPolygon") close()
                }
                if (fill != null && fill != Color.Transparent) {
                    drawPath(path, fill.copy(alpha = fill.alpha * alpha), style = Fill)
                }
                if (stroke != null && stroke != Color.Transparent) {
                    drawPath(path, stroke.copy(alpha = stroke.alpha * alpha), style = Stroke(strokeW, join = StrokeJoin.Round))
                }
            }
        }
        "svgPath" -> {
            val d = uiValueToString(props["d"]).trim()
            if (d.isNotEmpty()) {
                val androidPath = runCatching { PathParser.createPathFromPathData(d) }.getOrNull()
                if (androidPath != null) {
                    val matrix = android.graphics.Matrix().apply {
                        postTranslate(-offsetX, -offsetY)
                        postScale(scaleX, scaleY)
                    }
                    androidPath.transform(matrix)
                    val composePath = androidPath.asComposePath()
                    if (fill != null && fill != Color.Transparent) {
                        drawPath(composePath, fill.copy(alpha = fill.alpha * alpha), style = Fill)
                    }
                    if (stroke != null && stroke != Color.Transparent) {
                        drawPath(composePath, stroke.copy(alpha = stroke.alpha * alpha), style = Stroke(strokeW, cap = StrokeCap.Round, join = StrokeJoin.Round))
                    }
                }
            }
        }
        "svgText" -> {
            val text = uiValueToString(props["text"])
            if (text.isNotEmpty()) {
                val x = sx(parseNum(props["x"]) ?: 0.0)
                val y = sy(parseNum(props["y"]) ?: 0.0)
                val fontSize = ((parseNum(props["fontSize"]) ?: 12.0) * min(scaleX, scaleY)).toFloat().coerceIn(8f, 64f)
                val anchor = uiValueToString(props["textAnchor"]).lowercase()
                val textColor = fill ?: Color(0xFF254860)
                val paint = Paint().apply {
                    isAntiAlias = true
                    color = textColor.copy(alpha = textColor.alpha * alpha).toArgb()
                    this.textSize = fontSize
                    textAlign = when (anchor) {
                        "middle" -> Paint.Align.CENTER
                        "end" -> Paint.Align.RIGHT
                        else -> Paint.Align.LEFT
                    }
                    if (uiValueToString(props["fontWeight"]).lowercase() in setOf("bold", "600", "700", "800")) {
                        typeface = Typeface.DEFAULT_BOLD
                    }
                }
                drawIntoCanvas { canvas -> canvas.nativeCanvas.drawText(text, x, y, paint) }
            }
        }
    }
}

@Composable
internal fun AgentUiSvg(node: AgentUiNode, scope: Map<String, Any?>) {
    @Suppress("UNCHECKED_CAST")
    val props = (evaluateTemplate(node.props, scope) as? Map<String, Any?>).orEmpty()
    val width = (parseNum(props["width"]) ?: 320.0).coerceIn(40.0, 800.0)
    val height = (parseNum(props["height"]) ?: 180.0).coerceIn(40.0, 600.0)
    val title = uiValueToString(props["title"])
    val vbNums = uiValueToString(props["viewBox"]).trim()
        .split(Regex("\\s+"))
        .mapNotNull { it.toDoubleOrNull() }
    val (vbX, vbY, vbW, vbH) = if (vbNums.size == 4 && vbNums[2] > 0 && vbNums[3] > 0) {
        listOf(vbNums[0], vbNums[1], vbNums[2], vbNums[3])
    } else {
        listOf(0.0, 0.0, width, height)
    }
    val scheme = MaterialTheme.colorScheme
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = scheme.surfaceContainerLow.copy(alpha = 0.72f),
        border = BorderStroke(0.75.dp, scheme.outlineVariant.copy(alpha = 0.55f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (title.isNotEmpty()) {
                Text(title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
            }
            Canvas(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(180.dp),
            ) {
                val scale = min(size.width / vbW.toFloat(), size.height / vbH.toFloat())
                node.children.forEach { child ->
                    drawSvgNode(
                        node = child,
                        scope = scope,
                        scaleX = scale,
                        scaleY = scale,
                        offsetX = vbX.toFloat(),
                        offsetY = vbY.toFloat(),
                        depth = 0,
                    )
                }
            }
        }
    }
}

private data class MapMarker(
    val lat: Double,
    val lng: Double,
    val label: String,
    val detail: String?,
    val color: Color,
)

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun AgentUiMap(
    props: Map<String, Any?>,
    onExternalUrl: (String) -> Unit,
) {
    val title = uiValueToString(props["title"]).ifEmpty { "位置标记" }
    val markers = remember(props["markers"]) {
        val raw = props["markers"] as? List<*> ?: emptyList<Any?>()
        raw.take(MAX_AGENT_UI_ITEMS).mapIndexedNotNull { idx, item ->
            val obj = item as? Map<*, *> ?: return@mapIndexedNotNull null
            val lat = parseNum(obj["lat"])?.coerceIn(-85.0, 85.0) ?: return@mapIndexedNotNull null
            val lng = parseNum(obj["lng"])?.coerceIn(-180.0, 180.0) ?: return@mapIndexedNotNull null
            val label = uiValueToString(obj["label"] ?: obj["name"]).trim()
                .ifEmpty { String.format(Locale.US, "%.2f, %.2f", lat, lng) }
                .take(60)
            val detail = uiValueToString(obj["detail"]).trim().take(160).ifEmpty { null }
            val color = parseSvgColor(obj["color"])?.takeIf { it != Color.Transparent }
                ?: CHART_PALETTE[idx % CHART_PALETTE.size]
            MapMarker(lat = lat, lng = lng, label = label, detail = detail, color = color)
        }
    }
    var selected by remember(markers) { mutableStateOf(if (markers.isNotEmpty()) 0 else null) }
    val active = selected?.let { markers.getOrNull(it) }
    val scheme = MaterialTheme.colorScheme

    val centerPair = (props["center"] as? List<*>)?.takeIf { it.size >= 2 }?.let { pair ->
        val cLat = parseNum(pair[0])?.coerceIn(-85.0, 85.0)
        val cLng = parseNum(pair[1])?.coerceIn(-180.0, 180.0)
        if (cLat != null && cLng != null) cLat to cLng else null
    }
    val centerLat = centerPair?.first ?: if (markers.isNotEmpty()) markers.map { it.lat }.average() else 35.0
    val centerLng = centerPair?.second ?: if (markers.isNotEmpty()) markers.map { it.lng }.average() else 135.0
    val rawZoom = parseNum(props["zoom"])?.coerceIn(1.0, 16.0)

    Surface(
        shape = RoundedCornerShape(16.dp),
        color = scheme.surfaceContainerLow.copy(alpha = 0.72f),
        border = BorderStroke(0.75.dp, scheme.outlineVariant.copy(alpha = 0.55f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                Text(
                    active?.let {
                        "${it.label} (${String.format(Locale.US, "%.2f, %.2f", it.lat, it.lng)})"
                    } ?: "${markers.size} 个标记点",
                    style = MaterialTheme.typography.labelSmall,
                    color = scheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            val bgColor = scheme.primaryContainer.copy(alpha = 0.25f)
            val gridColor = scheme.primary.copy(alpha = 0.16f)
            val labelColorArgb = scheme.onSurface.toArgb()
            Canvas(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(170.dp)
                    .clip(RoundedCornerShape(12.dp)),
            ) {
                drawRect(bgColor)
                val dash = PathEffect.dashPathEffect(floatArrayOf(6f, 6f), 0f)
                listOf(0.2f, 0.4f, 0.6f, 0.8f).forEach { t ->
                    drawLine(gridColor, Offset(size.width * t, 0f), Offset(size.width * t, size.height), 1f, pathEffect = dash)
                    drawLine(gridColor, Offset(0f, size.height * t), Offset(size.width, size.height * t), 1f, pathEffect = dash)
                }
                val aspect = size.width / max(1f, size.height)
                val autoSpanLng = if (markers.size > 1) {
                    max(0.5, markers.maxOf { it.lng } - markers.minOf { it.lng }) * 1.6
                } else 40.0
                val autoSpanLat = if (markers.size > 1) {
                    max(0.3, markers.maxOf { it.lat } - markers.minOf { it.lat }) * 1.6
                } else 24.0
                val spanLng = if (rawZoom != null) {
                    min(360.0, 360.0 / 2.0.pow(rawZoom - 1.0))
                } else {
                    min(360.0, max(autoSpanLng, autoSpanLat * aspect))
                }
                val spanLat = min(170.0, spanLng / aspect)
                val textPaint = Paint().apply {
                    isAntiAlias = true
                    color = labelColorArgb
                    textSize = 10.5.dp.toPx()
                    textAlign = Paint.Align.CENTER
                }
                markers.forEachIndexed { idx, marker ->
                    val px = (size.width / 2f + ((marker.lng - centerLng) / spanLng) * size.width)
                        .toFloat().coerceIn(14.dp.toPx(), size.width - 14.dp.toPx())
                    val py = (size.height / 2f - ((marker.lat - centerLat) / spanLat) * size.height)
                        .toFloat().coerceIn(18.dp.toPx(), size.height - 14.dp.toPx())
                    val isSel = selected == idx
                    if (isSel) {
                        drawCircle(marker.color.copy(alpha = 0.24f), radius = 12.dp.toPx(), center = Offset(px, py))
                    }
                    drawCircle(marker.color, radius = if (isSel) 6.5.dp.toPx() else 5.dp.toPx(), center = Offset(px, py))
                    drawCircle(Color.White, radius = if (isSel) 6.5.dp.toPx() else 5.dp.toPx(), center = Offset(px, py), style = Stroke(2.dp.toPx()))
                    val shortName = if (marker.label.length > 12) marker.label.take(11) + "…" else marker.label
                    drawIntoCanvas { canvas ->
                        canvas.nativeCanvas.drawText(shortName, px, py - 9.dp.toPx(), textPaint)
                    }
                }
            }
            if (markers.isNotEmpty()) {
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    markers.take(12).forEachIndexed { idx, marker ->
                        val isSel = selected == idx
                        Surface(
                            onClick = { selected = idx },
                            shape = RoundedCornerShape(50),
                            color = if (isSel) scheme.primaryContainer else scheme.surface.copy(alpha = 0.72f),
                            border = BorderStroke(0.75.dp, if (isSel) scheme.primary.copy(alpha = 0.5f) else scheme.outlineVariant.copy(alpha = 0.5f)),
                        ) {
                            Row(
                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(5.dp),
                            ) {
                                Box(Modifier.size(7.dp).clip(CircleShape).background(marker.color))
                                Text(
                                    marker.label,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = if (isSel) scheme.onPrimaryContainer else scheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                }
            }
            if (active != null) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        active.detail ?: "${active.label} (${String.format(Locale.US, "%.4f, %.4f", active.lat, active.lng)})",
                        style = MaterialTheme.typography.bodySmall,
                        color = scheme.onSurfaceVariant,
                        modifier = Modifier.weight(1f),
                    )
                    TextButton(
                        onClick = {
                            val url = String.format(
                                Locale.US,
                                "https://www.openstreetmap.org/?mlat=%.5f&mlon=%.5f#map=14/%.5f/%.5f",
                                active.lat,
                                active.lng,
                                active.lat,
                                active.lng,
                            )
                            onExternalUrl(url)
                        },
                    ) {
                        Text("查看地图", style = MaterialTheme.typography.labelMedium)
                    }
                }
            }
        }
    }
}
