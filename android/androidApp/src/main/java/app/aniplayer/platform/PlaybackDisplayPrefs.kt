package app.aniplayer.platform

import android.content.Context

/**
 * 字幕渲染与弹幕描边的本地显示偏好：纯客户端设置，不经服务端同步
 * （后端 danmaku_settings 是严格模型，客户端扩展字段会被丢弃）。
 * 字幕三项对应播放器「字幕精细校准」的偏移/垂直位置/字号，设置页与
 * 播放器内调整共用同一份存储，双向生效。
 */
object PlaybackDisplayPrefs {
    private const val PREFS = "playback_display"
    private const val KEY_SUB_OFFSET = "subtitle_offset_seconds"
    private const val KEY_SUB_LINE = "subtitle_line_percent"
    private const val KEY_SUB_SIZE = "subtitle_size_percent"
    private const val KEY_SUB_FONT_ID = "subtitle_font_id"
    private const val KEY_SUB_STYLE_PRESET = "subtitle_style_preset"
    private const val KEY_SUB_STYLE_JSON = "subtitle_style_settings_v1"
    private const val KEY_SUB_HIGH_FIDELITY = "subtitle_prefer_high_fidelity"
    private const val KEY_DANMAKU_STROKE = "danmaku_white_stroke"
    private const val KEY_DANMU_DRAFT_MODE = "danmu_draft_mode"
    private const val KEY_DANMU_DRAFT_COLOR = "danmu_draft_color"
    private const val KEY_FOLLOW_REQUIREMENTS = "follow_requirements"

    fun subtitleOffset(context: Context): Float = prefs(context).getFloat(KEY_SUB_OFFSET, 0f)

    fun subtitleLine(context: Context): Float = prefs(context).getFloat(KEY_SUB_LINE, 90f)

    fun subtitleSize(context: Context): Float = prefs(context).getFloat(KEY_SUB_SIZE, 100f)

    fun saveSubtitleDisplay(context: Context, offset: Float, line: Float, size: Float) {
        prefs(context).edit()
            .putFloat(KEY_SUB_OFFSET, offset)
            .putFloat(KEY_SUB_LINE, line)
            .putFloat(KEY_SUB_SIZE, size)
            .apply()
    }

    fun subtitleFontId(context: Context): String = prefs(context).getString(KEY_SUB_FONT_ID, "") ?: ""

    fun saveSubtitleFontId(context: Context, fontId: String) {
        prefs(context).edit().putString(KEY_SUB_FONT_ID, fontId).apply()
    }

    fun subtitleStylePreset(context: Context): String = prefs(context).getString(KEY_SUB_STYLE_PRESET, "classic") ?: "classic"

    fun saveSubtitleStylePreset(context: Context, preset: String) {
        prefs(context).edit().putString(KEY_SUB_STYLE_PRESET, preset).apply()
    }

    /** 读取完整字幕个性化配置；若老设备仅存有旧版 preset/line/size/fontId 则无感迁移。 */
    fun subtitleStyleSettings(context: Context): app.aniplayer.shared.model.SubtitleStyleSettings {
        val raw = prefs(context).getString(KEY_SUB_STYLE_JSON, null)
        if (!raw.isNullOrBlank()) {
            val parsed = runCatching {
                kotlinx.serialization.json.Json { ignoreUnknownKeys = true }
                    .decodeFromString(app.aniplayer.shared.model.SubtitleStyleSettings.serializer(), raw)
            }.getOrNull()
            if (parsed != null) {
                return app.aniplayer.subtitle.normalizeSubtitleStyleSettings(
                    parsed.copy(
                        linePercent = subtitleLine(context).toDouble(),
                        sizePercent = subtitleSize(context).toDouble(),
                        fontId = subtitleFontId(context),
                    ),
                )
            }
        }
        val legacyPreset = app.aniplayer.subtitle.SubtitleStylePreset.fromKey(subtitleStylePreset(context))
        return legacyPreset.applyTo(
            app.aniplayer.shared.model.SubtitleStyleSettings(
                fontId = subtitleFontId(context),
                sizePercent = subtitleSize(context).toDouble(),
                linePercent = subtitleLine(context).toDouble(),
            ),
        )
    }

    /** 持久化完整字幕个性化配置，并同步镜像到旧键保证与既有读取路径一致。 */
    fun saveSubtitleStyleSettings(context: Context, settings: app.aniplayer.shared.model.SubtitleStyleSettings) {
        val normalized = app.aniplayer.subtitle.normalizeSubtitleStyleSettings(settings)
        runCatching {
            val json = kotlinx.serialization.json.Json {
                ignoreUnknownKeys = true
                encodeDefaults = true
            }.encodeToString(app.aniplayer.shared.model.SubtitleStyleSettings.serializer(), normalized)
            prefs(context).edit()
                .putString(KEY_SUB_STYLE_JSON, json)
                .putString(KEY_SUB_STYLE_PRESET, normalized.preset)
                .putString(KEY_SUB_FONT_ID, normalized.fontId)
                .putFloat(KEY_SUB_LINE, normalized.linePercent.toFloat())
                .putFloat(KEY_SUB_SIZE, normalized.sizePercent.toFloat())
                .apply()
        }
    }

