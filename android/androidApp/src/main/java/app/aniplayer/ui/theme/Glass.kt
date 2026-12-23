package app.aniplayer.ui.theme

import android.graphics.Shader.TileMode
import android.os.Build
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.graphics.layer.GraphicsLayer
import androidx.compose.ui.graphics.layer.drawLayer
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionInWindow
import androidx.compose.ui.unit.*
import kotlin.math.ceil

val LocalDockBottom = compositionLocalOf { 0.dp }
val LocalGlassTop = compositionLocalOf { 0.dp }

/** Controls float above content. Content surfaces never sample their own children. */
enum class GlassMaterial { Regular, Clear, Content }

/** One content recording, shared by any number of independent glass panels. */
@Stable
class GlassBackdropSource(val layer: GraphicsLayer) {
    var origin by mutableStateOf(Offset.Zero)
    var size by mutableStateOf(Size.Zero)
}
val LocalGlassSource = compositionLocalOf<GlassBackdropSource?> { null }

@Composable
fun rememberGlassSource(): GlassBackdropSource {
    val layer = rememberGraphicsLayer()
    return remember(layer) { GlassBackdropSource(layer) }
}

@Composable
fun Modifier.recordGlassSource(source: GlassBackdropSource, enabled: Boolean = ThemeState.liquidGlass): Modifier {
    if (!enabled || Build.VERSION.SDK_INT < 31) return this
    val background = MaterialTheme.colorScheme.background
    return onGloballyPositioned {
        source.origin = it.positionInWindow()
        source.size = Size(it.size.width.toFloat(), it.size.height.toFloat())
    }.drawWithContent {
        source.layer.record {
            drawRect(background)
            this@drawWithContent.drawContent()
        }
        drawLayer(source.layer)
    }
}

/** 光学级液态玻璃参数（与普通高半径毛玻璃区分：低模糊高通透 + 强边缘折射 + 棱镜色散 + 菲涅尔高光）。 */
@Immutable
internal data class LiquidGlassOptics(
    val blurDp: Float,
    val bevelDp: Float,
    val refractDp: Float,
    val dispersionDp: Float,
    val sampledTintAlpha: Float,
    val fallbackTintAlpha: Float,
)

internal fun resolveLiquidGlassOptics(material: GlassMaterial, dark: Boolean): LiquidGlassOptics = when (material) {
    GlassMaterial.Clear -> LiquidGlassOptics(
        blurDp = 1.4f,
        bevelDp = 18f,
        refractDp = 15f,
        dispersionDp = 2.2f,
        sampledTintAlpha = if (dark) 0.14f else 0.10f,
        fallbackTintAlpha = if (dark) 0.44f else 0.56f,
    )
    GlassMaterial.Regular -> LiquidGlassOptics(
        blurDp = 2.4f,
        bevelDp = 20f,
        refractDp = 12.5f,
        dispersionDp = 1.6f,
        sampledTintAlpha = if (dark) 0.24f else 0.16f,
        fallbackTintAlpha = if (dark) 0.80f else 0.84f,
    )
    GlassMaterial.Content -> LiquidGlassOptics(
        blurDp = 0f,
        bevelDp = 0f,
        refractDp = 0f,
        dispersionDp = 0f,
        sampledTintAlpha = if (dark) 0.88f else 0.90f,
        fallbackTintAlpha = if (dark) 0.88f else 0.90f,
    )
}

/**
 * Apple iOS 26 风格光学液态玻璃 AGSL 着色器（物理像素坐标系，预乘 Alpha）：
 * 1. 基于圆角矩形 SDF 构造凸面厚玻璃截面（或顶部悬栏底边曲面唇），按斯涅尔折射沿法线向内拉弯背景；
 * 2. 在曲面斜率最大处施加微弱 RGB 棱镜色散（中心平区零色散，保证文字锐利无彩边）；
 * 3. 叠加双角度各向异性菲涅尔高光（左上主光源弧 + 右下内部焦散反光 + 玻璃厚度微暗槽）与色彩通透度增强。
 */
