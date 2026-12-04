package com.arthexis.gwayremote.features.deployments

import com.arthexis.gwayremote.*
import com.arthexis.gwayremote.features.watchtower.WatchtowerSession
import com.arthexis.gwayremote.features.watchtower.WatchtowerDeploymentSection
import com.arthexis.gwayremote.features.watchtower.existingWatchtowerDeployment
import com.arthexis.gwayremote.ui.components.ModuleLoading
import com.arthexis.gwayremote.ui.components.ModuleNotice
import com.arthexis.gwayremote.ui.components.ModuleActions
import com.arthexis.gwayremote.ui.components.ModuleSectionTitle

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.toggleable
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.ui.Alignment
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import com.arthexis.gwayremote.ui.components.ModulePage
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTagsAsResourceId
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import org.json.JSONObject
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.Locale
import java.util.UUID

private const val LOCAL_APPLIANCE_NODE = "gway-001"

internal fun applianceExclusiveNodes(
    destinations: List<MobileDeploymentDestination>, localCheckKnown: Boolean, localRequestTracked: Boolean
): Set<String> = destinations.filter { it.eligible }.map { it.node }.toSet() +
    (if (!localCheckKnown || localRequestTracked) setOf(LOCAL_APPLIANCE_NODE) else emptySet())

internal data class MobileDeploymentDestination(
    val node: String, val installed: String?, val automatic: Boolean, val eligible: Boolean,
    val automaticStatus: DeploymentAutomation = DeploymentAutomation.Unknown
)

internal fun readMobileDeploymentDestinations(response: JSONObject): List<MobileDeploymentDestination> {
    val rows = response.getJSONArray("nodes")
    return (0 until rows.length()).mapNotNull { index ->
        val row = rows.optJSONObject(index) ?: return@mapNotNull null
        val id = row.optString("node")
        // This workflow currently admits only the local appliance. An unknown
        // identifier is never selectable even if a payload labels it eligible.
        if (id != LOCAL_APPLIANCE_NODE) return@mapNotNull null
        MobileDeploymentDestination(id,
            (row.opt("installed_sha") as? String)?.takeIf { it.matches(Regex("[a-f0-9]{40}")) },
            row.optBoolean("automatic"), row.optBoolean("eligible"),
            deploymentAutomation(row.opt("automatic_status")))
    }.distinctBy { it.node }
}

internal enum class DeploymentAutomation(val description: String) {
    Automatic("Despliegue automático verificado"),
    ManualOnly("Solo despliegue manual"),
    Unknown("Despliegue automático no verificado")
}

internal fun deploymentAutomation(value: Any?): DeploymentAutomation = when (value) {
    "automatic" -> DeploymentAutomation.Automatic
    "manual_only" -> DeploymentAutomation.ManualOnly
    else -> DeploymentAutomation.Unknown
}

/** Read-only evidence, not a toggle or a deployment grant. */
@Composable
internal fun DeploymentAutomationMark(status: DeploymentAutomation) {
    Box(Modifier.width(44.dp).semantics(mergeDescendants = true) {
        contentDescription = status.description
    }, contentAlignment = Alignment.CenterStart) {
        if (status == DeploymentAutomation.Unknown) Text("?")
        else Checkbox(checked = status == DeploymentAutomation.Automatic,
            onCheckedChange = null, enabled = false)
    }
}

@Composable
private fun DeploymentRevisionText(label: String, revision: String?, showLabel: Boolean = false) {
    val full = revision?.takeIf { it.matches(Regex("[a-f0-9]{40}")) }
    val value = full?.take(12) ?: "Sin datos"
    Text((if (showLabel) "$label: " else "") + value,
        Modifier.semantics { contentDescription = "$label: ${full ?: value}" })
}

