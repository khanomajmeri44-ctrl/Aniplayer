package app.aniplayer.ui

import android.view.KeyEvent
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import app.aniplayer.ui.screens.player.PlayerKeyAction
import app.aniplayer.ui.screens.player.resolvePlayerKeyAction
import app.aniplayer.ui.theme.DeviceFormFactor
import app.aniplayer.ui.theme.LayoutModePreference
import app.aniplayer.ui.theme.resolveAdaptiveLayoutSpec
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 按屏幕分辨率自动切换手机 / 平板 Pad / 电视 TV 形态与 TV 遥控器按键路由单测。 */
class AdaptiveLayoutAndTvKeysTest {

    @Test
    fun phoneResolutionsStayInPhoneMode() {
        val narrow = resolveAdaptiveLayoutSpec(widthDp = 360, heightDp = 800)
        assertEquals(DeviceFormFactor.PHONE, narrow.formFactor)
        assertFalse(narrow.useNavigationRail)
        assertEquals(2, narrow.posterGridColumns)
        assertTrue(narrow.allowPortraitLock)
        assertFalse(narrow.twoPaneDetail)

        // 手机横屏（短边 360 < 480）不得误判为 Pad 或 TV
        val landscapePhone = resolveAdaptiveLayoutSpec(widthDp = 844, heightDp = 390)
        assertEquals(DeviceFormFactor.PHONE, landscapePhone.formFactor)
        assertFalse(landscapePhone.useNavigationRail)
        assertTrue(landscapePhone.allowPortraitLock)
    }

    @Test
    fun padResolutionsSwitchToPadMode() {
        val portraitPad = resolveAdaptiveLayoutSpec(widthDp = 800, heightDp = 1280)
        assertEquals(DeviceFormFactor.PAD, portraitPad.formFactor)
        assertTrue(portraitPad.useNavigationRail)
        assertFalse(portraitPad.expandedSidebar)
        assertEquals(84.dp, portraitPad.navigationRailWidth)
        assertFalse(portraitPad.allowPortraitLock)
        assertTrue(portraitPad.twoPaneDetail)
        assertEquals(3, portraitPad.posterGridColumns)

        // 11 寸横屏平板（2560x1600 @ xhdpi = 1280x800dp，16:10 比例）
        val landscapePad = resolveAdaptiveLayoutSpec(widthDp = 1280, heightDp = 800)
        assertEquals(DeviceFormFactor.PAD, landscapePad.formFactor)
        assertTrue(landscapePad.useNavigationRail)
        assertTrue(landscapePad.expandedSidebar)
        assertEquals(196.dp, landscapePad.navigationRailWidth)
        assertEquals(5, landscapePad.posterGridColumns)
        assertTrue(landscapePad.twoPaneDetail)
        assertTrue(landscapePad.twoPaneTasks)
        assertTrue(landscapePad.twoPaneAccount)
        assertTrue(landscapePad.twoPaneLogin)
        assertFalse(landscapePad.allowPortraitLock)
        assertFalse(landscapePad.playerDefaultFullscreen)
    }

    @Test
    fun tvResolutionsAndHardwareSwitchToTvMode() {
        // 标准 1080p Android TV / 国产电视盒（1920x1080 @ xhdpi = 960x540dp，16:9）
        val tv1080p = resolveAdaptiveLayoutSpec(widthDp = 960, heightDp = 540)
        assertEquals(DeviceFormFactor.TV, tv1080p.formFactor)
        assertTrue(tv1080p.useNavigationRail)
        assertTrue(tv1080p.expandedSidebar)
        assertEquals(212.dp, tv1080p.navigationRailWidth)
        assertEquals(Dp.Unspecified, tv1080p.pageMaxWidth)
        assertEquals(32.dp, tv1080p.pageHorizontalPadding)
        assertTrue(tv1080p.playerDefaultFullscreen)
        assertTrue(tv1080p.focusFirst)
        assertFalse(tv1080p.allowPortraitLock)
        assertTrue(tv1080p.twoPaneLogin)

        // 4K / 高分大屏 TV（1920x1080dp）
        val tv4k = resolveAdaptiveLayoutSpec(widthDp = 1920, heightDp = 1080)
        assertEquals(DeviceFormFactor.TV, tv4k.formFactor)
        assertEquals(6, tv4k.posterGridColumns)

        // 硬件声明为 TV（即使比例偏方正也走 TV 模式）
        val hwTv = resolveAdaptiveLayoutSpec(widthDp = 720, heightDp = 540, isTelevisionDevice = true)
        assertEquals(DeviceFormFactor.TV, hwTv.formFactor)
    }

