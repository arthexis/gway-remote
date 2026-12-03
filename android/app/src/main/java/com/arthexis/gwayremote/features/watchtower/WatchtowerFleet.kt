package com.arthexis.gwayremote.features.watchtower

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.Proxy
import java.net.URL
import javax.net.ssl.HttpsURLConnection

internal val fleetNodeId = Regex("[a-z][a-z0-9-]{1,63}")

internal data class FleetNode(val id: String, val reachability: String)
internal class WatchtowerReadFailure(val status: Int) : Exception("Watchtower read unavailable")

internal fun visibleFleetNodes(result: JSONObject): List<FleetNode> {
    require(result.getInt("schema") == 1)
    val nodes = result.getJSONArray("nodes")
    require(nodes.length() <= 256)
    return (0 until nodes.length()).mapNotNull { index ->
        val row = nodes.optJSONObject(index) ?: return@mapNotNull null
        val id = row.optString("node")
        if (row.optBoolean("registered") && fleetNodeId.matches(id)) FleetNode(id, row.optString("reachable"))
        else null
    }.distinctBy { it.id }
}

/** Deliberately not a generic command client. Screens get only reviewed reads. */
internal class WatchtowerFleet(private val session: WatchtowerSession) {
    suspend fun nodes() = visibleFleetNodes(read("node_list", JSONObject()))

    suspend fun node(id: String): JSONObject {
        require(fleetNodeId.matches(id))
        return read("node_capabilities", JSONObject().put("node", id)).also {
            require(it.getString("node") == id)
        }
    }

    private suspend fun read(tool: String, args: JSONObject): JSONObject {
        val token = session.access("gway:read")
        return withContext(Dispatchers.IO) {
            val doc = JSONObject().put("jsonrpc", "2.0").put("id", 1).put("method", "tools/call")
                .put("params", JSONObject().put("name", tool).put("arguments", args))
            val bytes = doc.toString().toByteArray(Charsets.UTF_8)
            val connection = URL(WATCHTOWER_RESOURCE).openConnection(Proxy.NO_PROXY) as HttpsURLConnection
            try {
                connection.instanceFollowRedirects = false
                connection.useCaches = false
                connection.requestMethod = "POST"
                connection.doOutput = true
                connection.connectTimeout = 5000
                connection.readTimeout = 10000
                connection.setRequestProperty("Authorization", "Bearer $token")
                connection.setRequestProperty("Content-Type", "application/json")
                connection.setRequestProperty("Accept", "application/json, text/event-stream")
                connection.setRequestProperty("MCP-Protocol-Version", "2025-03-26")
                connection.setFixedLengthStreamingMode(bytes.size)
                connection.outputStream.use { it.write(bytes) }
                val status = connection.responseCode
                if (status != 200) throw WatchtowerReadFailure(status)
                require(connection.contentType.orEmpty().startsWith("application/json"))
                val reply = JSONObject(connection.inputStream.use { boundedUtf8(it, 262144) })
                require(reply.getString("jsonrpc") == "2.0" && reply.getInt("id") == 1)
                val result = reply.getJSONObject("result")
                if (result.optBoolean("isError")) throw WatchtowerReadFailure(503)
                result.optJSONObject("structuredContent") ?: run {
                    val content = result.getJSONArray("content")
                    require(content.length() == 1)
                    val entry = content.getJSONObject(0)
                    require(entry.getString("type") == "text")
                    JSONObject(entry.getString("text"))
                }
            } finally { connection.disconnect() }
        }
    }
}
