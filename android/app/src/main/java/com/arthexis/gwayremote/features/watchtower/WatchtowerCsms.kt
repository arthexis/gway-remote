package com.arthexis.gwayremote.features.watchtower

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.arthexis.gwayremote.GenericResultRenderer
import com.arthexis.gwayremote.csmsReceiveTime
import com.arthexis.gwayremote.features.operations.OperationModulePage
import com.arthexis.gwayremote.ui.components.ModuleActions
import com.arthexis.gwayremote.ui.components.ModuleHeader
import com.arthexis.gwayremote.ui.components.ModuleLoading
import com.arthexis.gwayremote.ui.components.ModuleNotice
import com.arthexis.gwayremote.ui.components.ModulePage
import kotlinx.coroutines.CancellationException
import org.json.JSONObject

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun WatchtowerCsms(session: WatchtowerSession, localEndpoint: String, localToken: String) {
    val account by session.status.collectAsState()
    if ("gway:read" !in account.scopes) {
        OperationModulePage("csms", localEndpoint, localToken)
        return
    }
    val fleet = remember(session) { WatchtowerFleet(session) }
    var sites by remember(account) { mutableStateOf(emptySet<String>()) }
    var chosen by rememberSaveable { mutableStateOf<String?>(null) }
    var refresh by remember { mutableIntStateOf(0) }
    var discoveryBusy by remember { mutableStateOf(true) }
    var discoveryError by remember(account) { mutableStateOf<String?>(null) }
    var localReport by rememberSaveable { mutableStateOf(false) }
    val selected = chosen?.takeIf { it in sites } ?: sites.sorted().firstOrNull()
    LaunchedEffect(account, refresh) {
        discoveryBusy = true
        try {
            sites = fleet.csmsNodes()
            chosen = chosen?.takeIf { it in sites } ?: sites.sorted().firstOrNull()
            discoveryError = null
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) {
            sites = emptySet()
            discoveryError = csmsReadError(e)
        } finally { discoveryBusy = false }
    }
    if (localReport && selected == "gway-001" && localEndpoint.trimEnd('/') == WATCHTOWER_ISSUER) {
        androidx.activity.compose.BackHandler { localReport = false }
        Column {
            TextButton(onClick = { localReport = false }) { Text("Volver a las instalaciones") }
            OperationModulePage("csms", localEndpoint, localToken)
        }
        return
    }
    PullToRefreshBox(isRefreshing = discoveryBusy,
        onRefresh = { if (!discoveryBusy) refresh++ }, modifier = Modifier.fillMaxSize()) {
        ModulePage {
            ModuleHeader("OCPP CSMS")
            key(account, refresh) { DiagnosticLabEntry(fleet, refresh) }
            ModuleActions {
                sites.sorted().forEach { node ->
                    FilterChip(selected = selected == node, onClick = { chosen = node; localReport = false },
                        label = { Text(node) })
                }
            }
            ModuleNotice(discoveryError, isError = true)
            if (!discoveryBusy && discoveryError == null && sites.isEmpty()) {
                Text("No hay instalaciones CSMS visibles para el vínculo actual.")
            }
            if (selected != null) key(account, selected) {
                Text("Nodo: " + selected, style = MaterialTheme.typography.titleSmall)
                CsmsNodeEvidence(fleet, selected, refresh)
                if (selected == "gway-001" && localEndpoint.trimEnd('/') == WATCHTOWER_ISSUER && localToken.isNotBlank()) {
                    TextButton(onClick = { localReport = true }) { Text("Alertas e informe RFID del nodo local") }
                } else {
                    ModuleNotice("Watchtower no ofrece aquí el informe RFID ni la clasificación de alertas.")
                }
            }
        }
    }
}

private fun csmsReadError(error: Exception) =
    when ((error as? WatchtowerReadFailure)?.status) {
        401, 403 -> "Watchtower no autorizó la consulta para este nodo."
        404 -> "No hay una ruta CSMS disponible para este nodo."
        else -> "No se pudo verificar la evidencia de este nodo."
    }

