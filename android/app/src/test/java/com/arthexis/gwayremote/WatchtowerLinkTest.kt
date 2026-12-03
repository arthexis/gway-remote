package com.arthexis.gwayremote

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
}
