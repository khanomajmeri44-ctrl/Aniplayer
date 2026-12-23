package app.aniplayer.shared.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class AgentBalance(
    @SerialName("daily_limit") val dailyLimit: Long? = null,
    val used: Long,
    val remaining: Long? = null,
)
