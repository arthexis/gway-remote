package com.arthexis.gwayremote

import com.arthexis.gwayremote.features.deployments.MobileDeploymentDestination
import com.arthexis.gwayremote.features.deployments.DeploymentAutomation
import com.arthexis.gwayremote.features.deployments.deploymentAutomation
import com.arthexis.gwayremote.features.deployments.readMobileDeploymentDestinations
import com.arthexis.gwayremote.features.deployments.applianceExclusiveNodes
import com.arthexis.gwayremote.features.watchtower.*
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class WatchtowerLinkTest {
    private val state = "s".repeat(43)
    private val code = "c".repeat(54)
    private val callback = "$WATCHTOWER_CALLBACK?state=$state&iss=https%3A%2F%2Fremote.arthexis.com&code=$code"

    @Test fun callbackRequiresExactHttpsOriginIssuerAndUniqueParameters() {
        assertEquals(code, watchtowerCallbackParameters(callback)?.get("code"))
        for (bad in listOf(callback.replace("https://", "http://"), callback + "&state=$state",
            callback.replace("/oauth/android/callback", "/oauth/android/elsewhere"),
            callback.replace("remote.arthexis.com&code", "other.example&code"),
            callback.replace("://remote.arthexis.com/", "://evil@remote.arthexis.com/"),
            callback + "#fragment", callback + "&error=invalid_request")) {
            assertNull(watchtowerCallbackParameters(bad))
        }
    }

    @Test fun tokenWithUnknownOrDuplicateScopeIsNotUsed() {
        assertEquals(setOf("gway:read", "gway:execute"), watchtowerScopes("gway:execute gway:read"))
        assertTrue(watchtowerScopes("gway:read gway:read").isEmpty())
        assertTrue(watchtowerScopes("gway:read admin").isEmpty())
    }

    @Test fun fleetDoesNotExposeUnregisteredOrMalformedSelectors() {
        val response = JSONObject("""{"schema":1,"nodes":[
            {"node":"gway-001","registered":true,"reachable":"reachable"},
            {"node":"gway-001","registered":true,"reachable":"unknown"},
            {"node":"gway-002","registered":false,"reachable":"unknown"},
            {"node":"../gway-005","registered":true,"reachable":"reachable"}
        ]}""")
        assertEquals(listOf(FleetNode("gway-001", "reachable")), visibleFleetNodes(response))
    }
    @Test fun csmsDiscoveryUsesOnlyAdvertisedReadRoutes() {
        val catalog = JSONObject("""{"tools":[
            {"name":"ocpp__charger_list","source":"ocpp","required_scope":"gway:read",
              "nodes":["gway-001","gway-005","../gway-002"]},
            {"name":"ocpp__charger_status","source":"ocpp","required_scope":"gway:read","nodes":["ocpp-abb-1"]},
            {"name":"ocpp__restart","source":"ocpp","required_scope":"gway:execute","nodes":["gway-002"]}
        ]}""")
        assertEquals(setOf("gway-001", "gway-005"), watchtowerCsmsNodes(catalog))
    }
    @Test fun deploymentRequiresExactRepositoryAliasAndBoundNode() {
        val manifest = JSONObject("""{"node":"gway-005","applications":[
          {"application":"agentops","alias":"gway-agent-ops","revision":"${"a".repeat(40)}","status":"declared"},
          {"application":"ocpp","alias":null,"revision":"${"b".repeat(40)}","status":"declared"},
          {"application":"lcd_sound","alias":"gway-lcd-sound","revision":null,"status":"not_enabled"}
        ]}""")
        assertEquals("agentops", watchtowerDeploymentTarget(manifest, "gway-005", "gway-agent-ops")?.app)
        assertNull(watchtowerDeploymentTarget(manifest, "gway-005", "ocpp-csms"))
        assertNull(watchtowerDeploymentTarget(manifest, "gway-005", "gway-lcd-sound"))
        assertThrows(IllegalArgumentException::class.java) {
            watchtowerDeploymentTarget(manifest, "gway-002", "gway-agent-ops")
        }
    }

    @Test fun deploymentRoutesPreferEligibleApplianceAndNeverSelectUnverifiedNodes() {
        val appliance = MobileDeploymentDestination("gway-001", null, false, true)
        val maybeLocal = WatchtowerDeploymentTarget("gway-001", "agentops", "a".repeat(40))
        val remote = WatchtowerDeploymentTarget("gway-005", "agentops", "b".repeat(40))
        val declared = listOf(maybeLocal, remote)
        val reserved = applianceExclusiveNodes(listOf(appliance), true, false)
        assertEquals(listOf(remote), selectableWatchtowerTargets(declared, reserved, emptySet(), true, true))

        val noLocalWrite = applianceExclusiveNodes(listOf(appliance.copy(eligible = false)), true, false)
        assertEquals(declared, selectableWatchtowerTargets(declared, noLocalWrite, emptySet(), true, true))
        val localUnknown = applianceExclusiveNodes(emptyList(), false, false)
        val localInFlight = applianceExclusiveNodes(emptyList(), true, true)
        for (exclusive in listOf(localUnknown, localInFlight)) {
            assertEquals(listOf(remote), selectableWatchtowerTargets(declared, exclusive, emptySet(), true, true))
        }
        assertEquals(emptyList<WatchtowerDeploymentTarget>(),
            selectableWatchtowerTargets(declared, noLocalWrite, emptySet(), false, true))
        assertEquals(emptyList<WatchtowerDeploymentTarget>(),
            selectableWatchtowerTargets(declared, noLocalWrite, emptySet(), true, false))
        assertEquals(listOf(maybeLocal),
            selectableWatchtowerTargets(declared, noLocalWrite, setOf(remote.node), true, true))
        assertEquals(listOf(maybeLocal), selectableWatchtowerTargets(
            declared + remote.copy(declarationSha = "c".repeat(40)), noLocalWrite, emptySet(), true, true))
    }


    @Test fun deploymentAutomationRequiresExplicitEvidenceForTheExactNodeAndRepo() {
        for (untrusted in listOf(null, true, false, "enabled", "Automatic")) {
            assertEquals(DeploymentAutomation.Unknown, deploymentAutomation(untrusted))
        }
        assertEquals(DeploymentAutomation.Automatic, deploymentAutomation("automatic"))
        assertEquals(DeploymentAutomation.ManualOnly, deploymentAutomation("manual_only"))
        val old = JSONObject("""{"nodes":[{"node":"gway-001","automatic":true,"eligible":true}]}""")
        assertEquals(DeploymentAutomation.Unknown, readMobileDeploymentDestinations(old).single().automaticStatus)
        old.getJSONArray("nodes").getJSONObject(0).put("automatic_status", "automatic")
        assertEquals(DeploymentAutomation.Automatic, readMobileDeploymentDestinations(old).single().automaticStatus)

        val manifest = JSONObject("""{"node":"gway-005","applications":[
            {"application":"agentops","alias":"gway-agent-ops","status":"declared",
             "revision":"${"a".repeat(40)}","automatic_status":"manual_only"},
            {"application":"lcd_sound","alias":"gway-lcd-sound","status":"declared",
             "revision":"${"b".repeat(40)}"}
        ]}""")
        assertEquals(DeploymentAutomation.ManualOnly,
            watchtowerDeploymentTarget(manifest, "gway-005", "gway-agent-ops")?.automaticStatus)
        assertEquals(DeploymentAutomation.Unknown,
            watchtowerDeploymentTarget(manifest, "gway-005", "gway-lcd-sound")?.automaticStatus)
    }

}
