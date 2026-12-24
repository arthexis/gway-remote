package com.arthexis.gwayremote.features.watchtower

import android.content.Context
import com.arthexis.gwayremote.SecretStore
import com.arthexis.gwayremote.features.feed.PRODUCTION_PACKAGE
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.net.URI
import java.net.URL
import java.net.URLDecoder
import java.net.URLEncoder
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import javax.net.ssl.HttpsURLConnection

internal const val WATCHTOWER_HOST = "remote.arthexis.com"
internal const val WATCHTOWER_ISSUER = "https://$WATCHTOWER_HOST"
internal const val WATCHTOWER_RESOURCE = "$WATCHTOWER_ISSUER/mcp"
internal const val WATCHTOWER_CALLBACK = "$WATCHTOWER_ISSUER/oauth/android/callback"
private const val WATCHTOWER_CLIENT = "gway-remote-android"
private val noncePattern = Regex("[A-Za-z0-9_-]{43,128}")
private val accessPattern = Regex("gwr_[a-f0-9]{24}_[A-Za-z0-9_-]{43}")
private val refreshPattern = Regex("gwf_[a-f0-9]{24}_[A-Za-z0-9_-]{43}")
private val allowedScopes = setOf("gway:read", "gway:execute")

/** Public session state contains no bearer, verifier or authorization code. */
internal data class WatchtowerLinkStatus(
    val scopes: Set<String> = emptySet(), val linking: Boolean = false, val notice: String? = null
)

internal fun watchtowerCallbackParameters(raw: String): Map<String, String>? = runCatching {
    require(raw.length <= 2048)
    val uri = URI(raw)
    require(uri.scheme == "https" && uri.host == WATCHTOWER_HOST && uri.port == -1 &&
        uri.rawPath == "/oauth/android/callback" && uri.rawUserInfo == null && uri.rawFragment == null)
    val params = linkedMapOf<String, String>()
    for (value in requireNotNull(uri.rawQuery).split('&')) {
        val pair = value.split('=', limit = 2)
        require(pair.size == 2 && pair[0] in setOf("code", "state", "iss", "error"))
        require(params.put(pair[0], URLDecoder.decode(pair[1], "UTF-8")) == null)
    }
    require(params["iss"] == WATCHTOWER_ISSUER && noncePattern.matches(params["state"].orEmpty()))
    require(params.keys == setOf("state", "iss", "error") ||
        (params.keys == setOf("state", "iss", "code") && noncePattern.matches(params["code"].orEmpty())))
    params
}.getOrNull()

internal fun watchtowerScopes(raw: String): Set<String> =
    raw.split(' ').let { values -> values.toSet().takeIf { it.size == values.size && it.all(allowedScopes::contains) } }
        ?: emptySet()

internal class WatchtowerSession(context: Context) {
    private val store = SecretStore(context.applicationContext)
    private val enabled = context.packageName == PRODUCTION_PACKAGE
    private val state = MutableStateFlow(WatchtowerLinkStatus(readTokens()?.scopes.orEmpty()))
    val status = state.asStateFlow()

    private class Tokens(val access: String, val refresh: String, val scopes: Set<String>, val expiresAt: Long) {
        fun encode() = JSONObject().put("access", access).put("refresh", refresh)
            .put("scopes", scopes.joinToString(" ")).put("expires", expiresAt).toString()
    }

    private fun readTokens(): Tokens? {
        if (!enabled) return null
        return runCatching {
            val saved = JSONObject(store.watchtowerTokens)
            val scopes = watchtowerScopes(saved.getString("scopes"))
            val access = saved.getString("access")
            val refresh = saved.getString("refresh")
            require(scopes.isNotEmpty() && accessPattern.matches(access) && refreshPattern.matches(refresh))
            Tokens(access, refresh, scopes, saved.getLong("expires"))
        }.getOrNull()
    }

