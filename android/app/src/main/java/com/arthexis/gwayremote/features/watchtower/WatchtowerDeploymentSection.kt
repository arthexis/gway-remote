package com.arthexis.gwayremote.features.watchtower

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.platform.LocalContext
import com.arthexis.gwayremote.SecretStore
import com.arthexis.gwayremote.features.deployments.DeploymentAutomationMark
import com.arthexis.gwayremote.ui.components.ModuleNotice
import com.arthexis.gwayremote.ui.components.ModuleSectionTitle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.util.UUID

private val brokerJobLock = Any()

internal fun existingWatchtowerDeployment(secrets: SecretStore, repository: String, node: String): Boolean =
    synchronized(brokerJobLock) {
        val raw = secrets.watchtowerDeploymentJobs
        raw.isNotBlank() && JSONObject(raw).has("$repository/$node")
    }


/** Separate from the legacy appliance Actions route. Only exact live node-owned
 * declarations and the existing Watchtower execution scope admit this route. */
@Composable
internal fun WatchtowerDeploymentSection(
    session: WatchtowerSession, repository: String, refresh: Int,
    localExclusive: Set<String>, localNode: String,
    onBrokerLocalHold: (Boolean?) -> Unit
) {
    val account by session.status.collectAsState()
    val context = LocalContext.current
    val secrets = remember(context) { SecretStore(context.applicationContext) }
    val fleet = remember(session) { WatchtowerFleet(session) }
    val scope = rememberCoroutineScope()
    if ("gway:read" !in account.scopes) {
        ModuleNotice("Conecta Watchtower para comprobar otros destinos.")
        return
    }
    var candidates by remember(account, repository) { mutableStateOf(emptyList<WatchtowerDeploymentTarget>()) }
    var selected by remember(account, repository) { mutableStateOf(emptySet<String>()) }
    var failures by remember(account, repository) { mutableIntStateOf(0) }
    var busy by remember(account, repository) { mutableStateOf(true) }
    var submitting by remember(account, repository) { mutableStateOf(false) }
    var pendingNodes by remember(account, repository) { mutableStateOf(emptySet<String>()) }
    var ledgerReady by remember(repository) { mutableStateOf(false) }
    var confirmationTargets by remember(account, repository) { mutableStateOf(emptyList<WatchtowerDeploymentTarget>()) }
    var notice by remember(account, repository) { mutableStateOf<String?>(null) }
    var jobs by remember(repository) { mutableStateOf(JSONObject()) }
    var states by remember(repository) { mutableStateOf(emptyMap<String, String>()) }
    val mayExecute = "gway:execute" in account.scopes
    LaunchedEffect(account, repository, refresh) {
        busy = true
        try {
            val saved = withContext(Dispatchers.IO) {
                val raw = secrets.watchtowerDeploymentJobs
                if (raw.isBlank()) JSONObject() else JSONObject(raw)
            }
            jobs = saved
            ledgerReady = true
            val result = fleet.deploymentTargets(repository)
            candidates = result.destinations
            failures = result.unverifiableCount
            selected = selected.intersect(candidates.map { it.node }.toSet())
            notice = null
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) {
            candidates = emptyList()
            notice = "No se pudieron comprobar los destinos de Watchtower."
        } finally { busy = false }
    }
    val tracked = candidates.filter { jobs.optJSONObject("$repository/${it.node}") != null }.map { it.node }.toSet()
    LaunchedEffect(account, repository, candidates, jobs, refresh) {
        if (!mayExecute || tracked.isEmpty()) return@LaunchedEffect
        while (true) {
            val observed = mutableMapOf<String, String>()
            for (target in candidates.filter { it.node in tracked }) {
                val saved = jobs.optJSONObject("$repository/${target.node}") ?: continue
                if (saved.optString("app") != target.app) continue
                try {
                    val result = fleet.deploymentStatus(target.node, target.app, saved.getString("id"))
                    observed[target.node] = result.getJSONObject("result").getString("state")
                } catch (e: CancellationException) { throw e }
                catch (_: Exception) { observed[target.node] = "unconfirmed" }
            }
            states = observed
            if (observed.isNotEmpty() && observed.values.all { it in setOf("succeeded", "failed") }) break
            delay(8000)
        }
    }
    SideEffect {
        onBrokerLocalHold(if (ledgerReady)
            jobs.has("$repository/$localNode") || localNode in pendingNodes else null)
    }
    val visible = candidates.filter { it.node !in localExclusive || it.node in tracked }
    val selectable = selectableWatchtowerTargets(visible, localExclusive, tracked, mayExecute, ledgerReady)
    val allowed = selected.intersect(selectable.map { it.node }.toSet())
    HorizontalDivider()
    ModuleSectionTitle("Por Watchtower")
    if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
    ModuleNotice(notice, isError = true)
    if (!busy && notice == null && visible.isEmpty()) Text("Sin destinos adicionales declarados.")
    if (failures > 0) ModuleNotice("Sin evidencia de despliegue en $failures nodos.")
    if (visible.isNotEmpty()) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Spacer(Modifier.weight(1f))
            Text("Auto", Modifier.width(44.dp), style = MaterialTheme.typography.labelSmall)
            Spacer(Modifier.width(48.dp))
        }
    }
    for (candidate in visible) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(candidate.node)
                Text("Revisión declarada: " + candidate.declarationSha.take(12), style = MaterialTheme.typography.bodySmall)
                val phase = states[candidate.node]
                if (candidate.node in tracked) Text(when (phase) {
                    "accepted" -> "En cola"
                    "running" -> "En curso"
                    "succeeded" -> "Completado"
                    "failed" -> "Falló"
                    else -> "Resultado sin confirmar"
                })
                if (phase in setOf("succeeded", "failed")) TextButton(onClick = {
                    val key = "$repository/${candidate.node}"
                    val original = jobs.optJSONObject(key)?.optString("id")
                    scope.launch {
                        try {
                            jobs = withContext(Dispatchers.IO) { synchronized(brokerJobLock) {
                                val latest = JSONObject(secrets.watchtowerDeploymentJobs)
                                if (original != null && latest.optJSONObject(key)?.optString("id") == original) {
                                    latest.remove(key)
                                    secrets.watchtowerDeploymentJobs = latest.toString()
                                }
                                latest
                            } }
                        } catch (e: CancellationException) { throw e }
                        catch (_: Exception) { notice = "No se pudo cerrar el seguimiento." }
                    }
                }) { Text("Cerrar seguimiento") }
            }
            DeploymentAutomationMark(candidate.automaticStatus)
            Checkbox(checked = candidate.node in allowed, enabled = mayExecute && !busy && !submitting &&
                candidate in selectable && ledgerReady, onCheckedChange = { on ->
                selected = if (on) selected + candidate.node else selected - candidate.node
            })
        }
    }
    fun submitReviewedTargets(batch: List<WatchtowerDeploymentTarget>) {
        scope.launch {
            try {
                val prepared = withContext(Dispatchers.IO) { synchronized(brokerJobLock) {
                    // Re-read the durable request ledger and reserve every ID
                    // before starting any network mutation. Never reuse an ID
                    // or clear a possibly running request on reconnect.
                    val raw = secrets.watchtowerDeploymentJobs
                    val document = if (raw.isBlank()) JSONObject() else JSONObject(raw)
                    require(document.length() + batch.size <= 96)
                    val requests = batch.map { target ->
                        val key = "$repository/${target.node}"
                        require(!document.has(key))
                        val id = UUID.randomUUID().toString().replace("-", "")
                        document.put(key, JSONObject().put("id", id).put("app", target.app))
                        target to id
                    }
                    secrets.watchtowerDeploymentJobs = document.toString()
                    document to requests
                } }
                jobs = prepared.first
                selected = emptySet()
                for ((target, id) in prepared.second) {
                    try {
                        val ack = fleet.deploy(target, id)
                        states = states + (target.node to ack.optString("status"))
                    } catch (e: CancellationException) { throw e }
                    catch (_: Exception) {
                        states = states + (target.node to "unconfirmed")
                    }
                }
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) { notice = "No se pudo reservar el envío. No se reintentó." }
            finally { pendingNodes = emptySet(); submitting = false }
        }
    }
    val canReview = ledgerReady && mayExecute && !busy && !submitting
    if (allowed.isNotEmpty()) Button(
        enabled = canReview,
        onClick = { confirmationTargets = selectable.filter { it.node in allowed } }
    ) { Text("Revisar despliegue por Watchtower (${allowed.size})") }
    if (confirmationTargets.isNotEmpty()) {
        val reviewed = confirmationTargets
        AlertDialog(
            onDismissRequest = { confirmationTargets = emptyList() },
            title = { Text("Confirmar despliegue por Watchtower") },
            text = {
                Column {
                    Text(repository)
                    for (target in reviewed) Text("${target.node} · ${target.declarationSha.take(12)}")
                    Text("Se volverán a verificar los permisos y la revisión antes del envío.")
                }
            },
            dismissButton = { TextButton(onClick = { confirmationTargets = emptyList() }) { Text("Cancelar") } },
            confirmButton = {
                TextButton(
                    enabled = canReview && reviewed.all { it in selectable && it.node in allowed },
                    onClick = {
                        if (!canReview || reviewed.any { it !in selectable || it.node !in allowed }) return@TextButton
                        confirmationTargets = emptyList()
                        pendingNodes = reviewed.map { it.node }.toSet()
                        submitting = true
                        submitReviewedTargets(reviewed)
                    }
                ) { Text("Desplegar por Watchtower") }
            }
        )
    }
}