internal const val LIQUID_GLASS_AGSL = """
uniform shader content;
uniform float2 uSize;
uniform float4 uRadii;
uniform float uBevel;
uniform float uRefract;
uniform float uDispersion;
uniform float uMargin;
uniform float uDark;
uniform float uBottomEdgeOnly;

half4 main(float2 fragCoord) {
    float2 pc = fragCoord - float2(uMargin);
    float2 p = pc - uSize * 0.5;
    float2 n;
    float d;
    if (uBottomEdgeOnly > 0.5) {
        d = max(uSize.y - pc.y, 0.0);
        n = float2(0.0, 1.0);
    } else {
        float r = p.y < 0.0 ? (p.x < 0.0 ? uRadii.x : uRadii.y) : (p.x < 0.0 ? uRadii.w : uRadii.z);
        float2 q = abs(p) - (uSize * 0.5 - float2(r));
        float2 outside = max(q, float2(0.0));
        float len = length(outside);
        n = len > 0.0001 ? outside / len : (q.x > q.y ? float2(1.0, 0.0) : float2(0.0, 1.0));
        n *= float2(p.x < 0.0 ? -1.0 : 1.0, p.y < 0.0 ? -1.0 : 1.0);
        float sd = len + min(max(q.x, q.y), 0.0) - r;
        d = max(-sd, 0.0);
    }

    float t = clamp(1.0 - d / max(uBevel, 0.001), 0.0, 1.0);
    // 凸面厚玻璃曲率：边缘陡峭折弯，中心平缓通透
    float smoothT = t * t * (3.0 - 2.0 * t);
    float lens = mix(smoothT, pow(max(t, 0.0), 2.3), 0.55);
    float2 minUv = float2(0.5);
    float2 maxUv = uSize + float2(2.0 * uMargin - 0.5);

    // 斯涅尔内弯折射 + 边缘棱镜色散（R/G/B 折射率微小分离）
    float2 baseUv = fragCoord - n * (lens * uRefract);
    float disp = pow(max(t, 0.0), 1.9) * uDispersion;
    float2 uvR = clamp(baseUv - n * disp, minUv, maxUv);
    float2 uvG = clamp(baseUv, minUv, maxUv);
    float2 uvB = clamp(baseUv + n * disp, minUv, maxUv);

    half4 sR = content.eval(uvR);
    half4 sG = content.eval(uvG);
    half4 sB = content.eval(uvB);
    float a = sG.a;
    float3 rgb = float3(
        sR.a > 0.001 ? sR.r / sR.a : 0.0,
        sG.a > 0.001 ? sG.g / sG.a : 0.0,
        sB.a > 0.001 ? sB.b / sB.a : 0.0
    );

    // 晶体色彩鲜活度提升（区别于灰蒙蒙毛玻璃的关键）
    float luma = dot(rgb, float3(0.2126, 0.7152, 0.0722));
    rgb = mix(float3(luma), rgb, uDark > 0.5 ? 1.26 : 1.22);

    // 双角度菲涅尔高光 + 对侧内部焦散反光 + 玻璃厚度微暗槽
    float fresnel = pow(max(t, 0.0), 2.4);
    float rimBand = smoothstep(0.74, 0.99, t);
    float innerGroove = smoothstep(0.42, 0.72, t) * (1.0 - rimBand);
    float keyLight = pow(max(dot(n, normalize(float2(-0.58, -0.81))), 0.0), 1.6);
    float caustic = pow(max(dot(n, normalize(float2(0.58, 0.81))), 0.0), 2.2);

    float specBoost = fresnel * (keyLight * (uDark > 0.5 ? 0.28 : 0.24) + caustic * (uDark > 0.5 ? 0.14 : 0.12));
    float rimGlow = rimBand * (uDark > 0.5 ? (0.14 + keyLight * 0.34 + caustic * 0.18) : (0.18 + keyLight * 0.42 + caustic * 0.22));
    rgb *= 1.0 - innerGroove * (uDark > 0.5 ? 0.10 : 0.055);
    rgb += float3(specBoost + rimGlow);

    return half4(clamp(rgb, 0.0, 1.0) * a, a);
}
"""

