package app.aniplayer.ui.theme

import android.os.Build
import android.view.View
import android.view.WindowManager
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import java.util.function.Consumer

/** Runs inside the dialog's composition, never changes the Activity window. */
@Composable
private fun GlassWindowEffect(onBlurChanged: (Boolean) -> Unit) {
    val view = LocalView.current
    val enabled = ThemeState.liquidGlass
    // 光学液态玻璃窗口景深：低半径清透光学感（8dp），避免 18dp 灰蒙蒙毛玻璃
    val radius = with(LocalDensity.current) { 8.dp.roundToPx() }
    val notify by rememberUpdatedState(onBlurChanged)
    DisposableEffect(view, enabled, radius) {
        var parent: android.view.ViewParent? = view.parent
        var provider: DialogWindowProvider? = view as? DialogWindowProvider
        while (provider == null && parent != null) {
            provider = parent as? DialogWindowProvider
            parent = parent.parent
        }
        val window = provider?.window
        if (!enabled || Build.VERSION.SDK_INT < 31 || window == null) {
            notify(false)
            onDispose { }
        } else {
            val manager = view.context.getSystemService(WindowManager::class.java)
            val hadBlurFlag = window.attributes.flags and WindowManager.LayoutParams.FLAG_BLUR_BEHIND != 0
            val previousRadius = window.attributes.blurBehindRadius
            val listener = Consumer<Boolean> { available ->
                if (available) {
                    window.addFlags(WindowManager.LayoutParams.FLAG_BLUR_BEHIND)
                    window.attributes = window.attributes.apply { blurBehindRadius = radius }
                } else {
                    if (!hadBlurFlag) window.clearFlags(WindowManager.LayoutParams.FLAG_BLUR_BEHIND)
                    window.attributes = window.attributes.apply { blurBehindRadius = previousRadius }
                }
                notify(available)
            }
            manager.addCrossWindowBlurEnabledListener(view.context.mainExecutor, listener)
            listener.accept(manager.isCrossWindowBlurEnabled)
            onDispose {
                manager.removeCrossWindowBlurEnabledListener(listener)
                if (!hadBlurFlag) window.clearFlags(WindowManager.LayoutParams.FLAG_BLUR_BEHIND)
                window.attributes = window.attributes.apply { blurBehindRadius = previousRadius }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun GlassModalBottomSheet(
    onDismissRequest: () -> Unit,
    modifier: Modifier = Modifier,
    sheetState: SheetState = rememberModalBottomSheetState(),
    shape: Shape = RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp),
    containerColor: Color = MaterialTheme.colorScheme.surfaceContainerLow,
    contentColor: Color = contentColorFor(containerColor),
    tonalElevation: Dp = 0.dp,
    scrimColor: Color = BottomSheetDefaults.ScrimColor,
    dragHandle: (@Composable () -> Unit)? = { BottomSheetDefaults.DragHandle() },
    content: @Composable ColumnScope.() -> Unit,
) {
    var windowBlur by remember { mutableStateOf(false) }
    val glass = ThemeState.liquidGlass
    val base = if (containerColor.alpha == 0f) MaterialTheme.colorScheme.surface else containerColor
    val dark = base.luminance() < 0.3f
    val foreground = if (base.luminance() < 0.2f) Color(0xFFE4E9ED) else contentColor
    ModalBottomSheet(
        onDismissRequest = onDismissRequest,
        modifier = if (glass) modifier.liquidGlassSpecularOverlay(shape, dark = dark, rimWidth = 1.4.dp) else modifier,
        sheetState = sheetState,
        shape = shape,
        containerColor = if (glass) base.copy(alpha = if (windowBlur) 0.72f else 0.90f) else base,
        contentColor = foreground,
        tonalElevation = tonalElevation,
        scrimColor = scrimColor,
        dragHandle = dragHandle,
    ) {
        GlassWindowEffect { windowBlur = it }
        CompositionLocalProvider(LocalGlassSource provides null, LocalGlassTop provides 0.dp, LocalGlassBottom provides 0.dp) {
            content()
        }
    }
}

@Composable
fun GlassAlertDialog(
    onDismissRequest: () -> Unit,
    confirmButton: @Composable () -> Unit,
    modifier: Modifier = Modifier,
    dismissButton: (@Composable () -> Unit)? = null,
    icon: (@Composable () -> Unit)? = null,
    title: (@Composable () -> Unit)? = null,
    text: (@Composable () -> Unit)? = null,
    shape: Shape = RoundedCornerShape(28.dp),
    containerColor: Color = AlertDialogDefaults.containerColor,
    tonalElevation: Dp = 0.dp,
    properties: DialogProperties = DialogProperties(),
) {
    var windowBlur by remember { mutableStateOf(false) }
    val glass = ThemeState.liquidGlass
    val base = if (containerColor.alpha == 0f) MaterialTheme.colorScheme.surface else containerColor
    val dark = base.luminance() < 0.3f
    AlertDialog(
        onDismissRequest = onDismissRequest,
        confirmButton = { GlassWindowEffect { windowBlur = it }; confirmButton() },
        dismissButton = dismissButton,
        modifier = if (glass) modifier.liquidGlassSpecularOverlay(shape, dark = dark, rimWidth = 1.4.dp) else modifier,
        icon = icon,
        title = title,
        text = text,
        shape = shape,
        containerColor = if (glass) base.copy(alpha = if (windowBlur) 0.74f else 0.92f) else base,
        titleContentColor = if (base.luminance() < 0.2f) Color(0xFFE4E9ED) else MaterialTheme.colorScheme.onSurface,
        textContentColor = if (base.luminance() < 0.2f) Color(0xFFC1CDD6) else MaterialTheme.colorScheme.onSurfaceVariant,
        tonalElevation = tonalElevation,
        properties = properties,
    )
}
