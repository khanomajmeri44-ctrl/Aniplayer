package app.aniplayer.bangumi

import android.webkit.CookieManager
import kotlin.coroutines.resume
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext

/**
 * bgm.tv 网页会话：吐槽的发表/删除已改为服务端代理（账号绑定见 /api/v1/bgm/session），
 * 本类只负责本机 WebView 会话的读取（供上传绑定）与清除。
 * 章节吐槽箱页面的 formhash 解析保留供测试锁定站点契约。
 */
internal class BangumiWeb {
    private val manager get() = CookieManager.getInstance()
    private val origin = "https://bgm.tv/"

    fun cookies(): String? = manager.getCookie(origin)

    /** Called only after the user confirms removal on this device. */
    suspend fun clearSession(): Boolean {
        for (name in listOf("chii_auth", "chii_sid", "chii_sec_id", "chii_cookietime")) {
            // WebView may hold either a host-only or a domain cookie. Wait for each
            // callback before checking whether login can start with an empty jar.
            for (scope in listOf("", "; Domain=.bgm.tv")) {
                suspendCancellableCoroutine { continuation ->
                    manager.setCookie(origin, "$name=; Max-Age=0; Path=/; Secure$scope") {
                        continuation.resume(Unit)
                    }
                }
            }
        }
        val store = manager
        withContext(Dispatchers.IO) { store.flush() }
        return deviceLogin(cookies()) == DeviceLogin.Empty
    }

    companion object {
        internal fun formhashOf(html: String): String? =
            Regex("name=\"formhash\"\\s+value=\"([0-9a-fA-F]{8})\"").find(html)?.groupValues?.get(1)
    }
}
