package com.arthexis.gwayremote

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class AgentAssignmentsDataTest {
    private fun issue(n: Int, repo: String = "arthexis/gway-remote", eligible: Boolean = true) =
        JSONObject().put("number", n).put("repository", repo)
            .put("state", "open").put("eligible", eligible)

    private fun execution(ref: String, at: String, state: String) =
        JSONObject().put("issue", ref).put("at", at).put("state", state)

    @Test fun pageRowsDeduplicateByCanonicalIssueKey() {
        val merged = deduplicateAssignmentIssues(listOf(issue(1), issue(1, "ARTHEXIS/GWAY-REMOTE"), issue(2)))
        assertEquals(listOf("arthexis/gway-remote#1", "arthexis/gway-remote#2"), merged.map(::assignmentKey))
    }

    @Test fun exactReceiptBeatsLabelsAndTerminalIsNotOverwrittenByAStaleRead() {
        val ref = "arthexis/gway-remote#1"
        val at = "2026-01-01T00:00:00Z"
        val rows = assignmentReceipts(listOf(execution(ref, at, "finished")), ref to at, "accepted")
        assertEquals(AgentSubmissionStatus.FINISHED, rows.single().status)
        assertTrue(assignmentReceipts(emptyList(), ref to at, "unknown").isEmpty())
    }

    @Test fun availableDoesNotRepeatLiveOrPendingIssue() {
        val receipts = assignmentReceipts(emptyList(),
            "arthexis/gway-remote#1" to "2026-01-01T00:00:00Z", "requested")
        val visible = visibleAssignmentIssues(
            listOf(issue(1), issue(2), issue(3, eligible = false), issue(4)),
            receipts, "arthexis/gway-remote#2")
        assertEquals(listOf("arthexis/gway-remote#4"), visible.map(::assignmentKey))
    }
}
