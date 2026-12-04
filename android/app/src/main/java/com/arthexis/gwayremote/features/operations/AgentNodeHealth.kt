package com.arthexis.gwayremote.features.operations

import org.json.JSONObject
import java.time.Instant

internal enum class AgentNodeAvailability { USABLE, BLOCKED, UNKNOWN }
internal data class AgentNodeHealth(
    val availability: AgentNodeAvailability,
    val label: String,
    val running: Boolean = false,
)

/** A live status response and a current session quota are not, on their own, admission proofs. */
internal fun agentNodeHealth(
    status: JSONObject?,
    mayExecute: Boolean?,
    now: Instant,
    offline: Boolean = false,
    stale: Boolean = false,
): AgentNodeHealth {
    fun unknown(label: String, running: Boolean = false) =
        AgentNodeHealth(AgentNodeAvailability.UNKNOWN, label, running)
    if (stale) return unknown("Estado desactualizado")
    if (offline) return AgentNodeHealth(AgentNodeAvailability.BLOCKED, "Fuera de línea")
    val data = status ?: return unknown("Estado sin verificar")
    val admission = data.optJSONObject("admission") ?: return unknown("Estado sin verificar")
    val state = admission.optString("state")
    val running = state == "running"
    if (mayExecute == false) return unknown("Solo lectura", running)
    if (admission.opt("available") == false)
        return AgentNodeHealth(AgentNodeAvailability.BLOCKED, "Sin capacidad de admisión", running)
    val quota = data.optJSONObject("budget")
    val windows = listOf("five_hour", "weekly").map { currentQuota(quota?.optJSONObject(it), now) }
    if (windows.any { it == null }) return unknown("Cuota sin verificar", running)
    if (mayExecute != true || admission.opt("available") != true ||
        state !in setOf("idle", "running", "reserved"))
        return unknown("Admisión sin verificar", running)
    // Historical session quota currently lacks this evidence; do not read
    // pickup/coordination membership or manufacture it from an account token.
    val authority = data.optJSONObject("quota_authority") ?: return unknown("Identidad de cuota sin verificar", running)
    if (authority.opt("account_match") != true)
        return unknown("Identidad de cuota sin verificar", running)
    if (authority.opt("ordinary_usage_allowed") == false)
        return AgentNodeHealth(AgentNodeAvailability.BLOCKED, "Cuenta sin uso disponible", running)
    if (authority.opt("ordinary_usage_allowed") != true)
        return unknown("Identidad de cuota sin verificar", running)
    if (windows.any { it == 0.0 })
        return AgentNodeHealth(AgentNodeAvailability.BLOCKED, "Cuota agotada", running)
    return AgentNodeHealth(AgentNodeAvailability.USABLE, "Disponible", running)
}

private fun currentQuota(window: JSONObject?, now: Instant): Double? {
    if (window == null || window.opt("available") != true ||
        (window.opt("source") as? String).isNullOrBlank()) return null
    val value = (window.opt("remaining_percent") as? Number)?.toDouble()
        ?.takeIf { it in 0.0..100.0 } ?: return null
    val observed = runCatching { Instant.parse(window.optString("observed_at")) }.getOrNull()
        ?: return null
    if (observed.isAfter(now) || observed.isBefore(now.minusSeconds(3600))) return null
    val reset = (window.opt("resets_at") as? String)?.let {
        runCatching { Instant.parse(it) }.getOrNull() ?: return null
    }
    return value.takeIf { reset == null || reset.isAfter(now) }
}
