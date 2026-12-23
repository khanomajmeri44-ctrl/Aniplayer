package app.aniplayer.platform

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings

/**
 * 国产 ROM（MIUI/HyperOS、OriginOS/Funtouch、ColorOS 等）的自启动/电池白名单
 * 设置页入口。组件名随 ROM 版本漂移，逐个候选尝试、失败回落应用详情页——
 * 详情页所有 ROM 都有，用户从那里也能进权限管理。
 */
object RomAutostart {
    private val candidates: List<Pair<String, String>> = listOf(
        // MIUI / HyperOS: 安全中心自启动管理
        "com.miui.securitycenter" to "com.miui.permissongroup.PermissionGroupActivity",
        "com.miui.securitycenter" to "com.miui.powerkeeper.ui.HiddenAdsConfigActivity",
        // OriginOS / Funtouch (vivo): 后台弹出/自启动
        "com.vivo.permissionmanager" to "com.vivo.permissionmanager.activity.BgStartUpManagerActivity",
        "com.iqoo.secure" to "com.iqoo.secure.ui.phoneoptimize.BgStartUpManager",
        "com.iqoo.secure" to "com.iqoo.secure.safeguard.PurviewTabActivity",
        // ColorOS (OPPO/OnePlus/realme): 自启动应用列表
        "com.coloros.safecenter" to "com.coloros.safecenter.startupapp.StartupAppListActivity",
        "com.oppo.safe" to "com.oppo.safe.permission.startup.StartupAppListActivity",
        "com.coloros.safecenter" to "com.coloros.safecenter.permission.startup.StartupAppListActivity",
        // HarmonyOS / EMUI (华为/荣耀)
        "com.huawei.systemmanager" to "com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity",
        "com.huawei.systemmanager" to "com.huawei.systemmanager.optimize.process.ProtectActivity",
        // 通用: 电池优化白名单(隐式 action, 兼容性最好)
        "ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS" to "",
    )

    /** 逐个尝试打开厂商自启动/电池设置页; 全部失败回落应用详情页(必有)。 */
    fun openAutostartSettings(context: Context) {
        for ((pkg, cls) in candidates) {
            val intent = if (cls.isEmpty() && pkg.startsWith("ACTION_")) {
                // 内置 action 哨兵: 电池优化设置(无显式组件)。
                runCatching { Intent(android.provider.Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS) }.getOrNull()
            } else {
                Intent().apply { component = ComponentName(pkg, cls) }
            } ?: continue
            if (runCatching {
                    context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                }.isSuccess) {
                return
            }
        }
        // 兜底: 本应用系统详情页(含通知/电池入口)。
        runCatching {
            context.startActivity(
                Intent(
                    Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.fromParts("package", context.packageName, null),
                ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            )
        }
    }
}