/** Effect/layer state belongs to a panel, never to the shared source. */
@Stable
class BackdropGlass(val backdropSource: GlassBackdropSource, val blurred: GraphicsLayer) {
    constructor(source: GraphicsLayer, blurred: GraphicsLayer) : this(GlassBackdropSource(source), blurred)
    val source get() = backdropSource.layer
    var contentOrigin: Offset
        get() = backdropSource.origin
        set(value) { backdropSource.origin = value }
    var contentSize: Size
        get() = backdropSource.size
        set(value) { backdropSource.size = value }
    var panelOrigin by mutableStateOf(Offset.Zero)
    val isShaderPath get() = Build.VERSION.SDK_INT >= 33
    val hasEffect get() = Build.VERSION.SDK_INT >= 31 && !failed
    private var failed = false
    private var shader: android.graphics.RuntimeShader? = null
    private var key: List<Any>? = null
    private var margin = 0f
    var effect: RenderEffect? = null
        private set

    fun prepare(
        size: Size,
        radii: List<Float>,
        density: Float,
        dark: Boolean,
        material: GlassMaterial,
        bottomEdgeOnly: Boolean = false,
    ) {
        if (Build.VERSION.SDK_INT < 31 || failed || size.width <= 0f || size.height <= 0f) return
        val next = listOf(size, radii, density, dark, material, bottomEdgeOnly)
        if (key == next) return
        key = next
        val optics = resolveLiquidGlassOptics(material, dark)
        val blur = optics.blurDp * density
        val bevel = if (bottomEdgeOnly) 14f * density else optics.bevelDp * density
        val refract = (if (bottomEdgeOnly) optics.refractDp * 0.72f else optics.refractDp) * density
        val dispersion = (if (bottomEdgeOnly) optics.dispersionDp * 0.75f else optics.dispersionDp) * density
        margin = ceil(blur * 3f + refract + dispersion + 2f * density)
        effect = try {
            val softBlur = android.graphics.RenderEffect.createBlurEffect(blur, blur, TileMode.CLAMP)
            if (Build.VERSION.SDK_INT >= 33) {
                val runtime = shader ?: android.graphics.RuntimeShader(LIQUID_GLASS_AGSL).also { shader = it }
                runtime.setFloatUniform("uSize", size.width, size.height)
                runtime.setFloatUniform("uRadii", radii[0], radii[1], radii[2], radii[3])
                runtime.setFloatUniform("uBevel", bevel)
                runtime.setFloatUniform("uRefract", refract)
                runtime.setFloatUniform("uDispersion", dispersion)
                runtime.setFloatUniform("uMargin", margin)
                runtime.setFloatUniform("uDark", if (dark) 1f else 0f)
                runtime.setFloatUniform("uBottomEdgeOnly", if (bottomEdgeOnly) 1f else 0f)
                android.graphics.RenderEffect.createChainEffect(
                    android.graphics.RenderEffect.createRuntimeShaderEffect(runtime, "content"), softBlur,
                ).asComposeRenderEffect()
            } else softBlur.asComposeRenderEffect()
        } catch (_: IllegalArgumentException) {
            failed = true
            null
        } catch (_: IllegalStateException) {
            failed = true
            null
        }
        blurred.renderEffect = effect
    }

    fun draw(scope: androidx.compose.ui.graphics.drawscope.DrawScope) = with(scope) {
        if (!hasEffect || contentSize == Size.Zero || effect == null) return@with
        val delta = panelOrigin - contentOrigin
        blurred.record(this, layoutDirection, IntSize(ceil(size.width + margin * 2).toInt(), ceil(size.height + margin * 2).toInt())) {
            // Panel origin is at +margin in the recording, not -margin.
            translate(margin - delta.x, margin - delta.y) { drawLayer(source) }
        }
        translate(-margin, -margin) { drawLayer(blurred) }
    }
}