    suspend fun begin(): String = mutex.withLock {
        check(enabled)
        val verifier = nonce()
        val challenge = encode(MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray(Charsets.US_ASCII)))
        val id = nonce()
        withContext(Dispatchers.IO) {
            store.watchtowerPending = JSONObject().put("state", id).put("verifier", verifier)
                .put("until", System.currentTimeMillis() + 300000).toString()
        }
        state.value = WatchtowerLinkStatus(readTokens()?.scopes.orEmpty(), linking = true)
        val query = form(mapOf("client_id" to WATCHTOWER_CLIENT, "redirect_uri" to WATCHTOWER_CALLBACK,
            "resource" to WATCHTOWER_RESOURCE, "response_type" to "code", "code_challenge" to challenge,
            "code_challenge_method" to "S256", "state" to id, "scope" to "gway:read gway:execute"))
        "$WATCHTOWER_ISSUER/oauth/authorize?$query"
    }

    suspend fun accept(raw: String): Boolean = mutex.withLock {
        if (!enabled) return@withLock false
        val values = watchtowerCallbackParameters(raw) ?: return@withLock false
        val pending = withContext(Dispatchers.IO) { runCatching { JSONObject(store.watchtowerPending) }.getOrNull() }
            ?: return@withLock false
        if (pending.optString("state") != values["state"] || pending.optLong("until") <= System.currentTimeMillis()) {
            return@withLock false
        }
        withContext(Dispatchers.IO) { store.watchtowerPending = "" }
        try {
            val verifier = pending.getString("verifier")
            require(noncePattern.matches(verifier))
            val code = requireNotNull(values["code"])
            val tokens = exchange(mapOf("grant_type" to "authorization_code", "code" to code,
                "redirect_uri" to WATCHTOWER_CALLBACK, "code_verifier" to verifier))
            withContext(Dispatchers.IO) { store.watchtowerTokens = tokens.encode() }
            state.value = WatchtowerLinkStatus(tokens.scopes)
            true
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) {
            state.value = WatchtowerLinkStatus(readTokens()?.scopes.orEmpty(), notice = "No se pudo vincular Watchtower.")
            false
        }
    }

    suspend fun unlink() = mutex.withLock {
        withContext(Dispatchers.IO) { store.watchtowerPending = ""; store.watchtowerTokens = "" }
        state.value = WatchtowerLinkStatus()
    }

    suspend fun access(scope: String): String = mutex.withLock {
        require(scope in allowedScopes)
        val tokens = withContext(Dispatchers.IO) { readTokens() } ?: throw WatchtowerAccessException()
        if (scope !in tokens.scopes) throw WatchtowerAccessException()
        if (tokens.expiresAt > System.currentTimeMillis() + 10000) return@withLock tokens.access
        // The issuer rotates refresh on first use. Reserve locally before any
        // network attempt so a lost response can never cause a replay.
        withContext(Dispatchers.IO) { store.watchtowerTokens = "" }
        try {
            val renewed = exchange(mapOf("grant_type" to "refresh_token", "refresh_token" to tokens.refresh))
            require(renewed.scopes == tokens.scopes)
            withContext(Dispatchers.IO) { store.watchtowerTokens = renewed.encode() }
            state.value = WatchtowerLinkStatus(renewed.scopes)
            renewed.access
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) {
            state.value = WatchtowerLinkStatus(notice = "Vuelve a vincular Watchtower.")
            throw WatchtowerAccessException()
        }
    }

    private suspend fun exchange(fields: Map<String, String>): Tokens = withContext(Dispatchers.IO) {
        val connection = URL("$WATCHTOWER_ISSUER/oauth/token").openConnection() as HttpsURLConnection
        try {
            connection.instanceFollowRedirects = false
            connection.connectTimeout = 5000
            connection.readTimeout = 6000
            connection.useCaches = false
            connection.requestMethod = "POST"
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/x-www-form-urlencoded")
            connection.setRequestProperty("Accept", "application/json")
            val body = form(fields + mapOf("client_id" to WATCHTOWER_CLIENT, "resource" to WATCHTOWER_RESOURCE))
                .toByteArray(Charsets.US_ASCII)
            connection.setFixedLengthStreamingMode(body.size)
            connection.outputStream.use { it.write(body) }
            require(connection.responseCode == 200 && connection.contentType.orEmpty().startsWith("application/json"))
            val json = JSONObject(connection.inputStream.use { boundedUtf8(it, 8192) })
            val access = json.getString("access_token")
            val refresh = json.getString("refresh_token")
            val scopes = watchtowerScopes(json.getString("scope"))
            val ttl = json.getLong("expires_in")
            require(json.getString("token_type") == "Bearer" && accessPattern.matches(access) &&
                refreshPattern.matches(refresh) && scopes.isNotEmpty() && ttl in 1..3600)
            Tokens(access, refresh, scopes, System.currentTimeMillis() + ttl * 1000)
        } finally { connection.disconnect() }
    }

    private companion object {
        val mutex = Mutex()
        val random = SecureRandom()
        fun encode(bytes: ByteArray): String = Base64.getUrlEncoder().withoutPadding().encodeToString(bytes)
        fun nonce(): String = encode(ByteArray(32).also(random::nextBytes))
        fun form(fields: Map<String, String>): String = fields.entries.joinToString("&") { (key, value) ->
            "$key=" + URLEncoder.encode(value, "UTF-8")
        }
    }
}

internal class WatchtowerAccessException : Exception("Watchtower access is not available")

internal fun boundedUtf8(input: java.io.InputStream, maxBytes: Int): String {
    val output = ByteArrayOutputStream()
    val buffer = ByteArray(4096)
    while (true) {
        val count = input.read(buffer)
        if (count == -1) break
        require(output.size() + count <= maxBytes)
        output.write(buffer, 0, count)
    }
    return output.toString("UTF-8")
}
