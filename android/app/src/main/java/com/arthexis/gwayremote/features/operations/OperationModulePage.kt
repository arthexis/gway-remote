package com.arthexis.gwayremote.features.operations

import com.arthexis.gwayremote.*
import com.arthexis.gwayremote.features.watchtower.WatchtowerSession
import com.arthexis.gwayremote.ui.components.ModulePage
import com.arthexis.gwayremote.ui.components.ModuleHeader
import com.arthexis.gwayremote.ui.components.ModuleLoading
import com.arthexis.gwayremote.ui.components.ModuleNotice
import com.arthexis.gwayremote.ui.components.ModuleSectionTitle

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

/**
 * Dedicated native operation destination. No palette, draggable panels,
 * open/close controls, shared response area or other module's state.
 * Existing OperationViewModel retains its validated command allowlist.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun OperationModulePage(
    id: String, endpoint: String, token: String, watchtower: WatchtowerSession? = null
) {
    require(id in setOf("system", "csms", "agent-ops"))
    val context = LocalContext.current
    val operations: ModuleOperationViewModel = viewModel()
    val agent: AgentOpsViewModel = viewModel()
    operations.bindCredentials { endpoint to token }
    agent.bindCredentials { endpoint to token }

    var agentHealthRefresh by remember(endpoint, token) { mutableIntStateOf(0) }
    var agentAssignmentsExpanded by remember(endpoint, token) { mutableStateOf(false) }
    var assignmentAttempt by remember(endpoint, token) { mutableStateOf<Pair<String, String>?>(null) }
    val assignmentPrefs = remember(context) {
        context.getSharedPreferences("agent-ops-submission", Context.MODE_PRIVATE)
    }
    fun refreshAssignmentHistory() {
        agent.refreshAssignmentHistory()
        val ref = assignmentPrefs.getString("ref", "").orEmpty()
        val at = assignmentPrefs.getString("at", "").orEmpty()
        if (ref.isNotBlank() && at.isNotBlank()) agent.observe(ref, at)
    }
    LaunchedEffect(endpoint, token) { agent.resetAssignments() }
    LaunchedEffect(agent.sendLoading, assignmentAttempt) {
        if (!agent.sendLoading && assignmentAttempt != null) refreshAssignmentHistory()
    }

    LaunchedEffect(id, endpoint, token) {
        // Opening performs only the existing AUTO_READ operation; never writes.
        operations.open(id)
    }
    DisposableEffect(id, endpoint, token) {
        onDispose { operations.close() }
    }
    val panel = operations.current?.takeIf { it.id == id }
    fun refresh() {
        when (id) {
            "system" -> operations.refreshSystem()
            "csms" -> operations.csmsView?.let(operations::inspectCsms) ?: operations.refresh("csms")
            "agent-ops" -> {
                agentHealthRefresh++
                operations.refresh("agent-ops")
                if (agentAssignmentsExpanded) {
                    refreshAssignmentHistory()
                    if (agent.availableLoaded) agent.refreshAssignments()
                }
            }
            // Notification requests are explicitly initiated; no auto replay.
        }
    }
    val refreshing = panel?.loading == true ||
        (id == "system" && operations.systemStatus.loading)
    val content: @Composable () -> Unit = {
        ModulePage {
            ModuleHeader(ModuleRegistry.get(id)?.label ?: id)
            if (panel == null) {
                ModuleLoading(true)
                return@ModulePage
            }
            ModuleLoading(panel.loading)
            ModuleNotice(panel.error, isError = true)
            when (id) {
                "system" -> ModuleNodeContent(operations.systemStatus, endpoint, token)
                "csms" -> CsmsUnifiedPanel(
                    panel, operations::refresh, operations::inspectCsms,
                    operations.csmsView, operations::selectCsmsView
                )
                "agent-ops" -> {
                    AgentOpsPanel(
                        output = panel.output,
                        sending = agent.sendLoading,
                        sendResult = agent.sendResult,
                        sendError = agent.sendError,
                        onSend = agent::send,
                        onCopyPrompt = { ref ->
                            agent.preview(ref) { prompt ->
                                val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                clipboard.setPrimaryClip(ClipData.newPlainText("Agent issue prompt", prompt))
                            }
                        },
                        observing = agent.observeLoading,
                        observedExecution = agent.observedExecution,
                        observation = agent.observeResult,
                        observationError = agent.observeError,
                        onObserve = agent::observe,
                        endpoint = endpoint,
                        token = token,
                        watchtower = watchtower,
                        healthRefresh = agentHealthRefresh,
                        healthLoading = panel.loading,
                        healthLocalFailed = panel.error != null,
                    )
                    val receipts = remember(agent.historyRows, agent.sendResult,
                        agent.observedExecution, agent.observeResult) {
                        val submitted = agent.sendResult?.let {
                            runCatching { JSONObject(it).optJSONObject("data") }.getOrNull()
                        }
                        assignmentReceipts(agent.historyRows + listOfNotNull(submitted),
                            agent.observedExecution, agent.observeResult)
                    }
                    AgentAssignmentsSection(
                        issues = agent.issues,
                        receipts = receipts,
                        pendingRef = assignmentAttempt?.first,
                        loading = agent.issuesLoading,
                        historyLoading = agent.historyLoading,
                        error = agent.issuesError,
                        historyError = agent.historyError,
                        nextCursor = agent.nextCursor,
                        autoAppendAllowed = agent.autoAppendAllowed,
                        availableLoaded = agent.availableLoaded,
                        sending = agent.sendLoading,
                        onRefreshHistory = ::refreshAssignmentHistory,
                        onRefreshAvailable = agent::refreshAssignments,
                        onLoadNext = agent::loadNextAssignments,
                        onConfirm = { ref, at ->
                            assignmentAttempt = ref to at
                            assignmentPrefs.edit().putString("ref", ref).putString("at", at).apply()
                            agent.send(ref, at)
                        },
                        onError = agent::reportAssignmentsError,
                        expanded = agentAssignmentsExpanded,
                        onExpandedChange = { agentAssignmentsExpanded = it }
                    )
                }
            }
        }
    }
    PullToRefreshBox(
        isRefreshing = refreshing, onRefresh = { refresh() },
        modifier = Modifier.fillMaxSize()
    ) { content() }
}

/** Status-quick describes only the node serving the mobile endpoint.
 * Never infer other nodes or access from the returned host name. */
