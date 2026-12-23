package app.aniplayer.ui

import android.content.Context

/** Restore disk verbatim after a fixture restores its original in-memory ThemeState. */
internal class ThemePreferenceSnapshot(context: Context) {
    private val prefs = context.getSharedPreferences("theme_palette", Context.MODE_PRIVATE)
    private val saved = prefs.all.toMap()
    fun restore() {
        prefs.edit().clear().apply {
            saved.forEach { (key, value) -> when (value) {
                is String -> putString(key, value)
                is Boolean -> putBoolean(key, value)
                is Int -> putInt(key, value)
                is Long -> putLong(key, value)
                is Float -> putFloat(key, value)
                is Set<*> -> putStringSet(key, value.filterIsInstance<String>().toSet())
            } }
        }.commit()
    }
}
