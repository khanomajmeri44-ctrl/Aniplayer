package app.aniplayer.config

import android.content.Context

/**
 * Persists the server address entered on the login screen. The address itself is
 * not a credential; sessions remain separately encrypted per host in
 * [app.aniplayer.shared.platform.AndroidSecureCookieStore].
 */
class ServerAddressStore(context: Context) {
    private val preferences =
        context.applicationContext.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)

    fun load(): String? = preferences.getString(KEY, null)?.takeIf { it.isNotBlank() }

    fun save(value: String) {
        preferences.edit().putString(KEY, value).apply()
    }

    private companion object {
        const val PREFERENCES = "server_address"
        const val KEY = "base_url"
    }
}