@Composable
internal fun ModuleNodeContent(status: ModuleOperationViewModel.SystemCheck, endpoint: String = "", token: String = "") {
    val result = remember(status.output) {
        status.output?.let { runCatching { JSONObject(it).optJSONObject("result") }.getOrNull() }
    }
    val node = result?.optString("node")?.trim()?.takeIf { it.isNotBlank() && it.length <= 128 }
    if (node != null) {
        FilterChip(selected = true, onClick = {}, label = { Text(node) })
        ModuleNotice("Nodo atendido por la API configurada")
    }
    ModuleLoading(status.loading)
    ModuleNotice(status.error, isError = true)
    if (!status.loading && status.error == null && node == null) ModuleNotice("Sin datos del nodo")
    if (result != null && node != null) {
        ModuleSectionTitle("Estado del nodo")
        val access = when (result.optString("mobile_access")) {
            "read" -> "Solo lectura"
            "execute" -> "Lectura y acciones de la API móvil"
            else -> "Sin datos"
        }
        Text("Permisos en la API móvil: " + access, style = MaterialTheme.typography.bodySmall)
        if (result.optString("mobile_access") == "execute" && endpoint.isNotBlank() && token.isNotBlank()) {
            key(endpoint, token, node) { NodeNotificationAction(endpoint, token, node) }
        }
        GenericResultRenderer(result.toString(2))
    }
}

/** Sound/LCD request state lives in the active Notifications module only. */
@Composable
internal fun ModuleNotificationsContent(
    lcd: ModuleOperationViewModel.NotificationRun,
    sound: ModuleOperationViewModel.NotificationRun,
    motifs: List<String>,
    onInput: (String, String, String) -> Unit,
    onExecute: (String, Map<String, String>) -> Unit
) {
    var selected by remember { mutableStateOf("sound") }
    // Keep action hit targets below the tabs even without a Column parent.
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        TabRow(selectedTabIndex = if (selected == "sound") 0 else 1) {
            Tab(selected = selected == "sound", onClick = { selected = "sound" },
                text = { Text("Sound") })
            Tab(selected = selected == "lcd", onClick = { selected = "lcd" },
                text = { Text("LCD message") })
        }
        val state = if (selected == "sound") sound else lcd
        val spec = requireNotNull(OperationRegistry.get(selected))
        PanelActions(spec, OperationPanel(selected, state.inputs, state.loading, state.output, state.error),
            onRefresh = {}, onInput = onInput, onExecute = onExecute, motifs = motifs)
        ModuleLoading(state.loading)
        ModuleNotice(state.error, isError = true)
        state.output?.let { GenericResultRenderer(it) }
    }
}
