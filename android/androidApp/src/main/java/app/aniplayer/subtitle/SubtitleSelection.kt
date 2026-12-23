package app.aniplayer.subtitle

import android.content.Context
import app.aniplayer.shared.playback.SUBTITLE_PREF_OFF
import app.aniplayer.shared.playback.subtitlePrefValue

/**
 * 字幕选择纯逻辑（语言分级/默认轨/VTT 可转换判定）在
 * shared/playback/SubtitleSelection.kt：播放协调器 open 时并行解析默认字幕与
 * UI 侧共用同一套实现。本文件只保留平台侧的语言偏好持久化。
 */

@Suppress("unused")
fun subtitlePrefValue(item: app.aniplayer.shared.model.SubtitleItem?): String =
    subtitlePrefValue(item)

const val SUBTITLE_PREF_OFF: String = SUBTITLE_PREF_OFF
private const val PREF_FILE = "subtitle_prefs"
private const val KEY_LANG = "manual_language_key"

/** 上次手动设置的字幕语言键；null = 用户从未手动设置过（走默认链）。 */
fun loadSubtitlePref(context: Context): String? =
    context.getSharedPreferences(PREF_FILE, Context.MODE_PRIVATE).getString(KEY_LANG, null)

fun saveSubtitlePref(context: Context, value: String?) {
    val prefs = context.getSharedPreferences(PREF_FILE, Context.MODE_PRIVATE)
    if (value == null) prefs.edit().remove(KEY_LANG).apply() else prefs.edit().putString(KEY_LANG, value).apply()
}
