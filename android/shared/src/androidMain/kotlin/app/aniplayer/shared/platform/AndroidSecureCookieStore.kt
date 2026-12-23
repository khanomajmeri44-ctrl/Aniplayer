package app.aniplayer.shared.platform

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import app.aniplayer.shared.network.SecureCookieStore
import app.aniplayer.shared.network.SessionCookieStorage
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl

class AndroidSecureCookieStore(context: Context) : SecureCookieStore, CookieJar {
    private val preferences = context.applicationContext.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)

    override fun read(host: String): String? {
        val encoded = preferences.getString(key(host), null) ?: return null
        return runCatching {
            val parts = encoded.split(':', limit = 2)
            require(parts.size == 2)
            val iv = Base64.decode(parts[0], Base64.NO_WRAP)
            val ciphertext = Base64.decode(parts[1], Base64.NO_WRAP)
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, encryptionKey(), GCMParameterSpec(128, iv))
            cipher.doFinal(ciphertext).decodeToString()
        }.getOrElse {
            preferences.edit().remove(key(host)).apply()
            null
        }
    }

    override fun write(host: String, value: String?) {
        if (value == null) {
            preferences.edit().remove(key(host)).apply()
            return
        }
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, encryptionKey())
        val ciphertext = cipher.doFinal(value.encodeToByteArray())
        val payload = Base64.encodeToString(cipher.iv, Base64.NO_WRAP) + ":" +
            Base64.encodeToString(ciphertext, Base64.NO_WRAP)
        preferences.edit().putString(key(host), payload).apply()
    }

    override fun loadForRequest(url: HttpUrl): List<Cookie> {
        val stored = decodeStoredSession(read(url.host)) ?: return emptyList()
        if (stored.expiresAtMillis <= System.currentTimeMillis()) {
            write(url.host, null)
            return emptyList()
        }
        if (stored.secure && !url.isHttps) return emptyList()
        return listOf(
            Cookie.Builder()
                .name(SessionCookieStorage.COOKIE_NAME)
                .value(stored.value)
                .hostOnlyDomain(url.host)
                .path(stored.path)
                .expiresAt(stored.expiresAtMillis)
                .httpOnly()
                .apply { if (stored.secure) secure() }
                .build(),
        )
    }

    override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) {
        val session = cookies.lastOrNull { it.name == SessionCookieStorage.COOKIE_NAME } ?: return
        if (session.value.isBlank() || session.expiresAt <= System.currentTimeMillis()) {
            write(url.host, null)
            return
        }
        write(
            url.host,
            listOf(session.value, session.expiresAt, session.secure, session.path).joinToString("\n"),
        )
    }

    private fun encryptionKey(): SecretKey {
        val keyStore = KeyStore.getInstance(ANDROID_KEY_STORE).apply { load(null) }
        (keyStore.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEY_STORE)
        generator.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return generator.generateKey()
    }

    private fun key(host: String): String = "session_" + host.lowercase().replace(Regex("[^a-z0-9.-]"), "_")

    private fun decodeStoredSession(payload: String?): StoredSession? {
        val parts = payload?.split('\n', limit = 4) ?: return null
        if (parts.size != 4 || parts[0].isBlank()) return null
        return StoredSession(
            value = parts[0],
            expiresAtMillis = parts[1].toLongOrNull() ?: return null,
            secure = parts[2].toBooleanStrictOrNull() ?: false,
            path = parts[3].takeIf { it.startsWith('/') } ?: "/",
        )
    }

    private data class StoredSession(
        val value: String,
        val expiresAtMillis: Long,
        val secure: Boolean,
        val path: String,
    )

    private companion object {
        const val PREFERENCES = "aniplayer_secure_session"
        const val ANDROID_KEY_STORE = "AndroidKeyStore"
        const val KEY_ALIAS = "aniplayer_session_cookie_v1"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
    }
}
