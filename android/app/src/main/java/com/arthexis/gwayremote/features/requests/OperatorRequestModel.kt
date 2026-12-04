package com.arthexis.gwayremote.features.requests

import org.json.JSONArray
import org.json.JSONObject
import java.security.MessageDigest
import java.time.Instant

internal const val REQUEST_ORIGIN = "https://remote.arthexis.com"
internal const val REQUEST_PATH = "/api/operator-requests"
internal const val REQUEST_PAGE = 20
internal val requestIdPattern = Regex("[a-f0-9]{32}")
private val choiceIdPattern = Regex("[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
internal fun validRequestToken(token: String) =
    com.arthexis.gwayremote.features.feed.validMobileFeedKey(token) && !token.startsWith("gwr_")

internal fun mobileRequestToken(endpoint: String, token: String): String =
    if (validRequestToken(token) && runCatching {
        com.arthexis.gwayremote.features.feed.mobileFeedOrigin(endpoint.ifBlank { REQUEST_ORIGIN }) == REQUEST_ORIGIN
    }.getOrDefault(false)) token else ""

internal fun requestHash(value: String): String = MessageDigest.getInstance("SHA-256")
    .digest(value.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it.toInt() and 255) }

internal data class RequestChoice(val id: String, val label: String)
internal data class OperatorRequest(
    val seq: Long, val id: String, val task: String, val title: String, val question: String,
    val choices: List<RequestChoice>, val multiple: Boolean, val allowText: Boolean,
    val expires: String, val state: String, val answerId: String? = null, val createdAt: String? = null
) {
    fun canAnswer(selected: Set<String>, text: String): Boolean =
        state == "pending" && selected.all { id -> choices.any { it.id == id } } &&
            (multiple || selected.size <= 1) && text.length <= 2048 &&
            text.none { it.code < 32 || it.code in 127..159 } &&
            (allowText || text.isBlank()) && (selected.isNotEmpty() || (allowText && text.isNotBlank()))

    // Identical answers use the same receipt ID across ambiguous network failures.
    // Neither drafts nor plaintext answers are written to persistent storage.
    fun answer(selected: Set<String>, text: String): JSONObject {
        require(canAnswer(selected, text))
        val keys = choices.map { it.id }.filter { it in selected }
        val value = JSONObject().put("selected", JSONArray(keys))
            .put("text", if (text.isBlank()) JSONObject.NULL else text)
        val idempotency = requestHash(id + "\n" + value.toString()).take(32)
        return value.put("id", idempotency)
    }
}

internal fun parseOperatorRequest(row: JSONObject): OperatorRequest {
    val request = row.getJSONObject("request")
    val id = request.getString("id")
    val seq = row.getLong("seq")
    require(id.matches(requestIdPattern) && seq > 0)
    val title = request.getString("title")
    val question = request.getString("question")
    val task = request.getString("task_id")
    require(title.isNotBlank() && title.length <= 160 && question.isNotBlank() && question.length <= 2048)
    require(task.isNotBlank() && task.length <= 256)
    val array = request.getJSONArray("choices")
    require(array.length() <= 8)
    val choices = (0 until array.length()).map {
        val choice = array.getJSONObject(it)
        val key = choice.getString("id")
        val label = choice.getString("label")
        require(key.matches(choiceIdPattern) && label.isNotBlank() && label.length <= 160)
        RequestChoice(key, label)
    }
    require(choices.map { it.id }.distinct().size == choices.size)
    val multiple = request.getBoolean("multiple")
    val allowText = request.getBoolean("allow_text")
    require(choices.isNotEmpty() || allowText)
    require(!multiple || choices.size >= 2)
    val expiry = request.getString("expires_at")
    Instant.parse(expiry)
    val state = row.getString("state")
    require(state in setOf("pending", "answered", "cancelled", "expired"))
    val answerId = if (state == "answered") row.getJSONObject("answer").getString("id")
        .also { require(it.matches(requestIdPattern)) } else null
    val createdAt = row.optString("created_at", "").takeIf { it.isNotBlank() }
    if (createdAt != null) require(Instant.parse(createdAt) < Instant.parse(expiry))
    return OperatorRequest(seq, id, task, title, question, choices, multiple, allowText, expiry, state, answerId, createdAt)
}

internal data class RequestPage(val items: List<OperatorRequest>, val next: Long, val more: Boolean)