@Composable
fun rememberGlassPanel(source: GlassBackdropSource): BackdropGlass {
    val layer = rememberGraphicsLayer()
    return remember(source, layer) { BackdropGlass(source, layer) }
}

@Composable
fun Modifier.liquidGlass(
    cornerRadius: Dp,
    enabled: Boolean = ThemeState.liquidGlass,
    backdrop: BackdropGlass? = null,
    shapeOverride: Shape? = null,
    tintScale: Float = 1f,
    material: GlassMaterial = GlassMaterial.Regular,
    darkOverride: Boolean? = null,
): Modifier {
    if (!enabled) return this
    val source = if (material == GlassMaterial.Content) null else LocalGlassSource.current
    val panel = if (material == GlassMaterial.Content) null else backdrop ?: source?.let { rememberGlassPanel(it) }
    val dark = darkOverride ?: (MaterialTheme.colorScheme.surface.luminance() < 0.5f)
    val surface = if (darkOverride == true) Color(0xFF181D25) else MaterialTheme.colorScheme.surface
    val shape = shapeOverride ?: RoundedCornerShape(cornerRadius)
    return (if (panel != null) onGloballyPositioned { panel.panelOrigin = it.positionInWindow() } else this)
        .drawWithCache {
            val outline = shape.createOutline(size, layoutDirection, this)
            val path = Path().apply { addOutline(outline) }
            val radii = when (outline) {
                is Outline.Rounded -> with(outline.roundRect) {
                    listOf(topLeftCornerRadius.x, topRightCornerRadius.x, bottomRightCornerRadius.x, bottomLeftCornerRadius.x)
                }
                else -> listOf(0f, 0f, 0f, 0f)
            }
            val bottomEdgeOnly = shape == RectangleShape
            // 多节点对角菲涅尔高光边：左上强晶体反光 → 中段透明过渡 → 右下内部焦散回光
            val fresnelRim = Brush.linearGradient(
                colorStops = arrayOf(
                    0.00f to Color.White.copy(alpha = if (dark) 0.50f else 0.92f),
                    0.22f to Color.White.copy(alpha = if (dark) 0.16f else 0.42f),
                    0.50f to Color.White.copy(alpha = if (dark) 0.04f else 0.10f),
                    0.78f to Color.White.copy(alpha = if (dark) 0.14f else 0.34f),
                    1.00f to Color.White.copy(alpha = if (dark) 0.32f else 0.68f),
                ),
                start = Offset.Zero,
                end = Offset(size.width, size.height),
            )
            // 顶部弯月面穹顶反光（液态玻璃标志性的湿润曲率高光）
            val meniscusSheen = Brush.verticalGradient(
                colorStops = arrayOf(
                    0.00f to Color.White.copy(alpha = if (dark) 0.13f else 0.34f),
                    0.28f to Color.White.copy(alpha = if (dark) 0.03f else 0.09f),
                    0.60f to Color.Transparent,
                    1.00f to Color.White.copy(alpha = if (dark) 0.04f else 0.12f),
                ),
                startY = 0f,
                endY = size.height.coerceAtLeast(1f),
            )
            val optics = resolveLiquidGlassOptics(material, dark)
            onDrawBehind {
                panel?.prepare(size, radii, density, dark, material, bottomEdgeOnly = bottomEdgeOnly)
                val sampled = panel?.hasEffect == true && panel.contentSize != Size.Zero
                val alpha = if (sampled) optics.sampledTintAlpha else optics.fallbackTintAlpha
                // tintScale is only for decorative indicators; never weaken text-bearing surfaces.
                val opacity = (alpha * tintScale.coerceIn(0.65f, 1f)).coerceIn(0f, 1f)
                clipPath(path) {
                    panel?.draw(this)
                    drawPath(path, surface.copy(alpha = opacity))
                    if (material != GlassMaterial.Content) {
                        if (bottomEdgeOnly) {
                            // 顶部悬栏底边曲面唇高光：清透折射底边 + 1dp 晶体反光唇线
                            drawLine(
                                brush = Brush.horizontalGradient(
                                    listOf(
                                        Color.White.copy(alpha = if (dark) 0.10f else 0.35f),
                                        Color.White.copy(alpha = if (dark) 0.32f else 0.78f),
                                        Color.White.copy(alpha = if (dark) 0.10f else 0.35f),
                                    ),
                                ),
                                start = Offset(0f, size.height - 0.75.dp.toPx()),
                                end = Offset(size.width, size.height - 0.75.dp.toPx()),
                                strokeWidth = 1.25.dp.toPx(),
                            )
                        } else {
                            drawPath(path, meniscusSheen)
                            drawPath(path, fresnelRim, style = Stroke(1.35.dp.toPx()))
                        }
                    } else if (!bottomEdgeOnly) {
                        // 内容卡片在液态玻璃模式下叠加克制的顶部晶体高光与细菲涅尔描边
                        drawPath(
                            path,
                            Brush.verticalGradient(
                                listOf(Color.White.copy(alpha = if (dark) 0.06f else 0.24f), Color.Transparent),
                                startY = 0f,
                                endY = (size.height * 0.38f).coerceAtLeast(1f),
                            ),
                        )
                        drawPath(path, fresnelRim, style = Stroke(0.9.dp.toPx()))
                    }
                }
            }
        }
}

