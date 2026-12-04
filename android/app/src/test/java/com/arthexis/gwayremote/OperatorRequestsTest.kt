package com.arthexis.gwayremote

import com.arthexis.gwayremote.features.requests.*
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import kotlinx.coroutines.test.runTest

class OperatorRequestsTest {
    private val id = "a".repeat(32)
    private fun record(multiple: Boolean = false, allowText: Boolean = true): JSONObject =
        JSONObject().put("seq", 1).put("state", "pending").put("answer", JSONObject.NULL)
            .put("request", JSONObject().put("id", id).put("task_id", "thread-1")
                .put("title", "Deploy").put("question", "Where?")
                .put("choices", JSONArray(listOf(JSONObject().put("id", "canary").put("label", "Canary"),
                    JSONObject().put("id", "hold").put("label", "Hold"))))
                .put("multiple", multiple).put("allow_text", allowText)
                .put("expires_at", "2026-12-03T02:00:00Z"))

    @Test fun validatesSingleMultipleAndText() {
        val single = parseOperatorRequest(record())
        assertFalse(single.canAnswer(emptySet(), ""))
        assertTrue(single.canAnswer(setOf("canary"), ""))
        assertTrue(single.canAnswer(emptySet(), "Custom"))
        assertFalse(single.canAnswer(setOf("canary", "hold"), ""))
        assertFalse(single.canAnswer(setOf("unknown"), ""))
        assertFalse(single.canAnswer(emptySet(), "a\nb"))
        assertFalse(parseOperatorRequest(record(allowText = false)).canAnswer(emptySet(), "Custom"))
        val multi = parseOperatorRequest(record(multiple = true))
        val first = multi.answer(linkedSetOf("hold", "canary"), "Custom")
        val retry = multi.answer(linkedSetOf("canary", "hold"), "Custom")
        assertEquals(first.getString("id"), retry.getString("id"))
        assertEquals("canary", first.getJSONArray("selected").getString(0))
        assertNotEquals(first.getString("id"), multi.answer(setOf("hold"), "").getString("id"))
        assertFalse(single.copy(state = "expired").canAnswer(setOf("canary"), ""))
    }

    @Test fun notificationPolicyAfterRestartAndRepeatedPoll() {
        repeat(3) {
            assertEquals(RequestNoticeDecision.SHOW, requestNoticeDecision("same", "same", true))
        }
        assertEquals(RequestNoticeDecision.CLEAR, requestNoticeDecision("same", "same", false))
        assertEquals(RequestNoticeDecision.SHOW, requestNoticeDecision("same", "same", true))
    }

    @Test fun stalePollCannotShowOrClearForNewIdentity() {
        for (pending in listOf(true, false)) {
            assertEquals(RequestNoticeDecision.IGNORE, requestNoticeDecision("old", "new", pending))
            assertEquals(RequestNoticeDecision.IGNORE, requestNoticeDecision("old", "", pending))
        }
    }

    @Test fun foregroundPollingBackoffIsBoundedAndResets() {
        assertEquals(10_000L, requestPollDelayMs(0))
        assertEquals(20_000L, requestPollDelayMs(nextRequestPollFailures(0, false)))
        assertEquals(60_000L, requestPollDelayMs(3))
        assertEquals(3, nextRequestPollFailures(3, false))
        assertEquals(2, nextRequestPollFailures(2, null))
        assertEquals(0, nextRequestPollFailures(3, true))
    }

    @Test fun noticeLedgerSurvivesRestartAndStoreSequenceReset() {
        val row = parseOperatorRequest(record().put("created_at", "2026-12-03T01:50:00Z"))
        val first = updateNoticeLedger(NoticeLedger(), emptySet(), listOf(row))
        assertTrue(first.alert)
        val reopened = first.ledger.copy(claims = decodeNoticeClaims(encodeNoticeClaims(first.ledger.claims)))
        assertFalse(updateNoticeLedger(reopened, emptySet(), listOf(row)).alert)
        assertTrue(updateNoticeLedger(reopened, emptySet(), listOf(row.copy(id = "b".repeat(32)))).alert)
        assertEquals(first.ledger, updateNoticeLedger(reopened, emptySet(), emptyList()).ledger)
    }

    @Test fun ledgerPrunesOnlyAtAuthoritativeGraceBoundary() {
        val row = parseOperatorRequest(record().put("created_at", "2026-12-03T01:50:00Z"))
        val first = updateNoticeLedger(NoticeLedger(), emptySet(), listOf(row)).ledger
        val next = row.copy(id = "b".repeat(32), expires = "2026-12-04T03:00:00Z", createdAt = "2026-12-04T01:59:59Z")
        val before = updateNoticeLedger(first, emptySet(), listOf(next)).ledger
        assertTrue(before.claims.containsKey(requestHash(id)))
        val at = updateNoticeLedger(before, emptySet(), listOf(next.copy(createdAt = "2026-12-04T02:00:00Z"))).ledger
        assertFalse(at.claims.containsKey(requestHash(id)))
        val rollback = updateNoticeLedger(at, emptySet(), listOf(row))
        assertEquals(at.floor, rollback.ledger.floor)
        assertFalse(rollback.alert)
    }

