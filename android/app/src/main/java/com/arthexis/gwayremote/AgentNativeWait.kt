package com.arthexis.gwayremote

import java.time.Instant
import org.json.JSONObject

/** Passive display of the exact dispatch snapshot; never a question/answer or notification source. */
internal data class AgentNativeWait(val issue: String, val at: Instant, val generation: Int,
    val label: String)

internal fun nativeWaitLabel(wait: JSONObject, now: Instant): String {
    if (wait.optString("state") == "unavailable") return "Question status unavailable"
    return runCatching {
        fun bounded(key: String, range: IntRange): Int {
            val value = wait.get(key)
            require(value is Number && value.toDouble() in range.first.toDouble()..range.last.toDouble()
                && value.toDouble() == value.toInt().toDouble())
            return value.toInt()
        }
        bounded("generation", 0..256)
        bounded("sequence", 1..128)
        val count = bounded("request_count", 1..4)
        val updated = Instant.parse(wait.getString("updated_at"))
        val expires = Instant.parse(wait.getString("expires_at"))
        require(!updated.isAfter(now))
        val confirmed = wait.get("delivery_confirmed")
        require(confirmed is Boolean)
        val state = wait.getString("state")
        require(!confirmed || state in setOf("resolved", "turn_ended"))
        when (state) {
            "waiting" -> if (!now.isBefore(expires)) "Question expired; outcome unconfirmed"
                else "$count question(s) recorded; check operator requests"
            "reply_pending" -> "Reply delivery uncertain"
            "reply_sent" -> "Reply sent; confirmation pending"
            "resolved" -> if (confirmed) "Reply confirmed by Codex" else "Question status unavailable"
            "abandoned" -> "Wait abandoned; outcome unconfirmed"
            "expired_unconfirmed" -> "Question expired; outcome unconfirmed"
            "turn_ended" -> "Turn ended; check execution outcome"
            else -> "Question status unavailable"
        }
    }.getOrDefault("Question status unavailable")
}

internal fun nativeWaitRows(admission: JSONObject?, now: Instant = Instant.now()): List<AgentNativeWait> {
    val reservations = admission?.optJSONArray("reservations") ?: return emptyList()
    val seen = mutableSetOf<Pair<String, Instant>>()
    return (0 until minOf(reservations.length(), 3)).mapNotNull { index ->
        val row = reservations.optJSONObject(index) ?: return@mapNotNull null
        val issue = row.optString("issue")
        if (!issue.matches(Regex("[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}#[1-9][0-9]*"))) return@mapNotNull null
        val at = runCatching { Instant.parse(row.getString("at")) }.getOrNull() ?: return@mapNotNull null
        val wait = row.optJSONObject("native_wait") ?: return@mapNotNull null
        if (!seen.add(issue.lowercase(java.util.Locale.ROOT) to at)) return@mapNotNull null
        AgentNativeWait(issue, at, wait.optInt("generation", 0).coerceIn(0,256), nativeWaitLabel(wait, now))
    }
}