/**
 * 为不直接采样主画布的独立液态胶囊/按钮/弹窗补齐 Apple 风格弯月面反光与多节点菲涅尔高光边。
 */
fun Modifier.liquidGlassSpecularOverlay(
    shape: Shape,
    dark: Boolean,
    rimWidth: Dp = 1.25.dp,
): Modifier = drawWithCache {
    val outline = shape.createOutline(size, layoutDirection, this)
    val path = Path().apply { addOutline(outline) }
    val fresnelRim = Brush.linearGradient(
        colorStops = arrayOf(
            0.00f to Color.White.copy(alpha = if (dark) 0.48f else 0.90f),
            0.25f to Color.White.copy(alpha = if (dark) 0.14f else 0.38f),
            0.52f to Color.White.copy(alpha = if (dark) 0.04f else 0.08f),
            0.80f to Color.White.copy(alpha = if (dark) 0.14f else 0.32f),
            1.00f to Color.White.copy(alpha = if (dark) 0.30f else 0.64f),
        ),
        start = Offset.Zero,
        end = Offset(size.width, size.height),
    )
    val meniscus = Brush.verticalGradient(
        colorStops = arrayOf(
            0.00f to Color.White.copy(alpha = if (dark) 0.14f else 0.36f),
            0.35f to Color.White.copy(alpha = if (dark) 0.02f else 0.06f),
            1.00f to Color.Transparent,
        ),
        startY = 0f,
        endY = size.height.coerceAtLeast(1f),
    )
    onDrawWithContent {
        drawContent()
        clipPath(path) {
            drawPath(path, meniscus)
            drawPath(path, fresnelRim, style = Stroke(rimWidth.toPx()))
        }
    }
}

