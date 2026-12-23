package app.aniplayer.shared.model

sealed class AniPlayerException(message: String, cause: Throwable? = null) : Exception(message, cause) {
    data class Http(
        val status: Int,
        val requestId: String? = null,
        val retryAfterSeconds: Int? = null,
        val userMessage: String,
    ) : AniPlayerException(userMessage)

    data class Network(val userMessage: String, val original: Throwable? = null) :
        AniPlayerException(userMessage, original)

    data class InvalidResponse(val userMessage: String = "服务返回了无法识别的数据") :
        AniPlayerException(userMessage)

    data class Playback(val userMessage: String) : AniPlayerException(userMessage)
}

fun Throwable.userFacingMessage(): String = when (this) {
    is AniPlayerException.Http -> userMessage
    is AniPlayerException.Network -> userMessage
    is AniPlayerException.InvalidResponse -> userMessage
    is AniPlayerException.Playback -> userMessage
    else -> "发生未知错误，请稍后重试"
}
