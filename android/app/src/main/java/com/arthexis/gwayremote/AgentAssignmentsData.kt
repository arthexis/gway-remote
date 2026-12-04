package com.arthexis.gwayremote

import java.time.Instant
import java.util.Locale
import org.json.JSONObject

private val assignmentRef = Regex("[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}#[1-9][0-9]*")

internal fun assignmentKey(issue: JSONObject): String? =
    "${issue.optString("repository")}#${issue.optInt("number")}"
        .takeIf(assignmentRef::matches)?.lowercase(Locale.ROOT)

internal fun deduplicateAssignmentIssues(rows: List<JSONObject>): List<JSONObject> {
    val seen = mutableSetOf<String>()
    return rows.filter { row -> assignmentKey(row)?.let(seen::add) == true }
}

internal enum class AssignmentTab(val title: String) {
    ACTIVE("Enviados y en curso"), FINISHED("Terminados"), AVAILABLE("Disponibles")
}

internal data class AssignmentReceipt(val ref: String, val at: Instant, val status: AgentSubmissionStatus)

internal fun assignmentReceipts(
    rows: List<JSONObject>, exact: Pair<String, String>?, observation: String?
): List<AssignmentReceipt> {
    fun receipt(ref: String, at: String, raw: String?): AssignmentReceipt? {
        val state = AgentSubmissionStatus.parse(raw)
        val instant = runCatching { Instant.parse(at) }.getOrNull()
        if (!assignmentRef.matches(ref) || state == AgentSubmissionStatus.UNKNOWN || instant == null) return null
        return AssignmentReceipt(ref, instant, state)
    }
    val verified = exact?.let { receipt(it.first, it.second, observation) }
    val entries = rows.mapNotNull { receipt(it.optString("issue"), it.optString("at"), it.optString("state")) }
    return (listOfNotNull(verified) + entries)
        .groupBy { it.ref.lowercase(Locale.ROOT) to it.at }.values
        .map { observations -> observations.firstOrNull { it.status.terminal } ?: observations.first() }
        .sortedByDescending { it.at }
}

internal fun visibleAssignmentIssues(
    issues: List<JSONObject>, receipts: List<AssignmentReceipt>, pending: String?
): List<JSONObject> {
    val active = receipts.groupBy { it.ref.lowercase(Locale.ROOT) }
        .filterValues { group -> group.any { !it.status.terminal } }.keys
    return issues.filter { issue ->
        val key = assignmentKey(issue)
        key != null && key !in active && !key.equals(pending, ignoreCase = true) &&
            agentIssueEligible(issue) && assignmentGitHubState(issue) == "Abierto"
    }
}
