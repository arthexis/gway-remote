package com.arthexis.gwayremote

import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.atomic.AtomicReference
import kotlin.coroutines.EmptyCoroutineContext
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine

class ApiClient internal constructor(
    private val endpoint: String,
    private val token: String,
    private val openConnection: (URL) -> HttpURLConnection,
) {
    constructor(endpoint: String, token: String) :
        this(endpoint, token, { it.openConnection() as HttpURLConnection })

    init {
        require(endpoint.startsWith("https://") && URL(endpoint).protocol == "https") {
            "A valid HTTPS endpoint is required"
        }
        require(token.isNotBlank()) { "Token is required" }
    }

    private fun connection(path: String): HttpURLConnection {
        val base = URL(endpoint.trimEnd('/') + "/")
        require(base.userInfo == null && base.query == null && base.ref == null)
        val target = URL(base, path.removePrefix("/"))
        require(target.host.equals(base.host, ignoreCase = true) && target.protocol == "https")
        return openConnection(target)
    }

    fun request(path: String, command: String? = null, arguments: JSONObject = JSONObject(), timeoutMs: Int = 10000): JSONObject {
        val transport = connection(path)
        return try {
            execute(transport, command, arguments, timeoutMs)
        } finally {
            transport.disconnect()
        }
    }

    // Navigation can cancel these reads, not deployments or file downloads.
    internal suspend fun requestOdooPage(command: String, arguments: JSONObject): JSONObject {
        require(command == "odoo-opportunities" || command == "odoo-quotations")
        return suspendCancellableCoroutine { completion ->
            val active = AtomicReference<HttpURLConnection?>(null)
            fun disconnect(transport: HttpURLConnection) {
                runCatching { transport.disconnect() }
            }
            completion.invokeOnCancellation {
                active.getAndSet(null)?.let { transport ->
                    // Socket close must not block the UI thread.
                    Dispatchers.IO.dispatch(EmptyCoroutineContext) { disconnect(transport) }
                }
            }
            Dispatchers.IO.dispatch(EmptyCoroutineContext) {
                if (!completion.isActive) return@dispatch
                val checkActive = {
                    if (!completion.isActive) throw CancellationException("Odoo page request cancelled")
                }
                try {
                    val transport = connection("/api/v1/execute")
                    active.set(transport)
                    checkActive()
                    completion.resume(execute(transport, command, arguments, 40000, checkActive))
                } catch (error: Exception) {
                    completion.resumeWithException(error)
                } finally {
                    active.getAndSet(null)?.let(::disconnect)
                }
            }
        }
    }

    private fun execute(
        connection: HttpURLConnection, command: String?, arguments: JSONObject,
        timeoutMs: Int, checkActive: () -> Unit = {},
    ): JSONObject {
        connection.connectTimeout = timeoutMs
        connection.readTimeout = timeoutMs
        connection.instanceFollowRedirects = false
        connection.setRequestProperty("Authorization", "Bearer $token")
        connection.setRequestProperty("Accept", "application/json")
        if (command != null) {
            connection.requestMethod = "POST"
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/json")
            val payload = JSONObject().put("command", command).put("arguments", arguments)
            checkActive()
            connection.outputStream.use { it.write(payload.toString().toByteArray(Charsets.UTF_8)) }
        }
        checkActive()
        val code = connection.responseCode
        checkActive()
        if (code !in 200..299) {
            val errorCode = runCatching {
                connection.errorStream?.bufferedReader()?.use { reader ->
                    val body = reader.readText().take(512)
                    JSONObject(body).optString("error").takeIf {
                        it.matches(Regex("[a-z][a-z0-9_]{0,63}"))
                    }
                }
            }.getOrNull()
            throw ApiException(code, errorCode)
        }
        val response = connection.inputStream.bufferedReader().use { it.readText() }
        checkActive()
        return JSONObject(response)
    }
}

class ApiException(val status: Int, val errorCode: String? = null) : Exception(
    when (status) {
        401 -> "Unauthorized: check your token"
        403 -> "Access denied"
        else -> "Server returned HTTP $status" + (errorCode?.let { ": $it" } ?: "")
    }
)
