package com.arthexis.gwayremote.features.operations

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.time.Instant

class AgentNodeHealthTest {
    private val now = Instant.parse("2026-12-04T17:00:00Z")

    private fun fixture(state: String = "idle", available: Boolean = true, percent: Int = 50,
                        observed: Instant = now.minusSeconds(30)) =
        JSONObject().put("active", false)
            .put("admission", JSONObject().put("state", state).put("available", available)
                .put("active_count", 3))
            .put("budget", JSONObject().apply {
                for (window in listOf("five_hour", "weekly")) put(window,
                    JSONObject().put("available", true).put("remaining_percent", percent)
                        .put("source", "fixture").put("observed_at", observed.toString())
                        .put("resets_at", now.plusSeconds(300).toString()))
            })

    private fun authorized(status: JSONObject) = status.put("quota_authority",
        JSONObject().put("account_match", true).put("ordinary_usage_allowed", true))

    @Test fun onlyCurrentMatchingQuotaAndAdmissionShowUsable() {
        val status = fixture()
        assertEquals("Identidad de cuota sin verificar", agentNodeHealth(status, true, now).label)
        assertEquals(AgentNodeAvailability.USABLE, agentNodeHealth(authorized(status), true, now).availability)
        assertEquals("Solo lectura", agentNodeHealth(status, false, now).label)
        assertEquals(AgentNodeAvailability.UNKNOWN, agentNodeHealth(status, null, now).availability)
        assertEquals("Estado desactualizado", agentNodeHealth(status, true, now, stale = true).label)
        assertEquals("Cuota sin verificar",
            agentNodeHealth(authorized(fixture(observed = now.minusSeconds(3601))), true, now).label)
        val noBudget = authorized(fixture()).apply { remove("budget") }
        assertEquals("Cuota sin verificar", agentNodeHealth(noBudget, true, now).label)
    }

    @Test fun onlyExplicitOfflineCapacityOrFreshExhaustionAreBlocked() {
        assertEquals(AgentNodeAvailability.UNKNOWN, agentNodeHealth(null, true, now).availability)
        assertEquals(AgentNodeAvailability.BLOCKED, agentNodeHealth(null, true, now, offline = true).availability)
        assertEquals(AgentNodeAvailability.BLOCKED, agentNodeHealth(fixture(available = false), true, now).availability)
        assertEquals("Cuota agotada", agentNodeHealth(authorized(fixture(percent = 0)), true, now).label)
        assertEquals(AgentNodeAvailability.UNKNOWN,
            agentNodeHealth(fixture(percent = 0), true, now).availability)
        val stale = fixture(percent = 0, observed = now.minusSeconds(4000))
        assertEquals(AgentNodeAvailability.UNKNOWN, agentNodeHealth(stale, true, now).availability)
    }

    @Test fun aReservationOrCountIsNotAnExecution() {
        assertFalse(agentNodeHealth(fixture(state = "reserved"), true, now).running)
        assertFalse(agentNodeHealth(fixture(state = "uncertain"), true, now).running)
        assertTrue(agentNodeHealth(fixture(state = "running"), true, now).running)
        assertFalse(agentNodeHealth(fixture(state = "running"), true, now, stale = true).running)
    }
}