@Composable
fun GlassFilterChip(selected: Boolean, onClick: () -> Unit, label: @Composable () -> Unit,
    modifier: Modifier = Modifier, enabled: Boolean = true, leadingIcon: (@Composable () -> Unit)? = null,
) {
    val scheme = MaterialTheme.colorScheme
    val dark = scheme.surface.luminance() < 0.3f
    if (!ThemeState.liquidGlass) {
        FilterChip(
            selected = selected,
            onClick = onClick,
            label = label,
            modifier = modifier,
            enabled = enabled,
            leadingIcon = leadingIcon,
            shape = RoundedCornerShape(16.dp),
            colors = FilterChipDefaults.filterChipColors(
                containerColor = scheme.surface,
                labelColor = scheme.onSurfaceVariant,
                iconColor = scheme.onSurfaceVariant,
                selectedContainerColor = scheme.primaryContainer,
                selectedLabelColor = scheme.onPrimaryContainer,
                selectedLeadingIconColor = scheme.onPrimaryContainer,
            ),
            border = FilterChipDefaults.filterChipBorder(
                enabled = enabled,
                selected = selected,
                borderColor = scheme.outlineVariant.copy(alpha = if (dark) 0.55f else 0.80f),
                selectedBorderColor = scheme.primary.copy(alpha = 0.38f),
                borderWidth = 0.75.dp,
                selectedBorderWidth = 1.dp,
            ),
        )
        return
    }
    val chipShape = RoundedCornerShape(18.dp)
    FilterChip(selected = selected, onClick = onClick, label = label,
        modifier = modifier.liquidGlassSpecularOverlay(chipShape, dark = dark, rimWidth = 1.dp),
        enabled = enabled, leadingIcon = leadingIcon, shape = chipShape,
        colors = FilterChipDefaults.filterChipColors(
            containerColor = scheme.surface.copy(alpha = if (dark) 0.56f else 0.64f),
            selectedContainerColor = scheme.primaryContainer.copy(alpha = if (dark) 0.80f else 0.86f),
            selectedLabelColor = scheme.onPrimaryContainer,
            selectedLeadingIconColor = scheme.onPrimaryContainer,
            labelColor = scheme.onSurfaceVariant,
        ),
        border = BorderStroke(0.75.dp, if (selected) scheme.primary.copy(alpha = 0.48f) else Color.White.copy(alpha = if (dark) 0.18f else 0.55f)),
    )
}

@Composable
fun GlassSurface(
    cornerRadius: Dp, modifier: Modifier = Modifier,
    shape: RoundedCornerShape = RoundedCornerShape(cornerRadius),
    fallbackColor: Color = MaterialTheme.colorScheme.surface,
    fallbackBorder: BorderStroke? = null, fallbackShadow: Dp = 0.dp,
    material: GlassMaterial = GlassMaterial.Content,
    content: @Composable () -> Unit,
) {
    val glass = ThemeState.liquidGlass
    val dark = MaterialTheme.colorScheme.surface.luminance() < 0.3f
    Surface(shape = shape, color = if (glass) Color.Transparent else fallbackColor,
        border = if (glass) null else fallbackBorder,
        shadowElevation = if (glass) 0.dp else fallbackShadow,
        modifier = modifier
            .then(
                if (glass && material != GlassMaterial.Content) {
                    Modifier.shadow(
                        elevation = if (dark) 8.dp else 10.dp,
                        shape = shape,
                        ambientColor = Color.Black.copy(alpha = if (dark) 0.45f else 0.16f),
                        spotColor = Color.Black.copy(alpha = if (dark) 0.55f else 0.18f),
                        clip = false,
                    )
                } else Modifier,
            )
            .liquidGlass(cornerRadius, shapeOverride = shape, material = material), content = content)
}

@Composable
fun GlassCard(
    modifier: Modifier = Modifier,
    border: BorderStroke? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val scheme = MaterialTheme.colorScheme
    val palette = ThemeState.palette
    val dark = scheme.surface.luminance() < 0.3f
    val glass = ThemeState.liquidGlass
    val shape = RoundedCornerShape(ThemeState.cardRadius(22f))
    val borderW = ThemeState.borderWidth(0.75f)
    val effectiveBorder = border ?: if (borderW.value <= 0f) {
        null
    } else {
        BorderStroke(
            width = borderW,
            color = palette.border ?: if (glass) {
                Color.White.copy(alpha = if (dark) 0.16f else 0.65f)
            } else {
                scheme.outlineVariant.copy(alpha = if (dark) 0.48f else 0.68f)
            },
        )
    }
    Card(
        modifier = if (glass) modifier.liquidGlassSpecularOverlay(shape, dark = dark, rimWidth = 1.dp) else modifier,
        shape = shape,
        colors = CardDefaults.cardColors(
            containerColor = if (glass) {
                scheme.surface.copy(alpha = if (dark) 0.78f else 0.88f)
            } else {
                scheme.surface
            },
        ),
        border = effectiveBorder,
        elevation = CardDefaults.cardElevation(
            defaultElevation = if (dark || glass) 0.dp else (1.5f * ThemeState.shadowScale()).dp,
        ),
        content = content,
    )
}
