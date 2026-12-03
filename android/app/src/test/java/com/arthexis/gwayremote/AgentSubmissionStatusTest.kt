package com.arthexis.gwayremote

import org.junit.Assert.*
import org.junit.Test
import org.json.JSONArray
import org.json.JSONObject

class AgentSubmissionStatusTest {
    @Test fun manualRoutingRequiresServerEligibilityOnly() {
        fun row(eligible: Boolean, vararg labels: String) = JSONObject()
            .put("eligible", eligible)
            .put("labels", JSONArray(labels.toList()))
        assertTrue(agentIssueEligible(row(true, "bug", "gway-001")))
        assertFalse(agentIssueEligible(row(false, "gway-001")))
        assertTrue(agentIssueEligible(row(true, "GWAY-001")))
        assertTrue(agentIssueEligible(row(true, "on-hold")))
        assertTrue(agentIssueEligible(row(true)))
        assertFalse(agentIssueEligible(JSONObject().put("labels", JSONArray(listOf("gway-001")))))
    }

    @Test fun actualObservationStatesHaveDistinctLabels() {
        assertEquals("Requested", AgentSubmissionStatus.parse("requested").label)
        assertEquals("Accepted", AgentSubmissionStatus.parse("accepted").label)
        assertEquals("Released", AgentSubmissionStatus.parse("released").label)
        assertEquals("Completed", AgentSubmissionStatus.parse("finished").label)
        assertEquals("Failed", AgentSubmissionStatus.parse("codex_failed").label)
        assertEquals("Interrupted", AgentSubmissionStatus.parse("interrupted").label)
        assertEquals("Report status unknown", AgentSubmissionStatus.parse("reported_unknown").label)
    }

    @Test fun unknownStateCannotBePresentedAsSuccess() {
        assertEquals(AgentSubmissionStatus.UNKNOWN, AgentSubmissionStatus.parse(null))
        assertEquals(AgentSubmissionStatus.UNKNOWN, AgentSubmissionStatus.parse("running"))
        assertFalse(AgentSubmissionStatus.parse("accepted").terminal)
        assertFalse(AgentSubmissionStatus.parse("requested").terminal)
        assertTrue(AgentSubmissionStatus.parse("finished").terminal)
        assertTrue(AgentSubmissionStatus.parse("codex_failed").terminal)
        assertTrue(AgentSubmissionStatus.parse("interrupted").terminal)
    }
    @Test fun commentsAreNotExecutionResultsOrGitHubClosure() {
        val row = JSONObject().put("eligible", true).put("state", "attended")
        assertEquals("Abierto", assignmentGitHubState(row))
        assertNull(assignmentSubmissionLabel(row, null))
        assertNull(assignmentSubmissionLabel(row, AgentSubmissionStatus.ACCEPTED))
        assertEquals("Falló", assignmentAgentState(row, AgentSubmissionStatus.CODEX_FAILED))
        assertEquals("Volver a enviar", assignmentSubmissionLabel(row, AgentSubmissionStatus.FINISHED))
        row.put("github_state", "closed")
        assertEquals("Cerrado", assignmentGitHubState(row))
        assertNull(assignmentSubmissionLabel(row, AgentSubmissionStatus.FINISHED))
    }

    @Test fun receiptIdentityCanonicalizesTimestampsAndRepositoryCase() {
        val a = "arthexis/gway-remote#860" to "2026-12-03T08:00:00Z"
        assertTrue(sameAgentExecution(a, "arthexis/Gway-Remote#860" to "2026-12-03T08:00:00.000000Z"))
        assertFalse(sameAgentExecution(a, "arthexis/gway-remote#861" to "2026-12-03T08:00:00Z"))
        assertFalse(sameAgentExecution(a, "arthexis/gway-remote#860" to "2026-12-03T08:00:01Z"))
    }
}
