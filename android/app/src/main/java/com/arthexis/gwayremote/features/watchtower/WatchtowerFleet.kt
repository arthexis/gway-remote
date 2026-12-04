package com.arthexis.gwayremote.features.watchtower

import com.arthexis.gwayremote.features.deployments.DeploymentAutomation
import com.arthexis.gwayremote.features.deployments.deploymentAutomation


import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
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

internal fun watchtowerCsmsNodes(catalog: JSONObject): Set<String> =
    advertisedWatchtowerNodes(catalog, "ocpp__charger_list", "ocpp", "gway:read")

internal fun advertisedWatchtowerNodes(catalog: JSONObject, operation: String, source: String, scope: String): Set<String> {
    val tools = catalog.getJSONArray("tools")
    require(tools.length() <= 512)
    val rows = (0 until tools.length()).mapNotNull(tools::optJSONObject)
        .filter { it.optString("name") == operation && it.optString("source") == source
            && it.optString("required_scope") == scope && !it.optBoolean("legacy_alias") }
    if (rows.size != 1) return emptySet()
    val nodes = rows.single().optJSONArray("nodes") ?: return emptySet()
    require(nodes.length() <= 256)
    return (0 until nodes.length()).map { nodes.optString(it) }.filter(fleetNodeId::matches).toSet()
}

internal data class WatchtowerDeploymentTarget(
    val node: String, val app: String, val declarationSha: String,
    val automaticStatus: DeploymentAutomation = DeploymentAutomation.Unknown
)
internal data class WatchtowerDeploymentCatalogue(
    val destinations: List<WatchtowerDeploymentTarget>, val unverifiableCount: Int
)

internal fun selectableWatchtowerTargets(
    candidates: List<WatchtowerDeploymentTarget>, localExclusive: Set<String>,
    tracked: Set<String>, mayExecute: Boolean, ledgerReady: Boolean
): List<WatchtowerDeploymentTarget> =
    if (!mayExecute || !ledgerReady) emptyList() else candidates
        .groupBy { it.node }.values.mapNotNull { it.singleOrNull() }
        .filter { it.node !in localExclusive && it.node !in tracked }

private val brokerApp = Regex("[a-z][a-z0-9_]{0,63}")
private val sha = Regex("[a-f0-9]{40}")
private val requestId = Regex("[a-f0-9]{32}")

internal fun watchtowerDeploymentTarget(data: JSONObject, node: String, repository: String): WatchtowerDeploymentTarget? {
    require(data.getString("node") == node && fleetNodeId.matches(node))
    val entries = data.getJSONArray("applications")
    require(entries.length() <= 32)
    val matches = (0 until entries.length()).mapNotNull(entries::optJSONObject).filter {
        // No inference from provider labels or similar repository names.
        (it.opt("alias") as? String) == repository && it.optString("status") == "declared"
    }
    val exact = matches.singleOrNull() ?: return null
    val app = exact.getString("application")
    val revision = exact.getString("revision")
    require(brokerApp.matches(app) && sha.matches(revision))
    return WatchtowerDeploymentTarget(node, app, revision, deploymentAutomation(exact.opt("automatic_status")))
}

/** Deliberately not a generic command client. Screens get only reviewed reads. */
internal class WatchtowerFleet(private val session: WatchtowerSession) {
    suspend fun nodes() = visibleFleetNodes(read("node_list", JSONObject()))

    suspend fun csmsNodes() = watchtowerCsmsNodes(read("mcp_catalog_inspect", JSONObject()))

    suspend fun agentOpsCatalogue(): Pair<Set<String>, Set<String>> {
        val catalog = read("mcp_catalog_inspect", JSONObject())
        return advertisedWatchtowerNodes(catalog, "agentops__status", "agentops", "gway:read") to
            advertisedWatchtowerNodes(catalog, "agentops__submit", "agentops", "gway:execute")
    }

    suspend fun agentOpsStatus(node: String): JSONObject {
        require(fleetNodeId.matches(node))
        return read("agentops__status", JSONObject().put("node", node))
    }

    suspend fun notificationNodes(): Set<String> {
        val catalog = read("mcp_catalog_inspect", JSONObject())
        return advertisedWatchtowerNodes(catalog, "lcd_sound__lcd", "lcd_sound", "gway:execute")
            .intersect(advertisedWatchtowerNodes(catalog, "lcd_sound__sound", "lcd_sound", "gway:execute"))
    }

