package com.arthexis.gwayremote.features.operations

import com.arthexis.gwayremote.*
import com.arthexis.gwayremote.features.watchtower.WatchtowerSession
import com.arthexis.gwayremote.ui.components.ModulePage
import com.arthexis.gwayremote.ui.components.ModuleHeader
import com.arthexis.gwayremote.ui.components.ModuleLoading
import com.arthexis.gwayremote.ui.components.ModuleNotice
import com.arthexis.gwayremote.ui.components.ModuleActions
import com.arthexis.gwayremote.ui.components.ModuleSectionTitle

import android.content.Context
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import org.json.JSONObject

/** Specialized module results, independent of the former operation palette. */
@Composable
internal fun CsmsHealthPanel(output: String?) {
    if (output == null) {
        Text("CSMS health not yet checked", style = MaterialTheme.typography.bodySmall)
        return
    }
    val result = remember(output) { runCatching { JSONObject(output).optJSONObject("result") }.getOrNull() }
    if (result == null) {
        Text("CSMS health response unavailable", color = MaterialTheme.colorScheme.error)
        return
    }
    val healthy = if (result.has("healthy") && !result.isNull("healthy"))
        result.optBoolean("healthy") else null
    Text(when (healthy) {
        true -> "Healthy"
        false -> "Needs attention"
        null -> "Health unknown"
    })
    Text(result.optString("reason").ifBlank { "No diagnostic details" },
        style = MaterialTheme.typography.bodySmall)
}

@Composable
internal fun CsmsInspectionPanel(output: String?, view: String = "status") {
    if (output == null) return
    val result = remember(output) { runCatching { JSONObject(output).optJSONObject("result") }.getOrNull() }
    if (result == null) {
        Text("El servidor no devolvió el resultado de la consulta.", color = MaterialTheme.colorScheme.error)
        return
    }
    if (result.optBoolean("truncated", false)) {
        Text("El resultado se truncó a 64 KiB", color = MaterialTheme.colorScheme.error)
    }
    val resultView = result.optString("view", view)
    val payload = result.optJSONObject("payload")
    if (payload != null) CsmsStructuredInspection(resultView, payload)
    else CsmsCompactInspection(resultView, result.optString("output", ""))
}

