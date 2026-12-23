package app.aniplayer.ui.screens.player

import android.app.Activity
import android.content.pm.ActivityInfo
import android.view.KeyEvent

/** 播放器硬件按键（Android TV 遥控器 / Pad 外接键盘）语义动作。 */
internal enum class PlayerKeyAction {
    TOGGLE_PLAY_PAUSE,
    SEEK_BACKWARD,
    SEEK_FORWARD,
    SHOW_CONTROLS,
    OPEN_EPISODES,
    OPEN_SETTINGS,
    TOGGLE_DANMAKU,
    NEXT_EPISODE,
    TOGGLE_FULLSCREEN,
    DISMISS_OVERLAY_OR_SHEET,
    LOCK_HINT,
    NONE,
}

/**
 * 纯函数按键路由器（面向 Android TV 遥控器与平板蓝牙键盘，便于 JVM 单测锁定全部按键行为）：
 * - 侧边抽屉展开时：方向键与确认键留给抽屉内控件导航，仅 ESC 负责关闭抽屉。
 * - 锁屏态：屏蔽进度与切集快捷键，仅触发解锁提示。
 * - 控制栏隐藏态（沉浸观影）：←/→ 立即快退/快进 10 秒，OK 键播放/暂停，↓ 一键选集，↑ 呼出控制栏。
 * - 控制栏显示态：方向键留给控制栏按钮焦点移动；专用媒体键与字母快捷键（Space/M/E/D/N/F）始终有效。
 */
internal fun resolvePlayerKeyAction(
    keyCode: Int,
    hasOpenSheet: Boolean,
    controlsVisible: Boolean,
    isScreenLocked: Boolean,
): PlayerKeyAction {
    if (hasOpenSheet) {
        return when (keyCode) {
            KeyEvent.KEYCODE_ESCAPE -> PlayerKeyAction.DISMISS_OVERLAY_OR_SHEET
            else -> PlayerKeyAction.NONE
        }
    }
    if (isScreenLocked) {
        return when (keyCode) {
            KeyEvent.KEYCODE_DPAD_CENTER,
            KeyEvent.KEYCODE_ENTER,
            KeyEvent.KEYCODE_DPAD_UP,
            KeyEvent.KEYCODE_DPAD_DOWN,
            KeyEvent.KEYCODE_DPAD_LEFT,
            KeyEvent.KEYCODE_DPAD_RIGHT,
            -> PlayerKeyAction.LOCK_HINT
            else -> PlayerKeyAction.NONE
        }
    }
    return when (keyCode) {
        KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE,
        KeyEvent.KEYCODE_MEDIA_PLAY,
        KeyEvent.KEYCODE_MEDIA_PAUSE,
        KeyEvent.KEYCODE_SPACE,
        -> PlayerKeyAction.TOGGLE_PLAY_PAUSE

        KeyEvent.KEYCODE_MEDIA_REWIND -> PlayerKeyAction.SEEK_BACKWARD
        KeyEvent.KEYCODE_MEDIA_FAST_FORWARD -> PlayerKeyAction.SEEK_FORWARD
        KeyEvent.KEYCODE_MEDIA_NEXT,
        KeyEvent.KEYCODE_N,
        -> PlayerKeyAction.NEXT_EPISODE

        KeyEvent.KEYCODE_MENU,
        KeyEvent.KEYCODE_INFO,
        KeyEvent.KEYCODE_M,
        KeyEvent.KEYCODE_S,
        -> PlayerKeyAction.OPEN_SETTINGS

        KeyEvent.KEYCODE_E -> PlayerKeyAction.OPEN_EPISODES
        KeyEvent.KEYCODE_D -> PlayerKeyAction.TOGGLE_DANMAKU
        KeyEvent.KEYCODE_F -> PlayerKeyAction.TOGGLE_FULLSCREEN

        KeyEvent.KEYCODE_DPAD_CENTER,
        KeyEvent.KEYCODE_ENTER,
        KeyEvent.KEYCODE_NUMPAD_ENTER,
        -> if (!controlsVisible) PlayerKeyAction.TOGGLE_PLAY_PAUSE else PlayerKeyAction.NONE

        KeyEvent.KEYCODE_DPAD_LEFT -> if (!controlsVisible) PlayerKeyAction.SEEK_BACKWARD else PlayerKeyAction.NONE
        KeyEvent.KEYCODE_DPAD_RIGHT -> if (!controlsVisible) PlayerKeyAction.SEEK_FORWARD else PlayerKeyAction.NONE
        KeyEvent.KEYCODE_DPAD_DOWN -> if (!controlsVisible) PlayerKeyAction.OPEN_EPISODES else PlayerKeyAction.NONE
        KeyEvent.KEYCODE_DPAD_UP -> if (!controlsVisible) PlayerKeyAction.SHOW_CONTROLS else PlayerKeyAction.NONE

        KeyEvent.KEYCODE_ESCAPE -> if (controlsVisible) PlayerKeyAction.DISMISS_OVERLAY_OR_SHEET else PlayerKeyAction.NONE
        else -> PlayerKeyAction.NONE
    }
}

/** 退出播放或释放页面时恢复方向：手机回到竖屏，Pad 与 TV 保持系统自适应（绝不强切竖屏）。 */
internal fun restorePostPlayerOrientation(activity: Activity?, allowPortraitLock: Boolean) {
    activity?.requestedOrientation = if (allowPortraitLock) {
        ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
    } else {
        ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
    }
}