    suspend fun notifyNode(node: String, message: JSONObject): JSONObject {
        require(fleetNodeId.matches(node) && message.getString("node") == node)
        val lcd = message.optJSONObject("lcd")
        val sound = message.opt("sound") as? String
        val first = lcd?.getString("line1").orEmpty()
        val second = lcd?.getString("line2").orEmpty()
        require((lcd != null && (first.isNotEmpty() || second.isNotEmpty())) || sound != null)
        require(first.length <= 16 && second.length <= 16 && (first + second).all { it.code in 32..126 })
        require(sound == null || sound in setOf("ok", "notice", "attention", "warning", "error", "busy", "critical"))
        require(node in notificationNodes())
        val response = JSONObject().put("origin", "Watchtower").put("destination", node)
        // Execute exactly the fixed operations submitted by the user. If a
        // response is uncertain, never repeat that operation or continue blindly.
        if (lcd != null) {
            call("lcd_sound__lcd", JSONObject().put("node", node).put("action", "show")
                .put("line1", first).put("line2", second).put("seconds", 30), "gway:execute")
            response.put("lcd", "accepted")
        }
        if (sound != null) {
            try {
                call("lcd_sound__sound", JSONObject().put("node", node).put("action", "play")
                    .put("name", sound), "gway:execute")
                response.put("sound", "accepted")
            } catch (e: kotlinx.coroutines.CancellationException) { throw e }
            catch (_: Exception) {
                response.put("sound", "unconfirmed")
            }
        }
        return response
    }

    suspend fun chargers(node: String): JSONObject {
        require(fleetNodeId.matches(node))
        return read("ocpp__charger_list", JSONObject().put("node", node))
    }

    suspend fun csmsDetail(node: String, charger: String, view: String): JSONObject {
        require(fleetNodeId.matches(node) && charger.isNotBlank() && charger.length <= 256)
        val (tool, paged) = when (view) {
            "charger_status" -> "ocpp__charger_status" to false
            "event_list" -> "ocpp__event_list" to true
            "transaction_list" -> "ocpp__transaction_list" to true
            else -> throw IllegalArgumentException("Unsupported read")
        }
        val args = JSONObject().put("node", node).put("charge_point_id", charger)
        if (paged) args.put("limit", 20)
        return read(tool, args).also { reply ->
            val returned = if (paged) reply.optString("charge_point_id")
                           else reply.optJSONObject("charger")?.optString("charge_point_id")
            require(returned == charger) // Never attribute a mismatched reading to the selected charger.
        }
    }

    suspend fun diagnosticLabAvailable(): Boolean =
        diagnosticLabAdvertised(read("mcp_catalog_inspect",JSONObject()))

    suspend fun diagnosticIdentity(): DiagnosticIdentity {
        val token=session.access("gway:read")
        require(diagnosticLabAvailable())
        val result=call("ocpp_controller__diagnostic_identity",
            JSONObject().put("node",DIAGNOSTIC_LAB_NODE),"gway:read",expectedToken=token)
        require(token==session.access("gway:read"))
        return parseDiagnosticIdentity(result)
    }

    suspend fun diagnosticTargets(node: String, charger: String): List<DiagnosticTarget> {
        require(fleetNodeId.matches(node) && diagnosticChargerId.matches(charger))
        val catalog = read("mcp_catalog_inspect", JSONObject())
        if (node !in diagnosticReadNodes(catalog)) return emptyList()
        return parseDiagnosticTargets(read("ocpp_controller__diagnostic_targets",
            JSONObject().put("node", node).put("charger_id", charger)), node, charger)
    }

    suspend fun diagnosticHistory(target: DiagnosticTarget, page: Int, eventPage: Int): DiagnosticHistory {
        require(page in 1..1000 && eventPage in 1..1000)
        return parseDiagnosticHistory(read("ocpp_controller__diagnostic_history",
            target.arguments().put("page", page).put("event_page", eventPage)), target, page, eventPage)
    }

    suspend fun diagnosticAnalysis(target: DiagnosticTarget, digest: String): DiagnosticAnalysis {
        require(diagnosticDigest.matches(digest))
        return parseDiagnosticAnalysis(read("ocpp_controller__diagnostic_analysis",
            target.arguments().put("sha256", digest)), target, digest)
    }

