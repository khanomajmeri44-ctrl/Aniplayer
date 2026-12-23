package app.aniplayer.shared.model

import kotlinx.serialization.Serializable

/** bgm.tv 章节吐槽箱代理响应: html 由客户端解析; erasable 为当前账号可删除的评论 id。 */
@Serializable
data class BgmCommentsPayload(
    val ok: Boolean = true,
    val html: String = "",
    val erasable: List<Long> = emptyList(),
)

/** bgm 账号绑定状态: 绑定跟随 AniPlayer 账号, 所有设备共享。 */
@Serializable
data class BgmSessionState(
    val ok: Boolean = true,
    val bound: Boolean = false,
    val nickname: String? = null,
    val avatar: String? = null,
    /** The upload response distinguishes a saved login from successful verification. */
    val verified: Boolean? = null,
)
