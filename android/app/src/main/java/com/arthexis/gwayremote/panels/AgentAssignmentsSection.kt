package com.arthexis.gwayremote

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import java.time.Instant
import org.json.JSONObject

@Composable
internal fun AgentAssignmentsSection(
    issues: List<JSONObject>,
    receipts: List<AssignmentReceipt>,
    pendingRef: String?,
    loading: Boolean,
    historyLoading: Boolean,
    error: String,
    historyError: String,
    nextCursor: String?,
    autoAppendAllowed: Boolean,
    availableLoaded: Boolean,
    sending: Boolean,
    onRefreshHistory: () -> Unit,
    onRefreshAvailable: () -> Unit,
    onLoadNext: () -> Unit,
    onConfirm: (String, String) -> Unit,
    onError: (String) -> Unit,
    expanded: Boolean,
    onExpandedChange: (Boolean) -> Unit
) {
    val context = LocalContext.current
    var tab by remember { mutableStateOf(AssignmentTab.ACTIVE) }
    var confirmation by remember { mutableStateOf<String?>(null) }
    OutlinedButton(modifier = Modifier.testTag("assignment-open"), onClick = {
        if (!expanded) {
            tab = AssignmentTab.ACTIVE
            onRefreshHistory()
        }
        onExpandedChange(!expanded)
    }) { Text(if (expanded) "Ocultar asignaciones" else "Asignaciones") }
    if (!expanded) return

    ScrollableTabRow(selectedTabIndex = tab.ordinal) {
        AssignmentTab.entries.forEach { choice ->
            Tab(selected = tab == choice, modifier = Modifier.testTag("assignment-tab-" + choice.name.lowercase()),
                text = { Text(choice.title) }, onClick = {
                tab = choice
                if (choice == AssignmentTab.AVAILABLE && !availableLoaded && !loading) onRefreshAvailable()
            })
        }
    }
    if (tab != AssignmentTab.AVAILABLE) {
        Text("Historial reciente del nodo conectado", style = MaterialTheme.typography.bodySmall)
        if (historyLoading) LinearProgressIndicator(Modifier.fillMaxWidth())
        if (historyError.isNotBlank()) {
            Text(historyError, color = MaterialTheme.colorScheme.error)
            TextButton(onClick = onRefreshHistory, enabled = !historyLoading) { Text("Reintentar historial") }
        }
        val rows = receipts.filter { it.status.terminal == (tab == AssignmentTab.FINISHED) }
        if (!historyLoading && historyError.isBlank() && rows.isEmpty()) Text("Sin registros confirmados.")
        LazyColumn(Modifier.fillMaxWidth().heightIn(max = 360.dp)) {
            items(rows, key = { it.ref.lowercase() + it.at.toString() }) { receipt ->
                ListItem(headlineContent = { Text(receipt.ref) },
                    supportingContent = { Text(receipt.status.label + " · " + receipt.at.toString()) })
            }
        }
        return
    }
    if (loading) LinearProgressIndicator(Modifier.fillMaxWidth())
    if (error.isNotBlank()) Text(error, modifier = Modifier.testTag("assignment-available-error"),
        color = MaterialTheme.colorScheme.error)
    val shown = visibleAssignmentIssues(issues, receipts, pendingRef)
    val resolved = !loading && error.isBlank() && availableLoaded
    val empty = resolved && shown.isEmpty() && nextCursor == null
    if (empty) {
        Text("No hay issues disponibles.", modifier = Modifier.testTag("assignment-available-loaded"))
    }
    val pageTag = if (resolved && !empty) "assignment-available-loaded" else "assignment-available-list"
    LazyColumn(Modifier.fillMaxWidth().heightIn(max = 420.dp).testTag(pageTag)) {
        items(shown, key = { requireNotNull(assignmentKey(it)) }) { issue ->
            val ref = requireNotNull(assignmentKey(issue))
            val url = issue.optString("url")
            ListItem(headlineContent = { Text(issue.optString("title")) },
                supportingContent = {
                    TextButton(onClick = {
                        val uri = Uri.parse(url)
                        try {
                            require(uri.scheme == "https" && uri.host == "github.com")
                            context.startActivity(Intent(Intent.ACTION_VIEW, uri))
                        } catch (_: Exception) { onError("No se pudo abrir GitHub.") }
                    }) { Text(ref) }
                },
                trailingContent = {
                    TextButton(onClick = { confirmation = ref }, enabled = !sending) { Text("Enviar") }
                })
        }
        if (nextCursor != null) {
            item(key = "assignment-page-footer") {
                // When a server page contains only filtered rows do not drain
                // the entire search automatically. The next page is explicit.
                if (autoAppendAllowed && shown.isNotEmpty() && error.isBlank() && !loading) {
                    LaunchedEffect(nextCursor) { onLoadNext() }
                }
                TextButton(modifier = Modifier.testTag("assignment-load-more"),
                    onClick = onLoadNext, enabled = !loading) {
                    Text(if (error.isBlank()) "Cargar más" else "Reintentar página")
                }
            }
        } else if (error.isNotBlank()) {
            item { TextButton(onClick = onRefreshAvailable, enabled = !loading) { Text("Reintentar") } }
        }
    }
    confirmation?.let { ref ->
        AlertDialog(
            title = { Text("Enviar a AgentOps") },
            text = { Text("¿Solicitar la ejecución de $ref?") },
            onDismissRequest = { confirmation = null },
            dismissButton = { TextButton(onClick = { confirmation = null }) { Text("Cancelar") } },
            confirmButton = {
                TextButton(enabled = !sending && shown.any { assignmentKey(it) == ref },
                    onClick = { confirmation = null; onConfirm(ref, Instant.now().toString()) }) {
                    Text("Confirmar")
                }
            }
        )
    }
}