@Composable
private fun CsmsNodeEvidence(fleet: WatchtowerFleet, node: String, refresh: Int) {
    var snapshot by remember { mutableStateOf<JSONObject?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(true) }
    var charger by remember { mutableStateOf<String?>(null) }
    var view by remember { mutableStateOf("charger_status") }
    var records by remember(charger, view, refresh) { mutableStateOf<JSONObject?>(null) }
    var detailError by remember(charger, view, refresh) { mutableStateOf<String?>(null) }
    var reading by remember(charger, view, refresh) { mutableStateOf(false) }
    LaunchedEffect(node, refresh) {
        loading = true
        snapshot = null
        error = null
        try { snapshot = fleet.chargers(node) }
        catch (e: CancellationException) { throw e }
        catch (e: Exception) { error = csmsReadError(e); charger = null }
        finally { loading = false }
    }
    val rows = snapshot?.optJSONArray("chargers")
    val chargers = (0 until (rows?.length() ?: 0)).mapNotNull { rows?.optJSONObject(it) }
    val active = charger?.takeIf { id -> chargers.any { it.optString("charge_point_id") == id } }
    LaunchedEffect(active, view, refresh) {
        if (active != null && view != "diagnostics") {
            reading = true
            try { records = fleet.csmsDetail(node, active, view) }
            catch (e: CancellationException) { throw e }
            catch (e: Exception) { detailError = csmsReadError(e) }
            finally { reading = false }
        }
    }
    ModuleLoading(loading)
    ModuleNotice(error, isError = true)
    snapshot?.let { result ->
        Text("Servidor: " + result.optString("server", "Sin datos"))
        if (chargers.isEmpty()) Text("No hay cargadores registrados en la evidencia disponible.")
    }
    chargers.forEach { row ->
        val id = row.optString("charge_point_id")
        if (id.isBlank()) return@forEach
        OutlinedCard(modifier = Modifier.fillMaxWidth(), onClick = { charger = id; view = "charger_status" }) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(id, style = MaterialTheme.typography.titleSmall)
                Text(listOf("derived_status", "status", "error_code").mapNotNull { row.opt(it) as? String }
                    .distinct().joinToString(" · ").ifBlank { "Sin estado registrado" })
            }
        }
    }
    if (active != null) {
        Text(active, style = MaterialTheme.typography.titleMedium)
        ModuleActions {
            listOf("charger_status" to "Estado", "event_list" to "Eventos", "transaction_list" to "Transacciones",
                "diagnostics" to "Diagnósticos")
                .forEach { (key, label) ->
                    FilterChip(selected = view == key, onClick = { view = key }, label = { Text(label) })
                }
        }
        if (view == "diagnostics") {
            key(node, active) { WatchtowerDiagnostics(fleet, node, active, refresh) }
            return
        }
        ModuleLoading(reading)
        ModuleNotice(detailError, isError = true)
        records?.let { result ->
            if (view == "charger_status") GenericResultRenderer(result.toString(2))
            else {
                val items = result.optJSONArray("items")
                if (items == null || items.length() == 0) Text("No hay registros para este cargador.")
                for (index in 0 until (items?.length() ?: 0)) {
                    val item = items?.optJSONObject(index) ?: continue
                    OutlinedCard(Modifier.fillMaxWidth()) {
                        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            if (view == "event_list") {
                                Text(item.optString("action"), style = MaterialTheme.typography.titleSmall)
                                (item.opt("received_at") as? String)?.let { Text("Recibido: " + csmsReceiveTime(it)) }
                                (item.opt("charger_timestamp") as? String)?.let { Text("Hora del cargador: " + csmsReceiveTime(it)) }
                                (item.opt("direction") as? String)?.let { Text("Dirección: " + it) }
                            } else {
                                Text("Transacción " + item.optString("transaction_id"), style = MaterialTheme.typography.titleSmall)
                                Text(item.optString("state"))
                                (item.opt("started_at") as? String)?.let { Text("Inicio: " + csmsReceiveTime(it)) }
                            }
                            var expanded by remember(item) { mutableStateOf(false) }
                            TextButton(onClick = { expanded = !expanded }) {
                                Text(if (expanded) "Ocultar detalle" else "Ver detalle")
                            }
                            if (expanded) GenericResultRenderer(item.toString(2))
                        }
                    }
                }
            }
        }
    }
}