    @Test fun legacyMigrationAndCapacityFailClosed() {
        val legacy = setOf(requestHash(id))
        val waiting = updateNoticeLedger(NoticeLedger(), legacy, emptyList()).ledger
        assertEquals(Long.MAX_VALUE, waiting.claims.getValue(requestHash(id)))
        val row = parseOperatorRequest(record().put("created_at", "2026-12-03T01:50:00Z"))
        val migrated = updateNoticeLedger(waiting, emptySet(), listOf(row))
        assertFalse(migrated.alert)
        assertEquals(java.time.Instant.parse(row.expires).epochSecond + NOTICE_GRACE_SECONDS, migrated.ledger.claims.getValue(requestHash(id)))
        val unknown = requestHash("unobserved")
        val unknownLedger = updateNoticeLedger(migrated.ledger, setOf(unknown), listOf(row)).ledger
        assertEquals(Long.MAX_VALUE, unknownLedger.claims.getValue(unknown))
        val full = NoticeLedger(claims = (1..4096).associate { requestHash(it.toString()) to Long.MAX_VALUE })
        assertThrows(IllegalArgumentException::class.java) { updateNoticeLedger(full, emptySet(), listOf(row)) }
        assertFalse(updateNoticeLedger(NoticeLedger(), emptySet(), listOf(row.copy(createdAt = null))).alert)
    }

    @Test fun invalidationAcceptsOnlyCurrentLocalBinding() {
        val binding = requestNoticeBinding("mobile-token")
        assertTrue(acceptsRequestInvalidation(binding, "mobile-token"))
        assertFalse(acceptsRequestInvalidation(binding, "replacement-token"))
        assertFalse(acceptsRequestInvalidation(binding, ""))
        assertFalse(acceptsRequestInvalidation(requestNoticeBinding("gwr_invalid"), "gwr_invalid"))
    }

    @Test fun pollingWindowAndDialogRevalidation() {
        assertEquals(1, requestPollPages(0))
        assertEquals(3, requestPollPages(3))
        assertEquals(5, requestPollPages(99))
        val pending = parseOperatorRequest(record())
        assertTrue(currentPending(listOf(pending), id))
        assertFalse(currentPending(emptyList(), id))
        assertFalse(currentPending(listOf(pending.copy(state = "expired")), id))
    }

    @Test fun noticeScanRotatesAndRecoversAfterStoreReset() = runTest {
        val template = parseOperatorRequest(record())
        val calls = mutableListOf<Long>()
        suspend fun fetch(after: Long): RequestPage {
            calls.add(after)
            val rows = ((after + 1)..minOf(after + 20, 140L)).map { seq ->
                template.copy(seq = seq, id = seq.toString().padStart(32, '0'))
            }
            return RequestPage(rows, rows.lastOrNull()?.seq ?: after, after + 20 < 140)
        }
        val first = scanPendingNotices(0, ::fetch)
        assertEquals(listOf(0L, 20L, 40L, 60L, 80L), calls)
        assertEquals(100L, first.resume)
        calls.clear()
        val next = scanPendingNotices(first.resume, ::fetch)
        assertEquals(listOf(0L, 100L, 120L), calls)
        assertEquals(0L, next.resume)
        assertEquals(60, next.items.size)
        calls.clear()
        val reset = scanPendingNotices(999, ::fetch)
        assertEquals(listOf(0L, 999L), calls)
        assertEquals(0L, reset.resume)
        assertEquals(20, reset.items.size)
    }

    @Test fun validatesPageAndCredential() {
        val page = JSONObject().put("items", JSONArray(listOf(record())))
            .put("next_cursor", 1).put("has_more", false)
        assertEquals(id, parseRequestPage(page, 0).items.single().id)
        assertThrows(IllegalArgumentException::class.java) { parseRequestPage(page, 1) }
        page.put("next_cursor", 2)
        assertThrows(IllegalArgumentException::class.java) { parseRequestPage(page, 0) }
        assertFalse(validRequestToken("gwr_" + "a".repeat(24) + "_token"))
        assertTrue(validRequestToken("mobile-token"))
        assertEquals("mobile-token", mobileRequestToken("https://remote.arthexis.com", "mobile-token"))
        assertEquals("", mobileRequestToken("https://example.invalid", "mobile-token"))
        assertEquals("", mobileRequestToken("http://remote.arthexis.com", "mobile-token"))
    }
}
