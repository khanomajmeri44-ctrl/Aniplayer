package app.aniplayer.platform

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import org.json.JSONArray
import org.json.JSONObject

/**
 * 已保存登录账户：服务端地址 + 用户名 + 密码（Android Keystore AES-256-GCM 加密后落盘）。
 *
 * 安全约束（按需求）：
 * - 密码明文只在「点击登录的瞬间」由 [resolvePassword] 解密给登录流程使用；
 * - 不提供任何读取密码明文/密文的查询接口, UI 无法展示或复制；
 * - UI 不允许修改已存密码——只能删除该账户, 或用新密码成功登录时整体覆盖。
 */
object SavedAccountsStore {

    data class SavedAccount(
        val server: String,
        val username: String,
        val savedAt: Long,
    )

    private const val PREFS = "saved_accounts"
    private const val KEY_ENTRIES = "entries"
    private const val KEYSERVER_ALIAS = "aniplayer_saved_accounts_master"
    private const val GCM_TAG_BITS = 128

    // ---- 对 UI 的操作 ----

    /** 已保存账户（不含任何密码材料）, 按保存时间倒序。 */
    fun list(context: Context): List<SavedAccount> = runCatching {
        val array = JSONArray(prefs(context).getString(KEY_ENTRIES, "[]") ?: "[]")
        (0 until array.length()).map { index ->
            val item = array.getJSONObject(index)
            SavedAccount(
                server = item.optString("server"),
                username = item.optString("username"),
                savedAt = item.optLong("savedAt", 0L),
            )
        }.sortedByDescending { it.savedAt }
    }.getOrDefault(emptyList())

    /** 删除一条已保存账户。 */
    fun remove(context: Context, server: String, username: String) {
        runCatching {
            val array = JSONArray(prefs(context).getString(KEY_ENTRIES, "[]") ?: "[]")
            val kept = JSONArray()
            for (index in 0 until array.length()) {
                val item = array.getJSONObject(index)
                if (item.optString("server") != server || item.optString("username") != username) {
                    kept.put(item)
                }
            }
            prefs(context).edit().putString(KEY_ENTRIES, kept.toString()).apply()
        }
    }

    /** 成功登录后保存/覆盖（同 服务器+用户名 覆盖旧密码）。仅供登录成功路径调用。 */
    fun save(context: Context, server: String, username: String, password: String) {
        if (server.isBlank() || username.isBlank() || password.isEmpty()) return
        runCatching {
            val encrypted = encrypt(password)
            val array = JSONArray(prefs(context).getString(KEY_ENTRIES, "[]") ?: "[]")
            val kept = JSONArray()
            for (index in 0 until array.length()) {
                val item = array.getJSONObject(index)
                if (item.optString("server") != server || item.optString("username") != username) {
                    kept.put(item)
                }
            }
            kept.put(
                JSONObject()
                    .put("server", server)
                    .put("username", username)
                    .put("iv", encrypted.first)
                    .put("ct", encrypted.second)
                    .put("savedAt", System.currentTimeMillis()),
            )
            prefs(context).edit().putString(KEY_ENTRIES, kept.toString()).apply()
        }.onFailure { android.util.Log.e("SavedAccounts", "save failed", it) }
    }

    /** 解密密码（明文只在登录提交瞬间存在）。仅限登录流程调用；无记录/解密失败返回 null。 */
    fun resolvePassword(context: Context, server: String, username: String): String? = runCatching {
        val array = JSONArray(prefs(context).getString(KEY_ENTRIES, "[]") ?: "[]")
        for (index in 0 until array.length()) {
            val item = array.getJSONObject(index)
            if (item.optString("server") == server && item.optString("username") == username) {
                return@runCatching decrypt(item.optString("iv"), item.optString("ct"))
            }
        }
        null
    }.getOrNull()

    fun hasEntry(context: Context, server: String, username: String): Boolean =
        resolvePassword(context, server, username) != null

    // ---- 加密实现（Keystore AES-GCM, IV 前置存储） ----

    private fun prefs(context: Context): SharedPreferences =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    private fun masterKey(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(KEYSERVER_ALIAS, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(
            KeyGenParameterSpec.Builder(
                KEYSERVER_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return generator.generateKey()
    }

    /** 返回 (Base64 IV, Base64 密文)。 */
    private fun encrypt(plain: String): Pair<String, String> {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, masterKey())
        val iv = cipher.iv
        val ct = cipher.doFinal(plain.toByteArray(Charsets.UTF_8))
        return Base64.encodeToString(iv, Base64.NO_WRAP) to Base64.encodeToString(ct, Base64.NO_WRAP)
    }

    private fun decrypt(ivBase64: String, ctBase64: String): String? = runCatching {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(
            Cipher.DECRYPT_MODE,
            masterKey(),
            GCMParameterSpec(GCM_TAG_BITS, Base64.decode(ivBase64, Base64.NO_WRAP)),
        )
        String(cipher.doFinal(Base64.decode(ctBase64, Base64.NO_WRAP)), Charsets.UTF_8)
    }.getOrNull()
}
