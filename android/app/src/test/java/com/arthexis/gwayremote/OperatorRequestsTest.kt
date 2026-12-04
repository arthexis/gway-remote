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

    @Test fun durableNoticeClaimsSurviveSequenceResetAndRestart() {
        val first = requireNotNull(requestNoticeClaims(null, "a", emptySet(), listOf("old")))
        assertNull(requestNoticeClaims("a", "a", first.toSet(), listOf("old")))
        val restored = requireNotNull(requestNoticeClaims("a", "a", first, listOf("new")))
        assertEquals(2, restored.size)
        assertNull(requestNoticeClaims("a", "a", restored, listOf("new", "old")))
        assertEquals(1, requestNoticeClaims("a", "b", restored, listOf("old"))!!.size)
        assertNull(requestNoticeClaims("a", "a", restored, emptyList()))
        assertThrows(IllegalArgumentException::class.java) {
            requestNoticeClaims("a", "a", (1..4096).map { it.toString() }.toSet(), listOf("new"))
        }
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
