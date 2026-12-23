package app.aniplayer.shared.network

import app.aniplayer.shared.model.AniPlayerException
import app.aniplayer.shared.model.QrCredentials

/**
 * 与网页端 QrLogin.tsx 完全互操作的登录二维码编解码。
 * 内容：`<origin>/qr-login#type=ab-monitor-login&v=1&ticket=<t>&secret=<s>`
 * origin 仅作展示；有效性由一次性 secret 在服务端校验，主机别名等价。
 */
object QrLoginCodec {
    const val KIND = "ab-monitor-login"
    const val VERSION = "1"
    private val TICKET = Regex("^[A-Za-z0-9_-]{20,64}$")
    private val SECRET = Regex("^[A-Za-z0-9_-]{32,96}$")

    fun build(credentials: QrCredentials, origin: String): String =
        buildString {
            append(origin.trimEnd('/'))
            append("/qr-login#type=").append(KIND)
            append("&v=").append(VERSION)
            append("&ticket=").append(credentials.ticket)
            append("&secret=").append(credentials.secret)
        }

    /** 解析并校验扫码内容；非法内容抛 [AniPlayerException.InvalidResponse]。 */
    fun parse(value: String): QrCredentials {
        val trimmed = value.trim()
        val schemeEnd = trimmed.indexOf("://")
        if (schemeEnd <= 0) throw invalid()
        val scheme = trimmed.take(schemeEnd).lowercase()
        if (scheme != "http" && scheme != "https") throw invalid()
        val withoutScheme = trimmed.substring(schemeEnd + 3)
        val pathAndRest = withoutScheme.substringAfter('/', "")
        val path = pathAndRest.substringBefore('#').trimEnd('/')
        val fragment = pathAndRest.substringAfter('#', "")
        if (path != "qr-login") throw invalid()
        val params = fragment.split('&')
            .filter { it.contains('=') }
            .associate { it.substringBefore('=') to it.substringAfter('=') }
        if (params["type"] != KIND || params["v"] != VERSION) throw invalid()
        val ticket = params["ticket"].orEmpty()
        val secret = params["secret"].orEmpty()
        if (!TICKET.matches(ticket) || !SECRET.matches(secret)) throw invalid()
        return QrCredentials(ticket = ticket, secret = secret)
    }

    private fun invalid() = AniPlayerException.InvalidResponse("这不是有效的 AniPlayer 登录二维码")
}
