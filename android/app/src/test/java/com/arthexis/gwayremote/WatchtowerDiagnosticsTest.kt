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


class DiagnosticSubmissionContractTest {
    private val target=DiagnosticTarget("gway-001","site-a","CP1")
    private val id="c".repeat(32)
    private fun preview()=JSONObject("""{"schema":"ocpp-controller/diagnostic-preview/v1","node":"gway-001",
        "source_id":"site-a","charger_id":"CP1","request_id":"$id","limit":20,"service":"csms",
        "operation":"diagnostic_submit","destination":"collector","ready":true}""")

    @Test fun writeDiscoveryRequiresExactExecuteDeclarationsAndReadRoutes() {
        fun row(tool:String,scope:String) = """{"name":"ocpp_controller__$tool","source":"ocpp_controller","required_scope":"$scope","nodes":["gway-001"]}"""
        val reads=listOf("diagnostic_targets","diagnostic_history","diagnostic_analysis","diagnostic_status").map { row(it,"gway:read") }
        val writes=listOf("diagnostic_preview","diagnostic_submit").map { row(it,"gway:execute") }
        fun catalog(rows:List<String>)=JSONObject("{\"tools\":[" + rows.joinToString(",") + "]}")
        assertEquals(setOf("gway-001"),diagnosticWriteNodes(catalog(reads+writes)))
        assertTrue(diagnosticWriteNodes(catalog(reads+writes.dropLast(1))).isEmpty())
        assertTrue(diagnosticWriteNodes(catalog(reads+writes.first()+row("diagnostic_submit","gway:read"))).isEmpty())
    }

    @Test fun previewAndReceiptAreBoundToExactRequest() {
        assertTrue(parseDiagnosticPreview(preview(),target,id))
        assertFalse(parseDiagnosticPreview(preview().put("ready",false),target,id))
        for (bad in listOf(preview().put("node","gway-005"),preview().put("limit",21),
            preview().put("request_id","d".repeat(32)),preview().put("destination","local"),
            preview().put("token","private"))) {
            assertTrue(runCatching { parseDiagnosticPreview(bad,target,id) }.isFailure)
        }
        val receipt=preview().apply {
            remove("ready");remove("destination")
            put("schema","ocpp-controller/diagnostic-submission/v1")
            put("state","accepted")
            put("created_at","2026-12-03T12:00:00+00:00")
            put("updated_at","2026-12-03T12:00:01+00:00")
        }
        assertEquals("accepted",parseDiagnosticSubmission(receipt,target,id))
        assertTrue(runCatching { parseDiagnosticSubmission(receipt.put("state","received"),target,id) }.isFailure)
        assertEquals(id,diagnosticSubmissionArgs(target,id).getString("request_id"))
    }
}


class DiagnosticProgressContractTest {
    private val target=DiagnosticTarget("gway-001","site-a","CP1")
    private val id="d".repeat(32)
    private val digest="b".repeat(64)
    private val time="2026-12-03T12:00:00+00:00"
    private fun received()=JSONObject("""{"schema":"ocpp-controller/diagnostic-progress/v1","node":"gway-001",
        "source_id":"site-a","charger_id":"CP1","request_id":"$id",
        "submission":{"node":"gway-001","source_id":"site-a","charger_id":"CP1","request_id":"$id",
        "limit":20,"service":"csms","operation":"diagnostic_submit","state":"uncertain","created_at":"$time","updated_at":"$time"},
        "progress":{"csms_state":"uncertain","collector_state":"received","sha256":"$digest","bytes":35,
        "check_state":"verified","checked_at":"$time","last_verified_at":"$time"}}""")

    @Test fun verifiedReceiptCanCloseButUnconfirmedOrConflictingCannot() {
        val progress=parseDiagnosticProgress(received(),target,id)
        assertTrue(progress.mayClose)
        assertEquals(digest,progress.digest)
        for (state in listOf("unavailable","stale","conflict")) {
            val reply=received()
            reply.getJSONObject("progress").put("check_state",state)
            val value=parseDiagnosticProgress(reply,target,id)
            assertFalse(value.mayClose)
            assertEquals(digest,value.digest)
        }
        val pending=received()
        pending.getJSONObject("progress").put("collector_state","pending")
            .put("sha256",JSONObject.NULL).put("bytes",JSONObject.NULL)
        assertFalse(parseDiagnosticProgress(pending,target,id).mayClose)
        pending.getJSONObject("submission").put("state","rejected")
        assertTrue(parseDiagnosticProgress(pending,target,id).mayClose)
    }

    @Test fun exactIdentityAndEvidenceShapeAreRequired() {
        val badId=received().put("request_id","e".repeat(32))
        val badNode=received()
        badNode.getJSONObject("submission").put("node","gway-005")
        val badSize=received()
        badSize.getJSONObject("progress").put("bytes",true)
        val badDigest=received()
        badDigest.getJSONObject("progress").put("sha256","private")
        for(bad in listOf(badId,badNode,badSize,badDigest)) {
            assertTrue(runCatching { parseDiagnosticProgress(bad,target,id) }.isFailure)
        }
    }
}

class DiagnosticLabIdentityTest {
    private fun row(op:String,scope:String="gway:read",node:String="gway-001",source:String="ocpp_controller") =
        """{"name":"ocpp_controller__$op","source":"$source","required_scope":"$scope","nodes":["$node"]}"""
    private val reads=listOf("diagnostic_targets","diagnostic_history","diagnostic_analysis").map { row(it) }
    private fun catalog(rows:List<String>)=JSONObject("{\"tools\":["+rows.joinToString(",")+"]}")
    @Test fun labRequiresExactSelfIdentityAndReadRoutes() {
        val identity=row("diagnostic_identity")
        assertTrue(diagnosticLabAdvertised(catalog(reads+identity)))
        assertFalse(diagnosticLabAdvertised(catalog(reads)))
        assertFalse(diagnosticLabAdvertised(catalog(reads+row("diagnostic_identity","gway:execute"))))
        assertFalse(diagnosticLabAdvertised(catalog(reads+row("diagnostic_identity",node="gway-005"))))
        assertFalse(diagnosticLabAdvertised(catalog(reads+identity+identity)))
        assertFalse(diagnosticLabAdvertised(catalog(reads.dropLast(1)+identity)))
    }
    @Test fun identityOnlyAcceptsExactReadResponse() {
        val owner="a".repeat(24)
        fun result()=JSONObject("""{"schema":"ocpp-controller/diagnostic-identity/v1","node":"gway-001","principal_id":"$owner","scope":"read"}""")
        assertEquals(owner,parseDiagnosticIdentity(result()).principal)
        for (bad in listOf(result().put("node","gway-005"),result().put("scope","execute"),
            result().put("principal_id","bad"),result().put("token","private"),
            result().put("schema","other"))) {
            assertTrue(runCatching { parseDiagnosticIdentity(bad) }.isFailure)
        }
    }
}
