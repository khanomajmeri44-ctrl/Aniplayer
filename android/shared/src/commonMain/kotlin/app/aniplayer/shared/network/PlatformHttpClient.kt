package app.aniplayer.shared.network

import io.ktor.client.HttpClient
import io.ktor.client.HttpClientConfig
import io.ktor.client.engine.HttpClientEngineConfig
import io.ktor.client.plugins.HttpTimeout
import io.ktor.client.plugins.UserAgent
import io.ktor.client.plugins.contentnegotiation.ContentNegotiation
import io.ktor.client.plugins.cookies.HttpCookies
import io.ktor.client.plugins.logging.LogLevel
import io.ktor.client.plugins.logging.Logger
import io.ktor.client.plugins.logging.Logging
import io.ktor.client.plugins.websocket.WebSockets
import io.ktor.serialization.kotlinx.json.json
import kotlinx.serialization.json.Json

internal expect fun createPlatformHttpClient(
    cookieStorage: SessionCookieStorage,
    json: Json,
): HttpClient

internal fun <T : HttpClientEngineConfig> HttpClientConfig<T>.configureAniPlayer(
    cookieStorage: SessionCookieStorage,
    jsonCodec: Json,
) {
    expectSuccess = false
    install(ContentNegotiation) { json(jsonCodec) }
    install(HttpCookies) { storage = cookieStorage }
    // 一起看房间的 WS 会话依赖该插件（未安装时 webSocketSession 直接失败）。
    install(WebSockets)
    install(HttpTimeout) {
        connectTimeoutMillis = 10_000
        requestTimeoutMillis = 30_000
        socketTimeoutMillis = 30_000
    }
    install(UserAgent) { agent = "AniPlayer-Mobile/0.1" }
    install(Logging) {
        level = LogLevel.INFO
        logger = object : Logger {
            override fun log(message: String) {
                // Ktor INFO includes method/status but can include URLs. Avoid
                // forwarding it until a redacting production logger exists.
            }
        }
        sanitizeHeader { true }
    }
}
