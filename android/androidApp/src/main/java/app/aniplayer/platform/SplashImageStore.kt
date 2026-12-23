package app.aniplayer.platform

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import java.io.File

/**
 * 启动图存储与解析。三档来源（优先级从高到低）：
 * 1. 用户自定义图（相册选择, custom_splash）——custom_active 标记用户当前选择的是自定义；
 * 2. 主题启动图（按调色板从服务器按需下载, theme_<key>）；
 * 3. 内置默认插画（splash_launch, APK 内仅此一张）。
 * 12 张主题启动图不打包进 APK, 由 [SplashThemeSync] 按需下载。
 */
object SplashImageStore {

    private const val PREFS = "splash_prefs"
    private const val KEY_CUSTOM_ACTIVE = "custom_active"
    private const val KEY_RANDOM = "random_splash"

    // 旧版「内置海湾夜色一键切换」(saveFromDrawable, 已弃用) 把弃用启动图写进
    // 自定义槽: 解压 drawable-nodpi 原图(941x1672) JPEG 重编码, 尺寸不变。
    // 升级残留会让每次启动都显示该弃用图; 按尺寸指纹精确清除, 只执行一次,
    // 用户从相册自选的其他尺寸启动图不受影响。
    private const val KEY_LEGACY_SEASIDE_MIGRATED = "migrated_legacy_seaside"
    private const val LEGACY_SEASIDE_WIDTH = 941
    private const val LEGACY_SEASIDE_HEIGHT = 1672

    /** 12 套官方启动图 key（与 static/splash/splash_<key>.png 一一对应）。 */
    val SPLASH_KEYS = listOf(
        "blue", "pink", "mint", "orange", "violet", "rose",
        "cyan", "amber", "indigo", "olive", "slate", "lime",
    )

    /** 本次进程随机选中的启动图 key：首次访问时随机一次, 冷启动间互不影响。 */
    val randomLaunchKey: String by lazy { SPLASH_KEYS.random() }

    /** 随机启动图开关：开启后(且无自定义图)每次冷启动从 12 套里随机一张。 */
    fun isRandomEnabled(context: Context): Boolean =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY_RANDOM, false)

    fun setRandomEnabled(context: Context, enabled: Boolean) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putBoolean(KEY_RANDOM, enabled)
            .apply()
    }

    private fun themeDir(context: Context): File =
        File(context.filesDir, "splash").apply { mkdirs() }

    fun imageFile(context: Context): File = File(themeDir(context), "custom_splash")

    /** 主题启动图文件（key = 调色板小写名, 见 ThemeState.paletteKey）。 */
    private val themeKey = Regex("[a-z0-9][a-z0-9_-]{0,127}")
    internal fun validThemeKey(key: String): Boolean = themeKey.matches(key)

    internal fun themeFile(context: Context, key: String): File {
        require(validThemeKey(key))
        return File(themeDir(context), "theme_$key")
    }

    fun hasCustom(context: Context): Boolean =
        imageFile(context).let { it.isFile && it.length() > 0 }

    fun hasTheme(context: Context, key: String): Boolean =
        validThemeKey(key) && themeFile(context, key).let { it.isFile && it.length() > 0 }

    /** 用户是否正在使用自定义启动图（切主题弹窗的判断依据）。 */
    fun isCustomActive(context: Context): Boolean =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getBoolean(KEY_CUSTOM_ACTIVE, false)

    fun setCustomActive(context: Context, active: Boolean) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putBoolean(KEY_CUSTOM_ACTIVE, active)
            .apply()
    }

    /** 把用户选择的图片复制进私有目录（选择器授权只在回调期内有效, 须立即复制）。 */
    fun saveFromUri(context: Context, uri: Uri): Boolean = runCatching {
        publishValidatedFile(imageFile(context)) { staged ->
            val input = context.contentResolver.openInputStream(uri) ?: return false
            input.use { source -> staged.outputStream().use { source.copyTo(it) } }
            validateImage(staged)
        }
        setCustomActive(context, true)
        true
    }.getOrDefault(false)

    /**
     * 升级迁移：停用旧版「海湾夜色一键切换」残留的自定义启动图（按尺寸指纹
     * 判定），回归内置默认插画；迁移标记保证只执行一次。在首帧前调用。
     */
    fun migrateLegacySeaside(context: Context) {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        if (prefs.getBoolean(KEY_LEGACY_SEASIDE_MIGRATED, false)) return
        prefs.edit().putBoolean(KEY_LEGACY_SEASIDE_MIGRATED, true).apply()
        if (!isCustomActive(context)) return
        val file = imageFile(context)
        if (!file.isFile) return
        val matches = runCatching {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeFile(file.absolutePath, bounds)
            bounds.outWidth == LEGACY_SEASIDE_WIDTH && bounds.outHeight == LEGACY_SEASIDE_HEIGHT
        }.getOrDefault(false)
        if (matches) {
            // 尺寸相同不足以证明图片来源。只取消启用，允许用户保留和重新选择原图。
            setCustomActive(context, false)
        }
    }

    /** Probe actual decoding before making a downloaded or picked image visible. */
    internal fun validateImage(staged: File) {
        val probe = decodeFile(staged, 128, 128) ?: throw java.io.IOException("无法读取启动图")
        probe.recycle()
    }

    fun clear(context: Context) {
        imageFile(context).delete()
        setCustomActive(context, false)
    }

    /** 当前生效的启动图：自定义（激活中）→ 主题 → null（调用方回落内置默认）。 */
    fun activeFile(context: Context, key: String): File? = when {
        isCustomActive(context) && hasCustom(context) -> imageFile(context)
        key.isNotEmpty() && hasTheme(context, key) -> themeFile(context, key)
        else -> null
    }

    /** 解码自定义启动图并按屏幕尺寸降采样, 避免大图解码卡顿; 无自定义图返回 null。 */
    fun decode(context: Context, targetWidth: Int, targetHeight: Int): Bitmap? =
        decodeFile(imageFile(context), targetWidth, targetHeight)

    fun decodeFile(file: File, targetWidth: Int, targetHeight: Int): Bitmap? {
        if (targetWidth <= 0 || targetHeight <= 0 || !file.isFile || file.length() == 0L) return null
        return runCatching {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeFile(file.absolutePath, bounds)
            if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
            var sample = 1
            while (bounds.outWidth / sample / 2 >= targetWidth || bounds.outHeight / sample / 2 >= targetHeight) {
                sample *= 2
            }
            BitmapFactory.decodeFile(file.absolutePath, BitmapFactory.Options().apply { inSampleSize = sample })
        }.getOrNull()
    }
}
