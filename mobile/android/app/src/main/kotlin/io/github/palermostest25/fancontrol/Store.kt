package io.github.palermostest25.fancontrol

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.core.content.edit
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** The address, the accepted authority and the session. The password is never kept; the session is encrypted with a key that stays in the phone's keystore. */
class Store(context: Context) {
    private val prefs = context.getSharedPreferences("connection", Context.MODE_PRIVATE)

    var base: String?
        get() = prefs.getString("base", null)
        set(v) = prefs.edit { putString("base", v) }

    var authority: ByteArray?
        get() = prefs.getString("authority", null)?.let { Base64.decode(it, Base64.NO_WRAP) }
        set(v) = prefs.edit { putString("authority", v?.let { Base64.encodeToString(it, Base64.NO_WRAP) }) }

    var session: String?
        get() = prefs.getString("session", null)?.let { runCatching { open(it) }.getOrNull() }
        set(v) = prefs.edit { putString("session", v?.let(::seal)) }

    var checkedAt: Long
        get() = prefs.getLong("checked", 0)
        set(v) = prefs.edit { putLong("checked", v) }

    var latest: String?
        get() = prefs.getString("latest", null)
        set(v) = prefs.edit { putString("latest", v) }

    fun forget() = prefs.edit { remove("authority"); remove("session"); remove("base") }

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey("session", null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder("session", KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        }.generateKey()
    }

    private fun seal(v: String): String {
        val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()) }
        return Base64.encodeToString(c.iv + c.doFinal(v.toByteArray()), Base64.NO_WRAP)
    }

    private fun open(v: String): String {
        val raw = Base64.decode(v, Base64.NO_WRAP)
        val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, raw, 0, 12)) }
        return c.doFinal(raw, 12, raw.size - 12).decodeToString()
    }
}
