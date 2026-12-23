package app.aniplayer.bangumi

import java.net.URI

/** Only a top-level page on the login origin may complete the flow. */
internal fun isBangumiLoginPage(value: String?): Boolean {
    val uri = try {
        URI(value ?: return false)
    } catch (_: java.net.URISyntaxException) {
        return false
    }
    return uri.scheme.equals("https", true) && uri.host.equals("bgm.tv", true) &&
        uri.rawUserInfo == null && (uri.port == -1 || uri.port == 443)
}

internal enum class DeviceLogin { Empty, Ready, Ambiguous }

internal fun deviceLogin(cookie: String?): DeviceLogin {
    if (cookie.isNullOrBlank()) return DeviceLogin.Empty
    if (cookie.length > 8192 || cookie.any { it.code !in 32..126 }) return DeviceLogin.Ambiguous
    val fields = cookie.split(';').map { it.trim() }.filter { it.substringBefore('=').trim() == "chii_auth" }
    if (fields.isEmpty()) return DeviceLogin.Empty
    val field = fields.singleOrNull() ?: return DeviceLogin.Ambiguous
    if (!field.startsWith("chii_auth=")) return DeviceLogin.Ambiguous
    return if (field.substringAfter('=').trim(' ', '"').isEmpty()) DeviceLogin.Empty else DeviceLogin.Ready
}

// A regular class avoids exposing the cookie in a generated data-class toString.
// Never persist this object or deliver it to a different account.
internal class PendingBangumiLogin(val cookie: String, val userAgent: String)

/** A login sheet may take one new session, and only after a trusted page is visible. */
internal class BangumiLoginCapture(initialCookie: String?) {
    private val cleanStart = deviceLogin(initialCookie) == DeviceLogin.Empty
    private var committed = false
    private var finished = false

    fun pageChanged(url: String?) {
        committed = isBangumiLoginPage(url)
    }

    fun take(cookie: String?, userAgent: String?): PendingBangumiLogin? {
        if (!cleanStart || !committed || finished || userAgent.isNullOrBlank() || cookie == null) return null
        if (deviceLogin(cookie) != DeviceLogin.Ready) return null
        finished = true
        return PendingBangumiLogin(cookie, userAgent)
    }
}
