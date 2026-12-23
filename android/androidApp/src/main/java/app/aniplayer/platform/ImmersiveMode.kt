package app.aniplayer.platform

import android.app.Activity
import android.view.View
import android.view.Window
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import java.lang.ref.WeakReference

internal fun shouldUseLightStatusBars(isDarkTheme: Boolean, playerActive: Boolean): Boolean =
    !isDarkTheme && !playerActive

/** 透明状态栏融入页面；仅横屏播放器隐藏，底部导航仍由播放模式管理。 */
object AppSystemBars {
    private var darkTheme = false

    fun apply(window: Window, view: View, isDarkTheme: Boolean? = null) {
        if (isDarkTheme != null) darkTheme = isDarkTheme
        androidx.core.view.WindowCompat.setDecorFitsSystemWindows(window, false)
        // Android 15+ 强制透明状态栏；较早系统显式采用同一背景穿透策略。
        if (android.os.Build.VERSION.SDK_INT < 35) {
            @Suppress("DEPRECATION")
            window.statusBarColor = android.graphics.Color.TRANSPARENT
        }
        val controller = WindowInsetsControllerCompat(window, view)
        controller.systemBarsBehavior =
            WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        // 普通页面跟随主题背景（浅色主题深色图标、深色主题浅色图标）；
        // 播放页顶部状态栏区域为纯黑色（竖屏纯黑衬底 / 横屏全屏黑色视频），
        // 统一保持浅色（白色）状态栏图标以保证可读性。
        controller.isAppearanceLightStatusBars =
            shouldUseLightStatusBars(darkTheme, PlayerImmersive.active)
        if (PlayerImmersive.fullscreen) controller.hide(WindowInsetsCompat.Type.statusBars())
        else controller.show(WindowInsetsCompat.Type.statusBars())
    }
}

/**
 * 播放器沉浸模式（HyperOS 4 / Android 16 适配）。
 *
 * 研究结论（2026-09）：
 * - HyperOS 4.0 Beta 基于 Android 16/17，targetSdk 36 强制 edge-to-edge，opt-out 已废弃，
 *   状态栏背景色等旧 API 全部失效——唯一正确路径是 WindowInsetsController。
 * - 小米超级岛（Status Island）是系统层悬浮胶囊，应用 hide 状态栏后它仍会浮现，应用不可也无需干预；
 *   播放器顶部的渐变压暗保证其下控件可读。
 * - 部分 ROM（含 HyperOS）在窗口失焦（对话框/切后台/通知）后会恢复系统栏，
 *   因此 onWindowFocusChanged(hasFocus) 时需要重申隐藏。
 *
 * 竖屏播放保留透明状态栏与手势条；横屏全屏隐藏状态栏和导航条。
 * 隐藏的系统栏以「滑动临时显示」方式工作：用户从边缘滑动时短暂浮现并自动收起。
 */
object PlayerImmersive {
    @Volatile
    var active: Boolean = false
        private set

    private var windowRef: WeakReference<Window>? = null
    private var viewRef: WeakReference<View>? = null
    private var hideNavigation = false
    val fullscreen: Boolean get() = active && hideNavigation

    fun enter(activity: Activity, view: View, hideNavigationBars: Boolean) {
        windowRef = WeakReference(activity.window)
        viewRef = WeakReference(view)
        hideNavigation = hideNavigationBars
        active = true
        hide()
    }

    fun exit(activity: Activity, view: View) {
        active = false
        val controller = WindowInsetsControllerCompat(activity.window, view)
        controller.show(WindowInsetsCompat.Type.navigationBars())
        AppSystemBars.apply(activity.window, view)
    }

    /** 窗口重新获得焦点（HyperOS/部分 ROM 会恢复系统栏）或旋转后重申。 */
    fun reapply() {
        if (!active) return
        hide()
    }

    private fun hide() {
        val window = windowRef?.get() ?: return
        val view = viewRef?.get() ?: return
        val controller = WindowInsetsControllerCompat(window, view)
        AppSystemBars.apply(window, view)
        if (hideNavigation) {
            controller.hide(WindowInsetsCompat.Type.navigationBars())
        } else {
            controller.show(WindowInsetsCompat.Type.navigationBars())
        }
    }
}
