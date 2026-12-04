package com.arthexis.gwayremote.features.requests

import org.json.JSONObject
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.ByteArrayOutputStream
import java.net.Proxy
import java.net.URL
import javax.net.ssl.HttpsURLConnection

internal class RequestHttpError(val status: Int) : Exception("Request HTTP $status")

/** Reuse the existing mobile identity only at the trusted Watchtower origin. */
internal class OperatorRequestTransport(private val token: String) {
    init { require(validRequestToken(token)) }

    private fun call(suffix: String, body: JSONObject? = null): JSONObject {
        val conn = URL(REQUEST_ORIGIN + REQUEST_PATH + suffix)
            .openConnection(Proxy.NO_PROXY) as HttpsURLConnection
        try {
            conn.instanceFollowRedirects = false
            conn.connectTimeout = 5000
            conn.readTimeout = 5000
            conn.useCaches = false
            conn.setRequestProperty("Authorization", "Bearer $token")
            conn.setRequestProperty("Accept", "application/json")
            if (body != null) {
                val bytes = body.toString().toByteArray(Charsets.UTF_8)
                require(bytes.size <= 16384)
                conn.requestMethod = "POST"
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json")
                conn.setFixedLengthStreamingMode(bytes.size)
                conn.outputStream.use { it.write(bytes) }
            }
            val status = conn.responseCode
            if (status != 200) throw RequestHttpError(status)
            val raw = conn.inputStream.use { input ->
                val output = ByteArrayOutputStream()
                val buf = ByteArray(4096)
                while (true) {
                    val n = input.read(buf)
                    if (n < 0) break
                    require(output.size() + n <= 1024 * 1024)
                    output.write(buf, 0, n)
                }
                output.toString("UTF-8")
            }
            return JSONObject(raw)
        } finally {
            conn.disconnect()
        }
    }

    fun pending(after: Long = 0): RequestPage {
        require(after >= 0)
        return parseRequestPage(call("?after=$after&limit=$REQUEST_PAGE"), after)
    }

    fun get(id: String): OperatorRequest {
        require(id.matches(requestIdPattern))
        return parseOperatorRequest(call("/$id")).also { require(it.id == id) }
    }

    fun answer(request: OperatorRequest, answer: JSONObject): OperatorRequest {
        require(request.id.matches(requestIdPattern))
        return parseOperatorRequest(call("/" + request.id + "/answer", answer)).also {
            require(it.id == request.id && it.state == "answered" && it.answerId == answer.getString("id"))
        }
    }
}

private val pendingRequestLock = Mutex()
internal suspend fun pendingOperatorRequests(client: OperatorRequestTransport, after: Long = 0): RequestPage =
    pendingRequestLock.withLock { withContext(Dispatchers.IO) { client.pending(after) } }

/** Always inspect the head, then rotate through older pending pages with bounded work. */
internal data class RequestNoticeScan(val items: List<OperatorRequest>, val resume: Long)
internal suspend fun scanPendingNotices(resume: Long, fetch: suspend (Long) -> RequestPage): RequestNoticeScan {
    val head = fetch(0L)
    val items = head.items.toMutableList()
    if (!head.more) return RequestNoticeScan(items, 0L)
    var cursor = maxOf(head.next, resume)
    repeat(REQUEST_POLL_MAX_PAGES - 1) {
        val page = fetch(cursor)
        items.addAll(page.items)
        if (!page.more) return RequestNoticeScan(items.distinctBy { it.id }, 0L)
        cursor = page.next
    }
    return RequestNoticeScan(items.distinctBy { it.id }, cursor)
}
