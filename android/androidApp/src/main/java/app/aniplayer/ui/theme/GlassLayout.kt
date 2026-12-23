package app.aniplayer.ui.theme

import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.spring
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import app.aniplayer.ui.components.pageAtmosphericBackdrop

val LocalGlassBottom = compositionLocalOf { 0.dp }

/** Keep controls clear of physical cutouts even when fullscreen hides status insets. */
@Composable
fun Modifier.topContentInsets(): Modifier = windowInsetsPadding(
    WindowInsets.statusBars.union(WindowInsets.displayCutout)
        .only(WindowInsetsSides.Top + WindowInsetsSides.Horizontal),
)

/**
 * 播放器控制层顶行的内边距：只避让物理挖孔，不再叠加状态栏高度——
 * 竖屏播放页外层容器已做 statusBarsPadding（状态栏区域为主题纯色填充），
 * 再叠一层会把控制行推得过低；横屏全屏状态栏隐藏时两写法等价。
 */
@Composable
fun Modifier.cutoutTopInsets(): Modifier = windowInsetsPadding(
    WindowInsets.displayCutout.only(WindowInsetsSides.Top + WindowInsetsSides.Horizontal),
)

/** Only the content is recorded. Header/footer see that source, never themselves. */
@Composable
fun GlassPage(
    modifier: Modifier = Modifier,
    header: @Composable ColumnScope.() -> Unit,
    footer: (@Composable ColumnScope.() -> Unit)? = null,
    content: @Composable BoxScope.() -> Unit,
) {
    val source = rememberGlassSource()
    val glass = ThemeState.liquidGlass
    val adaptive = LocalAdaptiveLayout.current
    // 按屏幕分辨率动态控制内容最大宽度：手机保持 720dp，Pad 放宽至 1440dp，TV 全幅铺满（由页面安全边距留白）。
    fun Modifier.pageWidthCap(): Modifier =
        if (adaptive.pageMaxWidth != Dp.Unspecified) this.widthIn(max = adaptive.pageMaxWidth) else this
    if (!glass) {
        CompositionLocalProvider(LocalGlassTop provides 0.dp, LocalGlassBottom provides 0.dp, LocalGlassSource provides null) {
            Column(modifier.fillMaxSize().pageAtmosphericBackdrop(), horizontalAlignment = Alignment.CenterHorizontally) {
                Column(Modifier.pageWidthCap().fillMaxWidth().topContentInsets()) { header() }
                Box(Modifier.weight(1f).pageWidthCap().fillMaxWidth(), content = content)
                footer?.invoke(this)
            }
        }
        return
    }
    var headerHeight by remember { mutableIntStateOf(0) }
    var footerHeight by remember { mutableIntStateOf(0) }
    val density = LocalDensity.current
    Box(modifier.fillMaxSize().pageAtmosphericBackdrop()) {
        CompositionLocalProvider(
            LocalGlassTop provides with(density) { headerHeight.toDp() },
            LocalGlassBottom provides with(density) { footerHeight.toDp() },
            LocalGlassSource provides null,
        ) {
            Box(modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Box(Modifier.fillMaxWidth().pageWidthCap().recordGlassSource(source), content = content)
            }
        }
        CompositionLocalProvider(LocalGlassSource provides source) {
            Column(Modifier.align(Alignment.TopCenter).pageWidthCap().fillMaxWidth()
                .onSizeChanged { headerHeight = it.height }
                .liquidGlass(0.dp, shapeOverride = RectangleShape)
                // Measure the protected header, but paint the backdrop right up to the edge.
                // Child top bars consume only the remaining inset.
                .topContentInsets(), content = header)
            if (footer != null) {
                Column(Modifier.align(Alignment.BottomCenter).pageWidthCap().fillMaxWidth()
                    .onSizeChanged { footerHeight = it.height }, content = footer)
            }
        }
    }
}

@Composable
fun GlassDock(selectedIndex: Int, itemCount: Int, modifier: Modifier = Modifier,
    content: @Composable RowScope.() -> Unit,
) {
    val shape = RoundedCornerShape(34.dp)
    val scheme = MaterialTheme.colorScheme
    val dark = scheme.surface.luminance() < 0.3f
    // 平板等宽屏设备上 Dock 不拉满全宽: 居中限宽, 触控目标尺寸不变。
    BoxWithConstraints(modifier.fillMaxWidth().height(68.dp), contentAlignment = Alignment.Center) {
        val dockMaxWidth = minOf(maxWidth, 560.dp)
        Box(
            Modifier
                .width(dockMaxWidth)
                .fillMaxHeight()
                .shadow(
                    elevation = if (dark) 12.dp else 14.dp,
                    shape = shape,
                    ambientColor = Color.Black.copy(alpha = if (dark) 0.55f else 0.20f),
                    spotColor = Color.Black.copy(alpha = if (dark) 0.65f else 0.24f),
                    clip = false,
                )
                .liquidGlass(34.dp, shapeOverride = shape, material = GlassMaterial.Clear),
        ) {
            val itemWidth = dockMaxWidth / itemCount
            // iOS 26 液态弹簧滑块：略带弹性阻尼的透明透镜胶囊（而非不透明白块）
            val indicatorX by animateDpAsState(
                targetValue = itemWidth * selectedIndex,
                animationSpec = spring(dampingRatio = 0.72f, stiffness = 460f),
                label = "dockSelection",
            )
            val density = LocalDensity.current
            val pillShape = RoundedCornerShape(26.dp)
            Box(
                Modifier
                    .graphicsLayer { translationX = with(density) { indicatorX.toPx() } }
                    .width(itemWidth)
                    .fillMaxHeight()
                    .padding(horizontal = 5.dp, vertical = 5.dp)
                    .shadow(
                        elevation = if (dark) 4.dp else 5.dp,
                        shape = pillShape,
                        ambientColor = scheme.primary.copy(alpha = if (dark) 0.28f else 0.16f),
                        spotColor = Color.Black.copy(alpha = if (dark) 0.35f else 0.12f),
                        clip = false,
                    )
                    .background(
                        if (dark) scheme.primary.copy(alpha = 0.24f) else Color.White.copy(alpha = 0.52f),
                        pillShape,
                    )
                    .liquidGlassSpecularOverlay(pillShape, dark = dark, rimWidth = 1.25.dp),
            )
            Row(Modifier.fillMaxSize(), verticalAlignment = Alignment.CenterVertically, content = content)
        }
    }
}
