package com.arthexis.gwayremote.features.operations

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.unit.dp
import com.arthexis.gwayremote.ApiClient
import com.arthexis.gwayremote.features.watchtower.WatchtowerFleet
import com.arthexis.gwayremote.features.watchtower.WatchtowerSession
import com.arthexis.gwayremote.features.watchtower.fleetNodeId
import com.arthexis.gwayremote.ui.components.ModuleSectionTitle
import kotlinx.coroutines.*
import org.json.JSONObject
import java.time.Instant

private data class LiveAgentNode(
    val status: JSONObject?,
    val mayExecute: Boolean?,
    val seen: Instant = Instant.now(),
    val offline: Boolean = false,
)

@Composable
internal fun AgentNodeHealthSection(
    localStatus: JSONObject?, loading: Boolean,
    endpoint: String, token: String,
    watchtower: WatchtowerSession?, refresh: Int,
) {
    val account = if (watchtower == null) null else watchtower.status.collectAsState().value
    var remote by remember(watchtower, account) { mutableStateOf(emptyMap<String, LiveAgentNode>()) }
    var checking by remember(watchtower, account, refresh) {
        mutableStateOf(account?.scopes?.contains("gway:read") == true)
    }
    var catalogUnknown by remember(watchtower, account) { mutableStateOf(false) }
    var local by remember(endpoint, token) { mutableStateOf<Pair<String, LiveAgentNode>?>(null) }
    var now by remember { mutableStateOf(Instant.now()) }
    LaunchedEffect(Unit) {
        while (true) { delay(30_000); now = Instant.now() }
    }
    LaunchedEffect(watchtower, account, refresh) {
        if (watchtower == null || account == null || "gway:read" !in account.scopes) return@LaunchedEffect
        checking = true
        try {
            val fleet = WatchtowerFleet(watchtower)
            val (nodes, executeNodes) = fleet.agentOpsCatalogue()
            val offline = try {
                fleet.nodes().filter { it.reachability in setOf("offline", "unreachable") }.map { it.id }.toSet()
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) { emptySet() }
            val rows = mutableMapOf<String, LiveAgentNode>()
            // The remaining advertised nodes stay visible with unknown health; never
            // turn a large catalog into an unbounded series of status requests.
            val targets = nodes.sorted()
            for (id in targets.drop(24)) rows[id] = LiveAgentNode(null, null)
            for (batch in targets.take(24).chunked(3)) {
                rows += coroutineScope {
                    batch.map { id -> async {
                        val mayExecute = "gway:execute" in account.scopes && id in executeNodes
                        val snapshot = if (id in offline) null else try {
                            fleet.agentOpsStatus(id)
                        } catch (e: CancellationException) { throw e }
                        catch (_: Exception) { null }
                        id to LiveAgentNode(snapshot, mayExecute, offline = id in offline)
                    } }.awaitAll()
                }
            }
            remote = rows
            now = Instant.now()
            catalogUnknown = false
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) { catalogUnknown = true }
        finally { checking = false }
    }
    LaunchedEffect(localStatus, loading, endpoint, token) {
        if (localStatus == null || loading || endpoint.isBlank() || token.isBlank()) return@LaunchedEffect
        try {
            val identity = withContext(Dispatchers.IO) {
                ApiClient(endpoint, token).request("/api/v1/execute", "status-quick")
                    .getJSONObject("result")
            }
            val node = identity.getString("node")
            require(fleetNodeId.matches(node))
            val access = when (identity.optString("mobile_access")) {
                "execute" -> true
                "read" -> false
                else -> null
            }
            local = node to LiveAgentNode(localStatus, access)
            now = Instant.now()
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) { local = null }
    }

    ModuleSectionTitle("Disponibilidad de AgentOps")
    val rows = local?.let { (node, snapshot) ->
        // Prefer the explicitly attested fleet read. Local data fills a gap only for the
        // verified node actually serving this mobile API, never a named coordination member.
        if (node in remote) remote else remote + (node to snapshot)
    } ?: remote
    if (rows.isEmpty()) Text(
        if (checking || loading) "Consultando nodos…" else "Sin nodos de AgentOps verificados",
        style = MaterialTheme.typography.bodySmall,
    )
    if (catalogUnknown) Text("No se pudo verificar el catálogo de Watchtower.",
        style = MaterialTheme.typography.bodySmall)
    for ((node, snapshot) in rows.toSortedMap()) {
        val aged = !snapshot.seen.plusSeconds(120).isAfter(now) ||
            if (node in remote) checking || catalogUnknown else loading || localStatus == null
        val result = agentNodeHealth(snapshot.status, snapshot.mayExecute, now,
            offline = snapshot.offline, stale = aged)
        val color = when (result.availability) {
            AgentNodeAvailability.USABLE -> MaterialTheme.colorScheme.primary
            AgentNodeAvailability.BLOCKED -> MaterialTheme.colorScheme.error
            AgentNodeAvailability.UNKNOWN -> MaterialTheme.colorScheme.onSurfaceVariant
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(node, style = MaterialTheme.typography.labelMedium)
            Column {
                Text(result.label, color = color, style = MaterialTheme.typography.labelMedium)
                if (result.running) Text("Ejecución en curso confirmada",
                    style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}
