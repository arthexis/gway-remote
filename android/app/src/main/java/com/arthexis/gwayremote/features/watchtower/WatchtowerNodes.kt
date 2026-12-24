package com.arthexis.gwayremote.features.watchtower

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import com.arthexis.gwayremote.ApiClient
import com.arthexis.gwayremote.GenericResultRenderer
import com.arthexis.gwayremote.features.operations.ModuleNodeContent
import com.arthexis.gwayremote.features.operations.NodeNotificationAction
import com.arthexis.gwayremote.features.operations.ModuleOperationViewModel
import com.arthexis.gwayremote.features.operations.OperationModulePage
import com.arthexis.gwayremote.ui.components.ModuleActions
import com.arthexis.gwayremote.ui.components.ModuleHeader
import com.arthexis.gwayremote.ui.components.ModuleNotice
import com.arthexis.gwayremote.ui.components.ModuleSectionTitle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun WatchtowerNodes(session: WatchtowerSession, localEndpoint: String, localToken: String) {
    val account by session.status.collectAsState()
    if ("gway:read" !in account.scopes) {
        OperationModulePage("system", localEndpoint, localToken)
        return
    }
    val fleet = remember(session) { WatchtowerFleet(session) }
    var nodes by remember(session, account) { mutableStateOf(emptyList<FleetNode>()) }
    var picked by rememberSaveable { mutableStateOf<String?>(null) }
    var refresh by remember { mutableIntStateOf(0) }
    var listBusy by remember { mutableStateOf(true) }
    var listError by remember(session, account) { mutableStateOf<String?>(null) }
    var notificationNodes by remember(account) { mutableStateOf(emptySet<String>()) }
    val selected = nodes.firstOrNull { it.id == picked } ?: nodes.firstOrNull()
    var detail by remember(session, account, selected?.id) { mutableStateOf<JSONObject?>(null) }
    var detailError by remember(session, account, selected?.id) { mutableStateOf<String?>(null) }
    var local by remember(selected?.id, localEndpoint, localToken) { mutableStateOf<String?>(null) }
    var detailBusy by remember(selected?.id) { mutableStateOf(false) }

    LaunchedEffect(session, account, refresh) {
        listBusy = true
        listError = null
        try {
            nodes = fleet.nodes()
            picked = nodes.firstOrNull { it.id == picked }?.id ?: nodes.firstOrNull()?.id
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) {
            nodes = emptyList()
            listError = if (e is WatchtowerAccessException || (e as? WatchtowerReadFailure)?.status in setOf(401, 403)) {
                "Sin permiso para consultar los nodos de Watchtower."
            } else "No se pudo verificar la lista de Watchtower."
        } finally { listBusy = false }
    }
    LaunchedEffect(session, account, refresh) {
        if ("gway:execute" in account.scopes) {
            try { notificationNodes = fleet.notificationNodes() }
            catch (e: CancellationException) { throw e }
            catch (_: Exception) { notificationNodes = emptySet() }
        }
    }
    LaunchedEffect(session, account, selected?.id, refresh, localEndpoint, localToken) {
        val id = selected?.id ?: return@LaunchedEffect
        detailBusy = true
        detail = null
        detailError = null
        local = null
        try {
            detail = fleet.node(id)
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) {
            detailError = if (e is WatchtowerAccessException || (e as? WatchtowerReadFailure)?.status in setOf(401, 403)) {
                "Sin permiso para consultar este nodo."
            } else "No se pudo verificar el detalle del nodo."
        } finally { detailBusy = false }
        // The existing mobile endpoint explicitly routes only gway-001.
        // Never submit its key to Watchtower's tenant API or to another node.
        if (id == "gway-001" && localEndpoint.trimEnd('/') == WATCHTOWER_ISSUER && localToken.isNotBlank()) {
            try {
                val reply = withContext(Dispatchers.IO) {
                    ApiClient(localEndpoint, localToken).request("/api/v1/execute", "status-quick")
                }
                if (reply.optJSONObject("result")?.optString("node") == id) local = reply.toString(2)
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) { /* no result is not an offline claim */ }
        }
    }
    PullToRefreshBox(isRefreshing = listBusy || detailBusy,
        onRefresh = { if (!listBusy && !detailBusy) refresh++ }, modifier = Modifier.fillMaxSize()) {
        com.arthexis.gwayremote.ui.components.ModulePage {
            ModuleHeader("Nodos")
            ModuleNotice(listError, isError = true)
            if (nodes.isEmpty() && !listBusy && listError == null) Text("No hay nodos visibles")
            ModuleActions {
                nodes.forEach { node ->
                    FilterChip(selected = node.id == selected?.id, onClick = { picked = node.id },
                        label = { Text(node.id) })
                }
            }
            selected?.let { node ->
                ModuleSectionTitle("Estado del nodo")
                Text(when (detail?.optString("reachable") ?: node.reachability) {
                    "reachable" -> "Contactado por Watchtower"
                    "offline", "unreachable" -> "Fuera de línea"
                    else -> "Alcance sin verificar"
                })
                ModuleNotice(detailError, isError = true)
                detail?.let { GenericResultRenderer(it.toString(2)) }
                local?.let { ModuleNodeContent(ModuleOperationViewModel.SystemCheck(output = it), localEndpoint, localToken) }
                if (local == null && node.id in notificationNodes && "gway:execute" in account.scopes) {
                    key(account, node.id) {
                        NodeNotificationAction("", "", node.id, origin = "Watchtower") { args ->
                            fleet.notifyNode(node.id, args)
                        }
                    }
                }
                if (local == null && !detailBusy) ModuleNotice("Sin datos de hardware o watchdogs para este nodo.")
            }
        }
    }
}
