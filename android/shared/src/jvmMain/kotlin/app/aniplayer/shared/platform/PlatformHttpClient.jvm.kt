package app.aniplayer.shared.network

import io.ktor.client.HttpClient
import io.ktor.client.engine.cio.CIO
import kotlinx.serialization.json.Json

internal actual fun createPlatformHttpClient(
    cookieStorage: SessionCookieStorage,
    json: Json,
): HttpClient = HttpClient(CIO) {
    configureAniPlayer(cookieStorage, json)
}

internal actual fun platformEpochMillis(): Long = System.currentTimeMillis()
