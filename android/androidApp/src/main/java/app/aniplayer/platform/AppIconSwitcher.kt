package app.aniplayer.platform

import android.content.ComponentName
import android.content.Context
import android.content.pm.PackageManager
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import kotlin.math.abs

/**
 * 启动图标随主题色切换：Manifest 里有 12 个 activity-alias（每主题色一枚 logo, 资源
 * mipmap-xxxhdpi/ic_launcher_<key>.png, blue=默认 ic_launcher.png），同一时刻只启用一枚。
 * 切换=PackageManager 改 alias 启用态（DONT_KILL_APP, 桌面自行刷新图标）；偏好里记录
 * 当前 key, 启动时幂等自愈（manifest 默认启用 IconBlue）。
 * 小寻定制主题没有专属图标 → [nearestKeyFor] 按主色色相选最近的内置变体（低饱和=石墨）。
 */
object AppIconSwitcher {
    private const val PREFS = "launcher_icon"
    private const val KEY = "icon_key"
    private const val KEY_DESIRED = "icon_desired"

    /**
     * alias 启用态切换串行执行：连续快速切主题时保证最终状态一致；同时把
     * PackageManager binder 调用移出主线程（部分 ROM 对 LAUNCHER alias 变更
     * 即便带 DONT_KILL_APP 也可能杀进程/重启应用, 调用越少越快越安全）。
     */
    private val switchExecutor = java.util.concurrent.Executors.newSingleThreadExecutor()

    /** 各主题色 logo 的主色相/饱和度（采样自设计稿 64px 预览, 与图标资源一一对应）。 */
    private val VARIANTS = linkedMapOf(
        "blue" to (204f to 0.50f), "pink" to (340f to 0.38f), "mint" to (164f to 0.43f),
        "orange" to (28f to 0.51f), "violet" to (254f to 0.36f), "rose" to (4f to 0.43f),
        "cyan" to (185f to 0.48f), "amber" to (42f to 0.53f), "indigo" to (234f to 0.39f),
        "olive" to (75f to 0.38f), "slate" to (204f to 0.12f), "lime" to (79f to 0.45f),
    )

    fun currentKey(context: Context): String =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY, "blue") ?: "blue"

    /**
     * 记录期望的图标 key：只写偏好, 绝不在应用运行于前台时触碰 LAUNCHER
     * alias —— 实测部分 ROM（HyperOS 等）对运行中的包改 LAUNCHER alias 会
     * 无视 DONT_KILL_APP 直接杀进程, 表现为「切主题闪退」（2026-09-30 与
     * 2026-10-03 两次用户报告同因; 1.12.1 把 12 连设收敛为 2 连设, 但只要
     * alias 真的翻转, 这类 ROM 仍会杀）。真正的 alias 翻转统一推迟到应用
     * 退后台时由 [applyPending] 执行, 即便被 ROM 杀掉也对用户不可见。
     */
    fun request(context: Context, key: String) {
        val target = if (VARIANTS.containsKey(key)) key else "blue"
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString(KEY_DESIRED, target)
            .apply()
    }

    /** 退后台时执行推迟的 alias 翻转（幂等、串行、失败保留 pending 下次再试）。 */
    fun applyPending(context: Context) {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val target = prefs.getString(KEY_DESIRED, null) ?: return
        val pm = context.packageManager
        // alias 的类名前缀跟随 manifest namespace（无 applicationId 后缀）,
        // 从当前生效的 LAUNCHER 组件运行时解析, 避免硬编码。
        val launchComponent = pm.getLaunchIntentForPackage(context.packageName)?.component
        val prefix = launchComponent?.className?.substringBeforeLast('.')
        if (prefix == null) {
            println("[IconSwitch] no launcher component, keep pending key=$target")
            return
        }
        val targetComponent = ComponentName(context.packageName, "$prefix.Icon${target.replaceFirstChar { it.uppercase() }}")
        // 不能用 getComponentEnabledSetting 判断（未动过的 alias 返回 DEFAULT,
        // 而 manifest 里 enabled=false 的真身要到解析时才生效）——直接对比当前
        // 桌面实际解析到的 LAUNCHER 组件是否就是目标 alias。
        if (launchComponent == targetComponent) {
            if (currentKey(context) != target) {
                prefs.edit().putString(KEY, target).apply()
            }
            return
        }
        println("[IconSwitch] pending switch ${launchComponent?.className?.substringAfterLast('.')} -> ${targetComponent.className.substringAfterLast('.')} (backgrounded)")
        val appContext = context.applicationContext
        val pkg = context.packageName
        switchExecutor.execute {
            // 只对「运行时生效状态 != 目标」的 alias 调 setComponentEnabledSetting
            // （DEFAULT 按 Manifest 语义折算：IconBlue 默认启用, 其余默认禁用）——
            // 全量 12 连设会放大部分 ROM 杀进程/重启应用的概率, 表现为切主题"闪退"。
            VARIANTS.keys.forEach { candidate ->
                val component = ComponentName(pkg, "$prefix.Icon${candidate.replaceFirstChar { it.uppercase() }}")
                val desired = if (candidate == target) PackageManager.COMPONENT_ENABLED_STATE_ENABLED
                else PackageManager.COMPONENT_ENABLED_STATE_DISABLED
                val current = runCatching { pm.getComponentEnabledSetting(component) }
                    .getOrDefault(PackageManager.COMPONENT_ENABLED_STATE_DEFAULT)
                val effective = if (current == PackageManager.COMPONENT_ENABLED_STATE_DEFAULT) {
                    if (candidate == "blue") PackageManager.COMPONENT_ENABLED_STATE_ENABLED
                    else PackageManager.COMPONENT_ENABLED_STATE_DISABLED
                } else current
                if (effective != desired) {
                    runCatching {
                        pm.setComponentEnabledSetting(component, desired, PackageManager.DONT_KILL_APP)
                    }.onFailure { println("[IconSwitch] setComponent failed $candidate: $it") }
                }
            }
            appContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString(KEY, target).apply()
        }
    }

    /** 小寻定制主题：按主色的色相+饱和度挑最近的内置 logo（近灰 → 石墨）。 */
    fun nearestKeyFor(primary: Color): String {
        val hsv = FloatArray(3)
        android.graphics.Color.colorToHSV(primary.toArgb(), hsv)
        if (hsv[1] < 0.12f) return "slate"
        // 色相差为主 + 饱和度差加权（0.1 饱和差 ≈ 9° 色相差）:
        // 石墨(204°,0.12) 这类低饱和变体才能赢过同色相的高饱和蓝。
        var best = "blue"
        var bestDistance = Float.MAX_VALUE
        VARIANTS.forEach { (key, hueSat) ->
            val hueDistance = abs(((hueSat.first - hsv[0] + 540f) % 360f) - 180f)
            val distance = hueDistance + abs(hueSat.second - hsv[1]) * 90f
            if (distance < bestDistance) {
                bestDistance = distance
                best = key
            }
        }
        return best
    }
}