    suspend fun diagnosticProgress(target: DiagnosticTarget,id: String): DiagnosticProgress {
        val catalog=read("mcp_catalog_inspect",JSONObject())
        require(target.node in diagnosticStatusNodes(catalog))
        val args=diagnosticSubmissionArgs(target,id).apply { remove("limit") }
        return parseDiagnosticProgress(read("ocpp_controller__diagnostic_status",args),target,id)
    }

    suspend fun diagnosticCanSubmit(target: DiagnosticTarget): Boolean {
        if ("gway:execute" !in session.status.value.scopes) return false
        return target.node in diagnosticWriteNodes(read("mcp_catalog_inspect", JSONObject()))
    }

    suspend fun diagnosticPreview(target: DiagnosticTarget, id: String): DiagnosticPreview {
        require(diagnosticCanSubmit(target))
        val token = session.access("gway:execute")
        val result = call("ocpp_controller__diagnostic_preview",
            diagnosticSubmissionArgs(target,id), "gway:execute", expectedToken=token)
        return DiagnosticPreview(target,id,parseDiagnosticPreview(result,target,id),token)
    }

    suspend fun diagnosticSubmit(preview: DiagnosticPreview): String {
        require(preview.ready && diagnosticCanSubmit(preview.target))
        return parseDiagnosticSubmission(call("ocpp_controller__diagnostic_submit",
            diagnosticSubmissionArgs(preview.target,preview.id), "gway:execute",
            expectedToken=preview.sessionToken),preview.target,preview.id)
    }

    suspend fun deploymentTargets(repository: String): WatchtowerDeploymentCatalogue {
        require(repository.matches(Regex("[a-z0-9-]{1,64}")))
        val nodes = nodes()
        var unavailable = 0
        val targets = mutableListOf<WatchtowerDeploymentTarget>()
        for (batch in nodes.chunked(3)) {
            val outcomes = coroutineScope {
                batch.map { item -> async {
                    try {
                        val discovery = read("node_deploy_discovery", JSONObject().put("node", item.id))
                        true to watchtowerDeploymentTarget(discovery, item.id, repository)
                    } catch (e: CancellationException) { throw e }
                    catch (_: Exception) { false to null }
                } }.awaitAll()
            }
            for ((known, target) in outcomes) {
                if (!known) unavailable++
                if (target != null) targets += target
            }
        }
        return WatchtowerDeploymentCatalogue(targets, unavailable)
    }

    suspend fun deploy(target: WatchtowerDeploymentTarget, id: String): JSONObject {
        require(fleetNodeId.matches(target.node) &&
            brokerApp.matches(target.app) && requestId.matches(id))
        val caller = session.access("gway:execute")
        val args = JSONObject().put("node", target.node).put("application", target.app)
        val preview = read("node_deploy_preview", args)
        require(preview.getString("status") == "eligible" && preview.getString("node") == target.node &&
            preview.getString("application") == target.app && preview.getString("revision") == target.declarationSha)
        // Access was already checked before the probe; do not reuse the
        // captured bearer if the user disconnected or switched accounts.
        require(caller == session.access("gway:execute"))
        return call("node_deploy", args.put("request_id", id), "gway:execute").also {
            require(it.getString("node") == target.node && it.getString("application") == target.app &&
                it.getString("request_id") == id)
        }
    }

    suspend fun deploymentStatus(node: String, app: String, id: String): JSONObject {
        require(fleetNodeId.matches(node) && brokerApp.matches(app) && requestId.matches(id))
        return call("node_deploy_status", JSONObject().put("node", node).put("application", app)
            .put("request_id", id), "gway:execute").also {
            require(it.getString("node") == node && it.getString("application") == app && it.getString("request_id") == id)
        }
    }

    suspend fun node(id: String): JSONObject {
        require(fleetNodeId.matches(id))
        return read("node_capabilities", JSONObject().put("node", id)).also {
            require(it.getString("node") == id)
        }
    }

    private suspend fun read(tool: String, args: JSONObject): JSONObject = call(tool, args, "gway:read")

    private suspend fun call(tool: String, args: JSONObject, scope: String, expectedToken: String? = null): JSONObject {
        val token = session.access(scope)
        require(expectedToken == null || expectedToken == token)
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
