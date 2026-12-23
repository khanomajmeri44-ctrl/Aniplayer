package app.aniplayer.platform

import android.content.Context

/** 追番新集提醒的本机偏好: 功能开关(默认开) + 已提醒条目去重。 */
object NotificationPrefs {
    private const val FILE = "aniplayer_notifications"
    private const val KEY_ENABLED = "episode_release_enabled"
    private const val KEY_NOTIFIED_IDS = "episode_release_notified_ids"
    private const val NOTIFIED_LIMIT = 200

    private fun prefs(context: Context) = context.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    /** 功能默认开启; 关闭只影响本机是否发系统通知, 服务端 feed 照常记录。 */
    fun enabled(context: Context): Boolean = prefs(context).getBoolean(KEY_ENABLED, true)

    fun setEnabled(context: Context, value: Boolean) {
        prefs(context).edit().putBoolean(KEY_ENABLED, value).apply()
    }

    fun notifiedIds(context: Context): Set<String> = prefs(context).getStringSet(KEY_NOTIFIED_IDS, emptySet()) ?: emptySet()

    fun markNotified(context: Context, ids: Collection<String>) {
        if (ids.isEmpty()) return
        val merged = LinkedHashSet(notifiedIds(context))
        merged.addAll(ids)
        while (merged.size > NOTIFIED_LIMIT) {
            merged.remove(merged.first())
        }
        prefs(context).edit().putStringSet(KEY_NOTIFIED_IDS, merged).apply()
    }
}