@Composable
internal fun DeploymentRepositorySummary(availableSha: String?, updatedAt: String?) {
    Surface(
        color = MaterialTheme.colorScheme.surfaceContainerHigh,
        shape = MaterialTheme.shapes.small,
        modifier = Modifier.fillMaxWidth().testTag("rc-deploy-revision-summary")
    ) {
        Column(
            Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp)
        ) {
            DeploymentRevisionText("Revisión disponible", availableSha, showLabel = true)
            updatedAt?.takeIf { it.isNotBlank() }?.let { raw ->
                val date = runCatching {
                    DateTimeFormatter.ofLocalizedDateTime(FormatStyle.SHORT)
                        .withLocale(Locale.getDefault()).withZone(ZoneId.systemDefault())
                        .format(Instant.parse(raw))
                }.getOrDefault(raw)
                Text("Actualizada: $date", style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}

/** Selection never dispatches. The admitted appliance checks exact scope again. */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalComposeUiApi::class)
@Composable
internal fun DeploymentsPanel(endpoint: String, token: String, watchtower: WatchtowerSession? = null) {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("deployment-follow", 0) }
    val model: DeploymentsViewModel = viewModel()
    val repository = remember { DeploymentsRepository() }
    val secrets = remember(context) { SecretStore(context.applicationContext) }
    val restoredId = prefs.getString("request_id", "").orEmpty()
    var selected by remember(endpoint, token) { mutableStateOf<String?>(null) }
    var refresh by remember { mutableIntStateOf(0) }
    LaunchedEffect(endpoint, token, restoredId) { model.connect(endpoint, token, restoredId) }
    val repositories = remember(model.overview) {
        val rows = model.overview?.optJSONArray("targets")
        (0 until (rows?.length() ?: 0)).mapNotNull { index ->
            val row = rows?.optJSONObject(index) ?: return@mapNotNull null
            val target = row.optString("name")
            val fullName = row.optString("repository")
            if (!target.matches(Regex("[a-z0-9-]{1,64}")) || fullName.isBlank()) null else target to fullName
        }.toMap()
    }
    val target = selected?.takeIf { it in repositories } ?: repositories.keys.firstOrNull()
    var view by remember(endpoint, token, target) { mutableStateOf<JSONObject?>(null) }
    var loading by remember(endpoint, token, target) { mutableStateOf(target != null) }
    var error by remember(endpoint, token, target) { mutableStateOf<String?>(null) }
    var checked by remember(endpoint, token, target) { mutableStateOf<Set<String>>(emptySet()) }
    var initialized by remember(endpoint, token, target) { mutableStateOf(false) }
    LaunchedEffect(endpoint, token, target, refresh) {
        if (target == null || endpoint.isBlank() || token.isBlank()) return@LaunchedEffect
        loading = true
        error = null
        try {
            val next = repository.destinations(endpoint, token, target)
            require(next.optString("target") == target)
            val destinations = readMobileDeploymentDestinations(next)
            checked = if (initialized) checked.intersect(destinations.filter { it.eligible }.map { it.node }.toSet())
                else destinations.filter { it.automatic && it.eligible }.map { it.node }.toSet()
            initialized = true
            view = next
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) {
            view = null
            error = "No se pudieron verificar los destinos de este repositorio."
        } finally { loading = false }
    }
    val destinations = view?.let(::readMobileDeploymentDestinations).orEmpty()
    val hasLocalConnection = endpoint.isNotBlank() && token.isNotBlank()
    val localCheckKnown = !hasLocalConnection || (!loading && view != null && error == null)
    val localExclusive = applianceExclusiveNodes(destinations, localCheckKnown,
        model.busy || restoredId.isNotBlank() || model.requestId.isNotBlank())
    var brokerLocalHold by remember(target) { mutableStateOf<Boolean?>(null) }
    LaunchedEffect(target, refresh) {
        brokerLocalHold = target?.let { selectedRepo ->
            withContext(Dispatchers.IO) {
                runCatching { existingWatchtowerDeployment(secrets, selectedRepo, LOCAL_APPLIANCE_NODE) }
                    .getOrNull()
            }
        }
    }
    val choices = checked.intersect(destinations.filter { it.eligible }.map { it.node }.toSet())
    val follow = model.follow?.takeIf { it.optString("target") == target }
    val requestActive = model.requestId.isNotBlank() && model.follow?.optString("state") != "completed"
    val allowed = !loading && !model.busy && !requestActive && model.requestId.isBlank() && target != null &&
        choices.size == 1 && hasLocalConnection && brokerLocalHold == false

    PullToRefreshBox(isRefreshing = loading, onRefresh = {
        if (!loading && !model.busy) {
            model.refresh()
            refresh++
        }
    }) {
        ModulePage {
            if (endpoint.isBlank() || token.isBlank()) {
                ModuleNotice("Configura la API antes de desplegar.")
            }
            DeploymentRepositoryDropdown(
                repositories = repositories,
                target = target,
                busy = model.busy,
                onSelect = { selected = it }
            )
            view?.let { overview ->
                DeploymentRepositorySummary(
                    overview.opt("available_sha") as? String,
                    overview.opt("updated_at") as? String
                )
            }
            ModuleLoading(loading)
            ModuleNotice(error ?: model.error, isError = true)
            ModuleSectionTitle("Destinos de despliegue")
            val localRows = destinations.filter { it.eligible || model.requestId.isNotBlank() }
            ModuleSectionTitle("Por instalador local")
            if (!loading && view != null && localRows.isEmpty()) Text("Sin destinos para este repositorio")
            if (brokerLocalHold == true) ModuleNotice("Cierra primero el seguimiento de este nodo por Watchtower.")
            if (localRows.isNotEmpty()) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("Nodo", Modifier.weight(1f))
                    Text("Revisión", Modifier.weight(1.25f)
                        .semantics { contentDescription = "Revisión instalada" })
                    Text("Auto", Modifier.width(44.dp), style = MaterialTheme.typography.labelSmall)
                    Text("Seleccionar", style = MaterialTheme.typography.labelSmall)
                }
                for (destination in localRows) {
                    HorizontalDivider()
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(destination.node)
                        }
                        Column(Modifier.weight(1.25f)) {
                            val followRows = follow?.optJSONArray("repositories")
                            val row = (0 until (followRows?.length() ?: 0)).firstNotNullOfOrNull { index ->
                                followRows?.optJSONObject(index)?.takeIf { it.optString("name") == target }
                            }
                            val revision = (row?.opt("installed_sha") as? String) ?: destination.installed
                            DeploymentRevisionText("Revisión instalada", revision)
                            if (follow?.optString("node") == destination.node) {
                                val state = when (row?.optString("state") ?: follow.optString("state")) {
                                    "queued", "waiting", "pending" -> "En cola"
                                    "running", "in_progress" -> "En curso"
                                    "completed" -> when (row?.optString("conclusion") ?: follow.optString("conclusion")) {
                                        "success" -> "Completado"
                                        "failure", "cancelled", "timed_out" -> "Falló"
                                        else -> "Sin resultado de instalación"
                                    }
                                    else -> "Solicitud sin confirmar"
                                }
                                Text(state, style = MaterialTheme.typography.labelSmall)
                                if (state == "Falló") {
                                    row?.optJSONArray("diagnostic_tail")?.let { evidence ->
                                        for (index in 0 until minOf(4, evidence.length())) {
                                            Text(evidence.optString(index), style = MaterialTheme.typography.bodySmall)
                                        }
                                    }
                                }
                            }
                        }
                        DeploymentAutomationMark(destination.automaticStatus)
                        Checkbox(destination.node in choices, onCheckedChange = { include ->
                            checked = if (include) checked + destination.node else checked - destination.node
                        }, enabled = destination.eligible && !loading && !model.busy && brokerLocalHold == false,
                            modifier = Modifier.testTag("rc-deploy-node-" + destination.node)
                                .semantics { testTagsAsResourceId = true })
                    }
                }
                TextButton(enabled = !loading && !model.busy && brokerLocalHold == false, onClick = {
                    checked = destinations.filter { it.automatic && it.eligible }.map { it.node }.toSet()
                }) { Text("Usar destinos predeterminados") }
            }
            Button(onClick = {
                if (allowed && brokerLocalHold == false) {
                    val repo = requireNotNull(target)
                    val node = choices.single()
                    // Recheck the durable Watchtower receipt before dispatch.
                    val held = runCatching { existingWatchtowerDeployment(secrets, repo, node) }.getOrNull()
                    if (held != false) {
                        brokerLocalHold = held
                        return@Button
                    }
                    val id = UUID.randomUUID().toString().replace("-", "")
                    model.dispatch(repo, node, id) { submitted ->
                        prefs.edit().putString("request_id", submitted).apply()
                    }
                }
            }, enabled = allowed, modifier = Modifier.fillMaxWidth().testTag("rc-deploy-submit")
                .semantics { testTagsAsResourceId = true }) { Text("Desplegar por instalador local (${choices.size})") }
            if (watchtower != null && target != null) {
                key(target) {
                    WatchtowerDeploymentSection(watchtower, target, refresh, localExclusive,
                        LOCAL_APPLIANCE_NODE) { brokerLocalHold = it }
                }
            }
            if (model.follow?.optString("state") == "completed") {
                TextButton(onClick = { model.clear { prefs.edit().remove("request_id").apply() } }) {
                    Text("Cerrar seguimiento")
                }
            }
        }
    }
}

