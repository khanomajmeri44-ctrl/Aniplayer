package app.aniplayer.config

import app.aniplayer.shared.network.AniPlayerApi
import java.net.URI

/** Never start an API client or poll for notifications until an endpoint is configured. */
internal object ServerEndpoint {
    fun select(saved: String?, default: String, debug: Boolean): String? =
        listOfNotNull(saved, default).firstNotNullOfOrNull { value ->
            val address = value.trim()
            if (address.isEmpty()) return@firstNotNullOfOrNull null
            runCatching {
                val uri = URI(address)
                require(uri.host != null && uri.rawUserInfo == null && uri.rawFragment == null && uri.rawQuery == null)
                require(uri.port == -1 || uri.port in 1..65535)
                require(debug || uri.scheme.equals("https", ignoreCase = true))
                AniPlayerApi.normalizeServerAddress(address, debug)
            }.getOrNull()
        }
}