internal fun parseRequestPage(row: JSONObject, after: Long): RequestPage {
    val array = row.getJSONArray("items")
    require(array.length() <= REQUEST_PAGE)
    val items = (0 until array.length()).map { parseOperatorRequest(array.getJSONObject(it)) }
    require(items.all { it.state == "pending" && it.seq > after })
    require(items.zipWithNext().all { (a, b) -> a.seq < b.seq })
    require(items.map { it.id }.distinct().size == items.size)
    val next = row.getLong("next_cursor")
    val more = row.getBoolean("has_more")
    require(next == (items.lastOrNull()?.seq ?: after))
    require(!more || items.isNotEmpty())
    return RequestPage(items, next, more)
}

// Foreground-only cadence. Skipped work neither resets nor increases backoff.
internal fun nextRequestPollFailures(previous: Int, outcome: Boolean?): Int = when (outcome) {
    true -> 0
    false -> (previous + 1).coerceAtMost(3)
    null -> previous.coerceIn(0, 3)
}
internal fun requestPollDelayMs(failures: Int): Long =
    (10_000L * (1L shl failures.coerceIn(0, 3))).coerceAtMost(60_000L)

internal const val REQUEST_POLL_MAX_PAGES = 5
internal fun requestPollPages(loaded: Int): Int = loaded.coerceIn(1, REQUEST_POLL_MAX_PAGES)
internal fun currentPending(items: List<OperatorRequest>, id: String): Boolean =
    items.any { it.id == id && it.state == "pending" }

// Only authenticated store-created timestamps can advance this conservative floor.
// Empty pages and the phone wall clock provide no time evidence.
internal const val NOTICE_GRACE_SECONDS = 86400L
internal const val NOTICE_MAX_TTL_SECONDS = 7 * NOTICE_GRACE_SECONDS
internal data class NoticeLedger(val floor: Long = 0, val claims: Map<String, Long> = emptyMap())
internal data class NoticeUpdate(val ledger: NoticeLedger, val alert: Boolean)
internal fun requestNoticeBinding(token: String) = requestHash("operator-notice-v1\n$REQUEST_ORIGIN\n$token")
internal fun acceptsRequestInvalidation(expectedBinding: String, token: String): Boolean =
    validRequestToken(token) && expectedBinding == requestNoticeBinding(token)

internal fun updateNoticeLedger(previous: NoticeLedger, legacy: Set<String>, rows: List<OperatorRequest>): NoticeUpdate {
    val floor = maxOf(previous.floor, rows.mapNotNull { it.createdAt?.let { stamp -> Instant.parse(stamp).epochSecond } }.maxOrNull() ?: 0L)
    val claims = previous.claims.filterValues { it > floor }.toMutableMap()
    // With no trusted time, preserve legacy receipts until evidence arrives.
    val migrationExpiry = if (floor > 0) floor + NOTICE_MAX_TTL_SECONDS + NOTICE_GRACE_SECONDS else Long.MAX_VALUE
    legacy.forEach { claims.putIfAbsent(it, migrationExpiry) }
    if (floor > 0) claims.replaceAll { _, expiry -> if (expiry == Long.MAX_VALUE) migrationExpiry else expiry }
    var alert = false
    for (row in rows) {
        val expires = Instant.parse(row.expires).epochSecond
        if (row.state != "pending" || expires <= floor || row.createdAt == null) continue
        val key = requestHash(row.id)
        if (!claims.containsKey(key)) alert = true
        claims[key] = maxOf(claims[key] ?: 0L, expires + NOTICE_GRACE_SECONDS)
    }
    require(claims.size <= 4096) { "operator notice ledger capacity" }
    return NoticeUpdate(NoticeLedger(floor, claims), alert)
}

// Preferences store only hashed IDs and integer deadlines, never question data.
internal fun encodeNoticeClaims(claims: Map<String, Long>): Set<String> =
    claims.map { (key, expiry) -> "$key:$expiry" }.toSet()
internal fun decodeNoticeClaims(encoded: Set<String>): Map<String, Long> {
    require(encoded.size <= 4096)
    val claims = encoded.associate { value ->
        val key = value.substringBefore(':')
        require(key.matches(Regex("[a-f0-9]{64}")))
        val expiry = value.substringAfter(':', "").toLong()
        require(expiry > 0)
        key to expiry
    }
    require(claims.size == encoded.size)
    return claims
}