/** The read-only field, not only its arrow, opens the approved repository list. */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalComposeUiApi::class)
@Suppress("DEPRECATION") // The no-argument anchor is stable across our Compose BOM.
@Composable
internal fun DeploymentRepositoryDropdown(
    repositories: Map<String, String>,
    target: String?,
    busy: Boolean,
    onSelect: (String) -> Unit
) {
    val enabled = repositories.isNotEmpty() && !busy
    var expanded by remember(enabled) { mutableStateOf(false) }
    ExposedDropdownMenuBox(
        expanded = expanded,
        onExpandedChange = { if (enabled) expanded = it },
        modifier = Modifier.fillMaxWidth()
    ) {
        val anchor = if (enabled) Modifier.menuAnchor() else Modifier
        OutlinedTextField(
            value = target?.let { repositories[it] } ?: "Sin datos",
            onValueChange = {},
            readOnly = true,
            enabled = enabled,
            singleLine = true,
            label = { Text("Repositorio") },
            trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = expanded) },
            modifier = anchor.fillMaxWidth()
                .testTag("rc-deploy-repository").semantics { testTagsAsResourceId = true }
        )
        ExposedDropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
            repositories.forEach { (slug, fullName) ->
                DropdownMenuItem(text = { Text(fullName) }, onClick = {
                    if (enabled) onSelect(slug)
                    expanded = false
                })
            }
        }
    }
}

