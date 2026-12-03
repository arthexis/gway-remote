package com.arthexis.gwayremote

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

class SecretStore(context: Context) {
    private val prefs = context.getSharedPreferences("connection", Context.MODE_PRIVATE)
    private val alias = "gway-mobile-api-token"

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(alias, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(KeyGenParameterSpec.Builder(alias,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256).build())
        return generator.generateKey()
    }

    var endpoint: String
        get() = prefs.getString("endpoint", "") ?: ""
        set(value) { prefs.edit().putString("endpoint", value).apply() }

    private fun readToken(name: String): String {
            val encoded = prefs.getString(name, null) ?: return ""
            return try {
                val raw = Base64.decode(encoded, Base64.NO_WRAP)
                val cipher = Cipher.getInstance("AES/GCM/NoPadding")
                cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, raw.copyOfRange(0, 12)))
                String(cipher.doFinal(raw.copyOfRange(12, raw.size)), Charsets.UTF_8)
            } catch (_: Exception) { "" }
        }
    private fun writeToken(name: String, value: String, durable: Boolean = false) {
        val edit = prefs.edit()
        if (value.isBlank()) {
            edit.remove(name)
        } else {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, key())
            val raw = cipher.iv + cipher.doFinal(value.toByteArray(Charsets.UTF_8))
            edit.putString(name, Base64.encodeToString(raw, Base64.NO_WRAP))
        }
        if (durable) check(edit.commit()) else edit.apply()
    }

    internal var watchtowerPending: String
        get() = readToken("watchtower_pkce")
        set(value) = writeToken("watchtower_pkce", value, durable = true)

    internal var watchtowerTokens: String
        get() = readToken("watchtower_oauth")
        set(value) = writeToken("watchtower_oauth", value, durable = true)

    internal var watchtowerDeploymentJobs: String
        get() = readToken("watchtower_deployment_jobs")
        set(value) = writeToken("watchtower_deployment_jobs", value, durable = true)

    var token: String
        get() = readToken("token")
        set(value) = writeToken("token", value)

    var requestToken: String
        get() = readToken("operator_request_token")
        set(value) = writeToken("operator_request_token", value)

    fun removeLegacyFeedToken() {
        prefs.edit().remove("feed_token").apply()
    }
}
