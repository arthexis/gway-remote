package com.arthexis.gwayremote

import com.arthexis.gwayremote.features.githubhealth.isSupportedHealthScope
import com.arthexis.gwayremote.features.githubhealth.actionableGitHubAlerts
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The cached watch can report fewer repositories than the app's supported catalog. */
class GitHubHealthScopeTest {
    @Test fun configuredTwoRepositoryWatchIsAccepted() {
        assertTrue(isSupportedHealthScope(setOf("arthexis/ocpp-csms", "arthexis/ocpp-simulator")))
    }

    @Test fun singleSupportedRepositoryIsAccepted() {
        assertTrue(isSupportedHealthScope(setOf("arthexis/gway-remote")))
    }

    @Test fun emptyAndUnexpectedScopesAreRejected() {
        assertFalse(isSupportedHealthScope(emptySet()))
        assertFalse(isSupportedHealthScope(setOf("other/private-repository")))
        assertFalse(isSupportedHealthScope(setOf("arthexis/ocpp-csms", "other/unexpected")))
    }
    @Test fun actionableProjectionIsScopedAndDeduplicatedEvenForPartialReports() {
        val repo = "arthexis/gway-remote"
        fun alert(id: String, state: String, action: Any, url: String) = JSONObject()
            .put("id", id).put("repository", repo).put("state", state)
            .put("title", "CI falló").put("next_action", action).put("evidence_url", url)
        val evidence = "https://github.com/$repo/actions/runs/123"
        val active = alert("ci", "ACTIVE", "Revisar CI", evidence)
        val report = JSONObject().put("status", "available").put("classification_status", "partial")
            .put("repositories", JSONArray().put(JSONObject().put("name", repo)))
            .put("alerts", JSONArray().put(active).put(active)
                .put(alert("resolved", "RESOLVED", "Revisar", evidence))
                .put(alert("missing-action", "ACTIVE", JSONObject.NULL, evidence))
                .put(alert("wrong-link", "ACTIVE", "Verificar", "https://github.com/arthexis/ocpp-csms/issues/1")))
        val alerts = actionableGitHubAlerts(report)
        assertEquals(listOf("ci", "wrong-link"), alerts.map { it.id })
        assertEquals(listOf(evidence, null), alerts.map { it.url })
        report.put("alerts", JSONArray())
        assertTrue(actionableGitHubAlerts(report).isEmpty())
    }
}