@Composable
internal fun AgentOpsPanel(
    output: String?,
    sending: Boolean,
    sendResult: String?,
    sendError: String?,
    onSend: (String, String) -> Unit,
    onCopyPrompt: (String) -> Unit,
    observing: Boolean,
    observedExecution: Pair<String, String>?,
    observation: String?,
    observationError: String?,
    onObserve: (String, String) -> Unit,
    endpoint: String = "",
    token: String = "",
    watchtower: WatchtowerSession? = null,
    healthRefresh: Int = 0,
    healthLoading: Boolean = false,
    healthLocalFailed: Boolean = false,
) {
    val context = LocalContext.current
    val prefs = remember(context) { context.getSharedPreferences("agent-ops-submission", Context.MODE_PRIVATE) }
    var attemptedRef by remember { mutableStateOf(prefs.getString("ref", "").orEmpty()) }
    var attemptedAt by remember { mutableStateOf(prefs.getString("at", "").orEmpty()) }
    // Persist the server-confirmed identity, not only the locally proposed time.
    LaunchedEffect(sendResult) {
        val receipt = sendResult?.let { runCatching { JSONObject(it) }.getOrNull() }
        val data = receipt?.optJSONObject("data")
        val canonicalRef = data?.optString("issue", "").orEmpty()
        val canonicalAt = data?.optString("at", "").orEmpty()
        if (canonicalRef.isNotBlank() && canonicalAt.isNotBlank()) {
            attemptedRef = canonicalRef
            attemptedAt = canonicalAt
            prefs.edit().putString("ref", canonicalRef).putString("at", canonicalAt).apply()
        }
    }
    val attempted = if (attemptedRef.isNotBlank() && attemptedAt.isNotBlank()) attemptedRef to attemptedAt else null
    if (sending) LinearProgressIndicator(Modifier.fillMaxWidth())
    if (sendError != null) {
        Text("Submission not confirmed: $sendError", color = MaterialTheme.colorScheme.error)
    }
    if (attempted != null) {
        Text("Last requested: ${attempted.first} · ${attempted.second}", style = MaterialTheme.typography.bodySmall)
        if (sendError != null) {
            TextButton(enabled = !sending, onClick = { onSend(attempted.first, attempted.second) }) {
                Text("Retry same submission")
            }
        }
    }
    if (attempted != null) {
        val status = observation?.takeIf { sameAgentExecution(observedExecution, attempted) }?.let(AgentSubmissionStatus::parse)
        val statusLabel = when {
            observing -> "Checking status…"
            status != null -> status.label
            sendError != null -> "Submission unconfirmed"
            sending -> "Submitting…"
            sendResult != null -> "Submission response received"
            else -> null
        }
        val statusColor = when (status) {
            AgentSubmissionStatus.FINISHED -> MaterialTheme.colorScheme.primary
            AgentSubmissionStatus.CODEX_FAILED, AgentSubmissionStatus.INTERRUPTED ->
                MaterialTheme.colorScheme.error
            AgentSubmissionStatus.REQUESTED, AgentSubmissionStatus.ACCEPTED,
            AgentSubmissionStatus.RELEASED -> MaterialTheme.colorScheme.tertiary
            else -> MaterialTheme.colorScheme.onSurfaceVariant
        }
        if (statusLabel != null) Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Agent Ops:", style = MaterialTheme.typography.labelMedium)
            Text(statusLabel, color = statusColor, style = MaterialTheme.typography.labelMedium)
        }
    }
    if (observing) LinearProgressIndicator(Modifier.fillMaxWidth())
    if (observationError != null) Text("Observation unavailable: $observationError",
        color = MaterialTheme.colorScheme.error)
    var showResponse by remember(sendResult) { mutableStateOf(false) }
    if (attempted != null || sendResult != null) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (attempted != null) {
                TextButton(enabled = !observing && !sending, onClick = {
                    onObserve(attempted.first, attempted.second)
                }) { Text("Check submission") }
            }
            if (sendResult != null) {
                TextButton(onClick = { showResponse = !showResponse }) {
                    Text(if (showResponse) "Hide response" else "Show response")
                }
            }
        }
        if (showResponse && sendResult != null) Text(sendResult, style = MaterialTheme.typography.bodySmall)
    }

    val data = remember(output) {
        output?.let { runCatching { JSONObject(it).optJSONObject("result") }.getOrNull() }
    }
    val freshLocal = data?.optJSONObject("status")?.optJSONObject("data")
        ?.takeUnless { healthLocalFailed || data?.has("status_error") == true }
    AgentNodeHealthSection(freshLocal, healthLoading, endpoint, token, watchtower, healthRefresh)

    if (data == null) return
    HorizontalDivider()
    ModuleSectionTitle("Agent status and budgets")
    if (data.has("status_error")) {
        Text("Unavailable: ${data.optString("status_error")}", color = MaterialTheme.colorScheme.error)
    } else {
        val status = data.optJSONObject("status")?.optJSONObject("data")
        if (status == null) Text("Agent status unavailable")
        else {
            // Advisory snapshots only. Feed request cards retain their existing notification and reply ownership.
            val waits = nativeWaitRows(status.optJSONObject("admission"))
            if (waits.isNotEmpty()) {
                ModuleSectionTitle("Operator question status")
                waits.forEach { wait ->
                    Text("${wait.issue} · Segment ${wait.generation}", style = MaterialTheme.typography.labelMedium)
                    Text(wait.label, style = MaterialTheme.typography.bodySmall)
                }
                Text("Status snapshot only. Respond through existing operator requests; this is not an approval.",
                    style = MaterialTheme.typography.bodySmall)
            }
            val budget = status.optJSONObject("budget")
            Text("5h: ${agentBudgetRemaining(budget?.optJSONObject("five_hour"))}  ·  Weekly: ${agentBudgetRemaining(budget?.optJSONObject("weekly"))}", style = MaterialTheme.typography.bodySmall)
            var expanded by remember { mutableStateOf(false) }
            TextButton(onClick = { expanded = !expanded }) {
                Text(if (expanded) "Hide status JSON" else "Show status JSON")
            }
            if (expanded) Text(status.toString(2), style = MaterialTheme.typography.bodySmall)
        }
    }
}

private fun agentBudgetRemaining(window: JSONObject?): String {
    val percent = window?.opt("remaining_percent")
    val available = window?.optBoolean("available", false) == true &&
        percent is Number && percent.toDouble() in 0.0..100.0
    val remaining = if (available) "${percent}%" else "unavailable"
    val reset = window?.optString("resets_at")?.takeIf { available && it.isNotBlank() && it != "null" }
    return if (reset == null) remaining else "$remaining (resets $reset)"
}

/** Normalize the canonical Agent Ops label projection without treating object labels as missing. */
internal fun agentIssueLabels(issue: JSONObject): Set<String> {
    val values = issue.optJSONArray("labels") ?: return emptySet()
    return (0 until values.length()).mapNotNull { index ->
        when (val value = values.opt(index)) {
            is String -> value
            is JSONObject -> value.optString("name", "")
            else -> null
        }?.trim()?.takeIf { it.isNotEmpty() }
    }.toSet()
}

/** Filter automatic-assignment labels only; manual eligibility is independent. */
internal fun agentIssueMatchesInstance(issue: JSONObject, selected: String): Boolean {
    val instancePattern = Regex("^gway-[0-9]{3}$")
    val labels = agentIssueLabels(issue)
    return when (selected) {
        "*" -> true
        "-" -> labels.none { instancePattern.matches(it) }
        "" -> false
        else -> selected in labels && instancePattern.matches(selected)
    }
}