    @Test
    fun manualOverrideTakesPrecedence() {
        val forcedTv = resolveAdaptiveLayoutSpec(
            widthDp = 412,
            heightDp = 915,
            overrideMode = LayoutModePreference.TV,
        )
        assertEquals(DeviceFormFactor.TV, forcedTv.formFactor)
        assertTrue(forcedTv.useNavigationRail)
        assertTrue(forcedTv.playerDefaultFullscreen)

        val forcedPhone = resolveAdaptiveLayoutSpec(
            widthDp = 1280,
            heightDp = 800,
            overrideMode = LayoutModePreference.PHONE,
        )
        assertEquals(DeviceFormFactor.PHONE, forcedPhone.formFactor)
        assertFalse(forcedPhone.useNavigationRail)
    }

    @Test
    fun playerRemoteKeysWhenImmersiveVsOverlayVisible() {
        // 沉浸态：方向键与确认键直达快进/快退/暂停/选集/呼出控制栏
        assertEquals(
            PlayerKeyAction.SEEK_BACKWARD,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_DPAD_LEFT, hasOpenSheet = false, controlsVisible = false, isScreenLocked = false),
        )
        assertEquals(
            PlayerKeyAction.SEEK_FORWARD,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_DPAD_RIGHT, hasOpenSheet = false, controlsVisible = false, isScreenLocked = false),
        )
        assertEquals(
            PlayerKeyAction.TOGGLE_PLAY_PAUSE,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_DPAD_CENTER, hasOpenSheet = false, controlsVisible = false, isScreenLocked = false),
        )
        assertEquals(
            PlayerKeyAction.OPEN_EPISODES,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_DPAD_DOWN, hasOpenSheet = false, controlsVisible = false, isScreenLocked = false),
        )
        assertEquals(
            PlayerKeyAction.SHOW_CONTROLS,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_DPAD_UP, hasOpenSheet = false, controlsVisible = false, isScreenLocked = false),
        )
        assertEquals(
            PlayerKeyAction.OPEN_SETTINGS,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_MENU, hasOpenSheet = false, controlsVisible = false, isScreenLocked = false),
        )
        assertEquals(
            PlayerKeyAction.TOGGLE_DANMAKU,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_D, hasOpenSheet = false, controlsVisible = false, isScreenLocked = false),
        )
        assertEquals(
            PlayerKeyAction.NEXT_EPISODE,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_N, hasOpenSheet = false, controlsVisible = false, isScreenLocked = false),
        )

        // 控制栏已显示时：方向键交还给按钮焦点遍历；专用媒体键与 ESC 仍生效
        assertEquals(
            PlayerKeyAction.NONE,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_DPAD_LEFT, hasOpenSheet = false, controlsVisible = true, isScreenLocked = false),
        )
        assertEquals(
            PlayerKeyAction.SEEK_FORWARD,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_MEDIA_FAST_FORWARD, hasOpenSheet = false, controlsVisible = true, isScreenLocked = false),
        )
        assertEquals(
            PlayerKeyAction.DISMISS_OVERLAY_OR_SHEET,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_ESCAPE, hasOpenSheet = false, controlsVisible = true, isScreenLocked = false),
        )

        // 侧边抽屉打开时：仅 ESC 关抽屉，方向键留给列表
        assertEquals(
            PlayerKeyAction.NONE,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_DPAD_DOWN, hasOpenSheet = true, controlsVisible = true, isScreenLocked = false),
        )
        assertEquals(
            PlayerKeyAction.DISMISS_OVERLAY_OR_SHEET,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_ESCAPE, hasOpenSheet = true, controlsVisible = true, isScreenLocked = false),
        )

        // 锁屏态：拦截方向键并触发锁屏提示
        assertEquals(
            PlayerKeyAction.LOCK_HINT,
            resolvePlayerKeyAction(KeyEvent.KEYCODE_DPAD_RIGHT, hasOpenSheet = false, controlsVisible = false, isScreenLocked = true),
        )
    }
}
