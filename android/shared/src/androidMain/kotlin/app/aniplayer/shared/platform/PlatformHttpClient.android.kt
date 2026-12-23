package app.aniplayer.shared.network

import io.ktor.client.HttpClient
import io.ktor.client.engine.okhttp.OkHttp
import kotlinx.serialization.json.Json
import okhttp3.CookieJar

internal actual fun createPlatformHttpClient(
    cookieStorage: SessionCookieStorage,
    json: Json,
): HttpClient = HttpClient(OkHttp) {
    (cookieStorage.secureStore as? CookieJar)?.let { sharedCookieJar ->
        engine { config { cookieJar(sharedCookieJar) } }
    }
    configureAniPlayer(cookieStorage, json)
}

internal actual fun platformEpochMillis(): Long = System.currentTimeMillis()