    /**
     * 特殊字幕(ASS 双语/特效)默认高保真烧录（libass），与 web 端默认一致——
     * 服务端 VTT 软字幕转换会把同时显示的多行压到同一垂直位置(双排重叠)。
     * 老设备已保存的显式选择(getBoolean 有值)不受默认翻转影响。
     */
    fun subtitlePreferHighFidelity(context: Context): Boolean = prefs(context).getBoolean(KEY_SUB_HIGH_FIDELITY, true)

    fun saveSubtitlePreferHighFidelity(context: Context, prefer: Boolean) {
        prefs(context).edit().putBoolean(KEY_SUB_HIGH_FIDELITY, prefer).apply()
    }

    fun danmakuWhiteStroke(context: Context): Boolean = prefs(context).getBoolean(KEY_DANMAKU_STROKE, false)

    fun saveDanmakuWhiteStroke(context: Context, value: Boolean) {
        prefs(context).edit().putBoolean(KEY_DANMAKU_STROKE, value).apply()
    }

    /** 发送弹幕草稿样式：模式 0滚动/1顶部/2底部、弹弹play标准色，默认滚动+白色。 */
    fun danmuDraftMode(context: Context): Int = prefs(context).getInt(KEY_DANMU_DRAFT_MODE, 0)

    fun danmuDraftColor(context: Context): Int = prefs(context).getInt(KEY_DANMU_DRAFT_COLOR, 0xFFFFFF)

    fun saveDanmuDraft(context: Context, mode: Int, color: Int) {
        prefs(context).edit()
            .putInt(KEY_DANMU_DRAFT_MODE, mode)
            .putInt(KEY_DANMU_DRAFT_COLOR, color)
            .apply()
    }

    fun followRequirements(context: Context): String =
        prefs(context).getString(KEY_FOLLOW_REQUIREMENTS, null) ?: DEFAULT_FOLLOW_REQUIREMENTS

    fun saveFollowRequirements(context: Context, value: String) {
        prefs(context).edit().putString(KEY_FOLLOW_REQUIREMENTS, value).apply()
    }

    private fun prefs(context: Context) = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    private const val KEY_DANMAKU_MIRROR = "danmaku_server_prefs_mirror"
    private const val KEY_DANMAKU_MIRROR_ENABLED = "danmaku_server_enabled_mirror"

    /**
     * 弹幕设置（服务端真值）的本机镜像：弹幕设置卡默认折叠、内容离开组合即丢状态，
     * 展开时若从默认值起步再等网络回填，滑条会先显示默认值再跳到设置值。
     * 每次加载/保存时镜像一份，展开瞬间同步读出真值，消除闪变。
     */
    fun danmakuMirror(context: Context): app.aniplayer.shared.model.DanmakuSettings? = runCatching {
        val json = prefs(context).getString(KEY_DANMAKU_MIRROR, null) ?: return null
        kotlinx.serialization.json.Json { ignoreUnknownKeys = true }
            .decodeFromString(app.aniplayer.shared.model.DanmakuSettings.serializer(), json)
    }.getOrNull()

    fun saveDanmakuMirror(context: Context, settings: app.aniplayer.shared.model.DanmakuSettings, enabled: Boolean) {
        runCatching {
            val json = kotlinx.serialization.json.Json {
                ignoreUnknownKeys = true; explicitNulls = false
            }.encodeToString(app.aniplayer.shared.model.DanmakuSettings.serializer(), settings)
            prefs(context).edit()
                .putString(KEY_DANMAKU_MIRROR, json)
                .putBoolean(KEY_DANMAKU_MIRROR_ENABLED, enabled)
                .apply()
        }
    }

    /** 镜像的「弹幕默认开启」值；无镜像返回 null（走默认 true + 网络回填）。 */
    fun danmakuEnabledMirror(context: Context): Boolean? =
        if (prefs(context).contains(KEY_DANMAKU_MIRROR_ENABLED)) {
            prefs(context).getBoolean(KEY_DANMAKU_MIRROR_ENABLED, true)
        } else {
            null
        }

    /** AI 一键快速自动追番的默认资源要求提示词（与发现页原硬编码文案一致）。 */
    const val DEFAULT_FOLLOW_REQUIREMENTS =
        "1080p 及以上；有简体中文字幕，繁体中文字幕可接受；避免生肉、低清 720p/480p、合集或总集篇资源。"
}
