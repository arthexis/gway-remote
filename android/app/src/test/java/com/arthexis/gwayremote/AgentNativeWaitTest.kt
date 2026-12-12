package com.arthexis.gwayremote

import org.json.JSONObject
import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test
import java.time.Instant

class AgentNativeWaitTest {
    private val now = Instant.parse("2026-12-04T04:00:00Z")
    private fun wait() = JSONObject().put("state","waiting").put("generation",2)
        .put("sequence",1).put("request_count",2).put("delivery_confirmed",false)
        .put("updated_at",now.toString()).put("expires_at",now.plusSeconds(600).toString())
        .put("question","PRIVATE")
    @Test fun exactStatusAndExpiry() {
        assertTrue(nativeWaitLabel(wait(),now).contains("2 question"))
        assertTrue(nativeWaitLabel(wait(),now.plusSeconds(601)).contains("expired"))
        assertEquals("Reply delivery uncertain",nativeWaitLabel(wait().put("state","reply_pending"),now))
        assertEquals("Reply sent; confirmation pending",nativeWaitLabel(wait().put("state","reply_sent"),now))
        assertEquals("Question status unavailable",nativeWaitLabel(wait().put("state","resolved"),now))
        assertEquals("Reply confirmed by Codex",nativeWaitLabel(wait().put("state","resolved").put("delivery_confirmed",true),now))
        assertEquals("Question status unavailable",nativeWaitLabel(wait().put("generation",999),now))
    }
    @Test fun oldAndDuplicateProjection() {
        val row = JSONObject().put("issue","owner/repo#1").put("at",now.toString()).put("native_wait",wait())
        val duplicate = JSONObject(row.toString()).put("issue","Owner/Repo#1").put("at","2026-12-04T04:00:00.000Z")
        val rows = nativeWaitRows(JSONObject().put("reservations",JSONArray().put(row).put(duplicate)),now)
        assertEquals(1,rows.size)
        assertEquals(2,rows[0].generation)
        assertFalse(rows[0].label.contains("PRIVATE"))
        assertTrue(nativeWaitRows(JSONObject(),now).isEmpty())
    }
    @Test fun sharedNativeWaitContract() {
        val resource = requireNotNull(javaClass.classLoader?.getResourceAsStream("native_wait_contract.json"))
        val cases = JSONArray(resource.bufferedReader().use { it.readText() })
        for (i in 0 until cases.length()) {
            val case = cases.getJSONObject(i)
            assertEquals(case.getString("android"), nativeWaitLabel(case.getJSONObject("wait"), now.plusSeconds(case.getLong("offset"))))
        }
    }
    @Test fun noninteractiveDispatchDoesNotProjectQuestion() {
        val ordinary = JSONObject().put("issue","owner/repo#2").put("at",now.toString())
            .put("state","accepted").put("progress",JSONObject().put("phase","executing"))
        val historical = JSONObject().put("issue","owner/repo#1").put("at",now.toString())
            .put("native_wait",wait().put("state","abandoned"))
        val admission = JSONObject().put("reservations",JSONArray().put(ordinary).put(historical))
        val rows = nativeWaitRows(admission,now)
        assertEquals(1,rows.size)
        assertEquals("owner/repo#1",rows[0].issue)
        assertEquals("Wait abandoned; outcome unconfirmed",rows[0].label)
    }
    @Test fun nonterminalLifecycle() {
        listOf("quota_suspended","external_waiting","quota_resume_queued","quota_resume_uncertain","yielded").forEach {
            val state = AgentSubmissionStatus.parse(it)
            assertNotEquals(AgentSubmissionStatus.UNKNOWN,state)
            assertFalse(state.terminal)
        }
    }
}