/** Whole 48dp+ row is an accessible checkbox target; entering the screen never confirms. */
@OptIn(ExperimentalComposeUiApi::class)
@Composable
internal fun DeploymentConfirmation(selected: String, checked: Boolean, onCheckedChange: (Boolean) -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth()
            .toggleable(value = checked, role = Role.Checkbox, onValueChange = onCheckedChange)
            .testTag("rc-deploy-confirm").semantics { testTagsAsResourceId = true }
            .heightIn(min = 48.dp),
        verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp)
    ) {
        Checkbox(checked = checked, onCheckedChange = null)
        Text("Confirm deployment of " + (if (selected == "all") "all repositories" else selected))
    }
}


/** Pure UI gate; the ViewModel independently rejects unauthenticated dispatches. */
internal fun canRequestDeployment(
    confirmed: Boolean, endpoint: String, token: String, busy: Boolean, requestId: String
): Boolean = confirmed && endpoint.isNotBlank() && token.isNotBlank() &&
    !busy && requestId.isBlank()

/** Callback is never invoked on entry or when credentials are absent. */
@OptIn(ExperimentalComposeUiApi::class)
@Composable
internal fun DeploymentSubmitButton(
    selected: String,
    confirmed: Boolean,
    endpoint: String,
    token: String,
    busy: Boolean,
    requestId: String,
    onDispatch: () -> Unit
) {
    val allowed = canRequestDeployment(confirmed, endpoint, token, busy, requestId)
    Button(
        onClick = { if (allowed) onDispatch() },
        enabled = allowed,
        modifier = Modifier.fillMaxWidth().testTag("rc-deploy-submit").semantics { testTagsAsResourceId = true }
    ) {
        Text(if (busy) "Requesting…" else "Deploy " + selected)
    }
}
