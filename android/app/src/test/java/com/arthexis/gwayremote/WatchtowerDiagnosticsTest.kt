package com.arthexis.gwayremote

import com.arthexis.gwayremote.features.watchtower.*
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class WatchtowerDiagnosticsTest {
    private val target=DiagnosticTarget("gway-001","site-a","CP1")
    private val digest="a".repeat(64)
    private val rid="b".repeat(32)
    private val time="2026-12-03T12:00:00+00:00"

    @Test fun catalogRequiresAllThreeExactReadDeclarations() {
        fun row(tool:String,scope:String="gway:read",source:String="ocpp_controller") =
            """{"name":"ocpp_controller__$tool","source":"$source","required_scope":"$scope","nodes":["gway-001"]}"""
        val complete=listOf(row("diagnostic_targets"),row("diagnostic_history"),row("diagnostic_analysis"))
        fun catalog(rows:List<String>)=JSONObject("{\"tools\":[" + rows.joinToString(",") + "]}")
        assertEquals(setOf("gway-001"),diagnosticReadNodes(catalog(complete)))
        assertTrue(diagnosticReadNodes(catalog(complete.dropLast(1))).isEmpty())
        assertTrue(diagnosticReadNodes(catalog(complete.dropLast(1)+row("diagnostic_analysis","gway:execute"))).isEmpty())
        assertTrue(diagnosticReadNodes(catalog(complete+complete.first())).isEmpty())
    }

    @Test fun targetBindingIsExplicitAndExact() {
        val json=JSONObject("""{"schema":"ocpp-controller/diagnostic-targets/v1","node":"gway-001","charger_id":"CP1","source_ids":["site-b","site-a"]}""")
        assertEquals(listOf(target,DiagnosticTarget("gway-001","site-b","CP1")),parseDiagnosticTargets(json,"gway-001","CP1"))
        assertTrue(runCatching { parseDiagnosticTargets(json,"gway-005","CP1") }.isFailure)
        json.put("source_ids",org.json.JSONArray(listOf("../bad")))
        assertTrue(runCatching { parseDiagnosticTargets(json,"gway-001","CP1") }.isFailure)
    }

    private fun history()=JSONObject("""{
        "schema":"ocpp-reports/diagnostic-history/v1","node":"gway-001","source_id":"site-a","charger_id":"CP1",
        "page":1,"event_page":1,"data":{
        "total":1,"request_total":1,"pending":1,"latest":"$time","has_next":false,"protocol_has_next":false,
        "archives":[{"sha256":"$digest","bytes":35,"received_at":"$time"}],
        "requests":[{"request_id":"$rid","state":"pending","window_start":"$time","expires_at":"$time","has_archive":false,"sha256":null,"bytes":null}],
        "protocol_events":[{"event_id":1,"at":"$time","action":"DiagnosticsStatusNotification","direction":"in","diagnostic_status":"Uploaded","candidate_request":"$rid","correlation":"temporal"}]}}""")

    @Test fun uploadedRemainsIndependentAndUnexpectedFieldsFailClosed() {
        val parsed=parseDiagnosticHistory(history(),target,1,1)
        assertEquals("Uploaded",parsed.events.single().status)
        assertEquals("pending",parsed.requests.single().state)
        assertFalse(parsed.requests.single().archive)
        assertEquals(digest,parsed.archives.single().digest)
        assertTrue(runCatching { parseDiagnosticHistory(history().put("node","gway-005"),target,1,1) }.isFailure)
        assertTrue(runCatching { parseDiagnosticHistory(history(),target,2,1) }.isFailure)
        val raw=history()
        raw.getJSONObject("data").getJSONArray("archives").getJSONObject(0).put("filename","private")
        assertTrue(runCatching { parseDiagnosticHistory(raw,target,1,1) }.isFailure)
    }

    @Test fun findingsValidateArchiveAndCoverageWithoutRawText() {
        val json=JSONObject("""{"schema":"ocpp-reports/diagnostic-analysis/v1","node":"gway-001","source_id":"site-a","charger_id":"CP1","sha256":"$digest",
        "data":{"eligible":1,"scanned":1,"skipped":0,"bytes":35,"lines":2,"matched":1,"errors":0,"warnings":1,"partial":false,"unavailable":false,
        "groups":[{"category":"ntp","severity":"warning","count":1,"references":[{"member":0,"line":2}]}]}}""")
        val result=parseDiagnosticAnalysis(json,target,digest)
        assertEquals(listOf(0 to 2),result.groups.single().references)
        assertEquals(1L,result.warnings)
        assertTrue(runCatching { parseDiagnosticAnalysis(json,target,"c".repeat(64)) }.isFailure)
        json.getJSONObject("data").getJSONArray("groups").getJSONObject(0).getJSONArray("references").getJSONObject(0).put("text","secret")
        assertTrue(runCatching { parseDiagnosticAnalysis(json,target,digest) }.isFailure)
    }
}
