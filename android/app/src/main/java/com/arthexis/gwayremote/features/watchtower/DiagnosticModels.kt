package com.arthexis.gwayremote.features.watchtower

import org.json.JSONObject
import java.time.OffsetDateTime

internal val diagnosticSourceId = Regex("[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
internal val diagnosticChargerId = Regex("[A-Za-z0-9][A-Za-z0-9_-]{0,95}")
internal val diagnosticDigest = Regex("[0-9a-f]{64}")
private val diagnosticRequestId = Regex("[0-9a-f]{32}")

internal fun diagnosticReadNodes(catalog: JSONObject): Set<String> =
    listOf("diagnostic_targets", "diagnostic_history", "diagnostic_analysis")
        .map { advertisedWatchtowerNodes(catalog, "ocpp_controller__" + it, "ocpp_controller", "gway:read") }
        .reduce { a, b -> a.intersect(b) }

internal const val DIAGNOSTIC_LAB_NODE = "gway-001"
internal const val DIAGNOSTIC_LAB_CHARGER = "SIM-DIAG-001"

internal fun diagnosticLabAdvertised(catalog: JSONObject): Boolean =
    advertisedWatchtowerNodes(catalog,"ocpp_controller__diagnostic_identity","ocpp_controller","gway:read") ==
        setOf(DIAGNOSTIC_LAB_NODE) && DIAGNOSTIC_LAB_NODE in diagnosticReadNodes(catalog)

internal data class DiagnosticIdentity(val principal: String)

internal fun parseDiagnosticIdentity(json: JSONObject): DiagnosticIdentity {
    json.exact("schema","node","principal_id","scope")
    require(json.string("schema")=="ocpp-controller/diagnostic-identity/v1" &&
        json.string("node")==DIAGNOSTIC_LAB_NODE && json.string("scope")=="read")
    return DiagnosticIdentity(json.string("principal_id").also { require(it.matches(Regex("[0-9a-f]{24}"))) })
}

internal data class DiagnosticTarget(val node: String, val source: String, val charger: String) {
    init {
        require(fleetNodeId.matches(node) && diagnosticSourceId.matches(source) && diagnosticChargerId.matches(charger))
    }
    fun arguments() = JSONObject().put("node", node).put("source_id", source).put("charger_id", charger)
}

internal data class DiagnosticArchive(val digest: String, val size: Long, val receivedAt: String)
internal data class DiagnosticRequest(val id: String, val state: String, val expiresAt: String, val archive: Boolean)
internal data class DiagnosticEvent(val action: String, val at: String, val direction: String?, val status: String?, val correlation: String)
internal data class DiagnosticHistory(
    val archives: List<DiagnosticArchive>, val requests: List<DiagnosticRequest>, val events: List<DiagnosticEvent>,
    val total: Long, val pending: Long, val hasNext: Boolean, val eventsHaveNext: Boolean
)
internal data class DiagnosticFinding(val category: String, val severity: String, val count: Long, val references: List<Pair<Int, Int>>)
internal data class DiagnosticAnalysis(
    val unavailable: Boolean, val partial: Boolean = false, val scanned: Long = 0,
    val eligible: Long = 0, val bytes: Long = 0, val errors: Long = 0, val warnings: Long = 0,
    val groups: List<DiagnosticFinding> = emptyList()
)

private fun JSONObject.exact(vararg names: String) { require(keys().asSequence().toSet() == names.toSet()) }
private fun JSONObject.string(key: String): String = (get(key) as? String) ?: error("Invalid diagnostic field")
private fun JSONObject.optionalString(key: String): String? = if (isNull(key)) null else string(key)
private fun JSONObject.number(key: String, max: Long = Long.MAX_VALUE, min: Long = 0): Long {
    val raw = get(key)
    require(raw is Int || raw is Long)
    return (raw as Number).toLong().also { require(it in min..max) }
}
private fun JSONObject.bool(key: String): Boolean = (get(key) as? Boolean) ?: error("Invalid diagnostic flag")
private fun JSONObject.timestamp(key: String): String = string(key).also {
    require(it.length <= 64); OffsetDateTime.parse(it)
}
private fun JSONObject.rows(key: String, max: Int): List<JSONObject> {
    val array = getJSONArray(key)
    require(array.length() <= max)
    return (0 until array.length()).map(array::getJSONObject)
}
private fun JSONObject.bound(target: DiagnosticTarget, schema: String) {
    require(string("schema") == schema && string("node") == target.node &&
        string("source_id") == target.source && string("charger_id") == target.charger)
}

internal fun parseDiagnosticTargets(json: JSONObject, node: String, charger: String): List<DiagnosticTarget> {
    json.exact("schema", "node", "charger_id", "source_ids")
    require(json.string("schema") == "ocpp-controller/diagnostic-targets/v1" &&
        json.string("node") == node && json.string("charger_id") == charger)
    val array = json.getJSONArray("source_ids")
    require(array.length() <= 32)
    val sources = (0 until array.length()).map { array.get(it) as? String ?: error("Invalid diagnostic source") }
    require(sources.distinct().size == sources.size)
    return sources.sorted().map { DiagnosticTarget(node, it, charger) }
}

internal fun parseDiagnosticHistory(json: JSONObject, target: DiagnosticTarget, page: Int, eventPage: Int): DiagnosticHistory {
    json.exact("schema", "node", "source_id", "charger_id", "page", "event_page", "data")
    json.bound(target, "ocpp-reports/diagnostic-history/v1")
    require(json.number("page",1000,1) == page.toLong() && json.number("event_page",1000,1) == eventPage.toLong())
    val data = json.getJSONObject("data")
    data.exact("total","request_total","pending","latest","has_next","protocol_has_next","archives","requests","protocol_events")
    val total = data.number("total")
    val pending = data.number("pending")
    require(pending <= data.number("request_total"))
    if (!data.isNull("latest")) data.timestamp("latest")
    val archives = data.rows("archives",25).map {
        it.exact("sha256","bytes","received_at")
        val digest = it.string("sha256").also { id -> require(diagnosticDigest.matches(id)) }
        DiagnosticArchive(digest,it.number("bytes",104857600),it.timestamp("received_at"))
    }
    val requests = data.rows("requests",25).map {
        it.exact("request_id","state","window_start","expires_at","has_archive","sha256","bytes")
        val id = it.string("request_id").also { id -> require(diagnosticRequestId.matches(id)) }
        val state = it.string("state").also { state -> require(state in setOf("pending","expired","revoked","received")) }
        it.timestamp("window_start")
        val archived = it.bool("has_archive")
        if (archived) {
            require(state == "received" && diagnosticDigest.matches(it.string("sha256")))
            it.number("bytes",104857600)
        } else require(it.isNull("sha256") && it.isNull("bytes"))
        DiagnosticRequest(id,state,it.timestamp("expires_at"),archived)
    }
    val events = data.rows("protocol_events",50).map {
        it.exact("event_id","at","action","direction","diagnostic_status","candidate_request","correlation")
        it.number("event_id",min=1)
        val action = it.string("action")
        val direction = it.optionalString("direction")
        val status = it.optionalString("diagnostic_status")
        val correlation = it.string("correlation")
        val candidate = it.optionalString("candidate_request")
        require(action in setOf("GetDiagnostics","DiagnosticsStatusNotification") &&
            direction in setOf(null,"in","out") && status in setOf(null,"Idle","Uploading","Uploaded","UploadFailed") &&
            correlation in setOf("none","temporal","ambiguous"))
        require(status == null || (action == "DiagnosticsStatusNotification" && direction == "in"))
        require(if (correlation == "temporal") candidate != null && diagnosticRequestId.matches(candidate) else candidate == null)
        DiagnosticEvent(action,it.timestamp("at"),direction,status,correlation)
    }
    return DiagnosticHistory(archives,requests,events,total,pending,data.bool("has_next"),data.bool("protocol_has_next"))
}

internal fun parseDiagnosticAnalysis(json: JSONObject, target: DiagnosticTarget, digest: String): DiagnosticAnalysis {
    json.exact("schema","node","source_id","charger_id","sha256","data")
    json.bound(target,"ocpp-reports/diagnostic-analysis/v1")
    require(diagnosticDigest.matches(digest) && json.string("sha256") == digest)
    val data = json.getJSONObject("data")
    if (data.bool("unavailable")) {
        data.exact("unavailable")
        return DiagnosticAnalysis(true)
    }
    data.exact("eligible","scanned","skipped","bytes","lines","matched","errors","warnings","partial","unavailable","groups")
    val eligible = data.number("eligible",4096)
    val scanned = data.number("scanned",16)
    val skipped = data.number("skipped",16)
    val bytes = data.number("bytes",1048576)
    val lines = data.number("lines",1048576)
    val matched = data.number("matched",lines)
    val errors = data.number("errors",matched)
    val warnings = data.number("warnings",matched)
    require(scanned + skipped <= minOf(16L,eligible) && errors + warnings == matched)
    val groups = data.rows("groups",12).map {
        it.exact("category","severity","count","references")
        val category = it.string("category")
        val severity = it.string("severity")
        require(category in setOf("ntp","dns","tls","ocpp","network","general") && severity in setOf("error","warning"))
        val count = it.number("count",matched,1)
        val refs = it.rows("references",3).map { ref ->
            ref.exact("member","line")
            ref.number("member",4095).toInt() to ref.number("line",131073,1).toInt()
        }
        require(refs.isNotEmpty() && refs.size.toLong() <= count)
        DiagnosticFinding(category,severity,count,refs)
    }
    require(groups.map { it.category to it.severity }.distinct().size == groups.size)
    require(groups.filter { it.severity == "error" }.sumOf { it.count } == errors &&
        groups.filter { it.severity == "warning" }.sumOf { it.count } == warnings)
    return DiagnosticAnalysis(false,data.bool("partial"),scanned,eligible,bytes,errors,warnings,groups)
}


internal const val DIAGNOSTIC_LIMIT = 20

internal fun diagnosticStatusNodes(catalog: JSONObject): Set<String> =
    advertisedWatchtowerNodes(catalog,"ocpp_controller__diagnostic_status","ocpp_controller","gway:read")

internal fun diagnosticWriteNodes(catalog: JSONObject): Set<String> =
    diagnosticReadNodes(catalog).intersect(diagnosticStatusNodes(catalog)).intersect(
        advertisedWatchtowerNodes(catalog,"ocpp_controller__diagnostic_preview","ocpp_controller","gway:execute"))
        .intersect(advertisedWatchtowerNodes(catalog,"ocpp_controller__diagnostic_submit","ocpp_controller","gway:execute"))

/** Never serialized or logged: the preview is bound to the in-memory OAuth session. */
internal class DiagnosticPreview(
    val target: DiagnosticTarget, val id: String, val ready: Boolean, internal val sessionToken: String
)

internal fun diagnosticSubmissionArgs(target: DiagnosticTarget, id: String): JSONObject {
    require(diagnosticRequestId.matches(id))
    return target.arguments().put("request_id",id).put("limit",DIAGNOSTIC_LIMIT)
}

private fun JSONObject.submissionBound(target: DiagnosticTarget,id: String,schema: String) {
    bound(target,schema)
    require(diagnosticRequestId.matches(id) && string("request_id")==id &&
        string("service")=="csms" && string("operation")=="diagnostic_submit" &&
        number("limit",30,1)==DIAGNOSTIC_LIMIT.toLong())
}

internal fun parseDiagnosticPreview(json: JSONObject,target: DiagnosticTarget,id: String): Boolean {
    json.exact("schema","node","source_id","charger_id","request_id","limit","service","operation","destination","ready")
    json.submissionBound(target,id,"ocpp-controller/diagnostic-preview/v1")
    require(json.string("destination")=="collector")
    return json.bool("ready")
}

internal fun parseDiagnosticSubmission(json: JSONObject,target: DiagnosticTarget,id: String): String {
    json.exact("schema","node","source_id","charger_id","request_id","limit","service","operation","state","created_at","updated_at")
    json.submissionBound(target,id,"ocpp-controller/diagnostic-submission/v1")
    json.timestamp("created_at"); json.timestamp("updated_at")
    return json.string("state").also { require(it in setOf("accepted","rejected","uncertain")) }
}


internal data class DiagnosticProgress(
    val id: String, val submission: String, val csms: String?, val collector: String?,
    val digest: String?, val size: Long?, val check: String,
    val checkedAt: String?, val verifiedAt: String?
) {
    val mayClose: Boolean get() =
        (check == "verified" && collector in setOf("received","expired","revoked")) ||
        (submission == "rejected" && csms in setOf(null,"rejected","uncertain") &&
            collector != "received" && check !in setOf("conflict","stale"))
}

internal fun parseDiagnosticProgress(json: JSONObject,target: DiagnosticTarget,id: String): DiagnosticProgress {
    json.exact("schema","node","source_id","charger_id","request_id","submission","progress")
    json.bound(target,"ocpp-controller/diagnostic-progress/v1")
    require(diagnosticRequestId.matches(id) && json.string("request_id")==id)
    val submission=json.getJSONObject("submission")
    submission.exact("node","source_id","charger_id","request_id","limit","service","operation",
        "state","created_at","updated_at")
    require(submission.string("node")==target.node && submission.string("source_id")==target.source &&
        submission.string("charger_id")==target.charger && submission.string("request_id")==id &&
        submission.string("service")=="csms" && submission.string("operation")=="diagnostic_submit" &&
        submission.number("limit",30,1)==DIAGNOSTIC_LIMIT.toLong())
    submission.timestamp("created_at"); submission.timestamp("updated_at")
    val states=setOf("accepted","rejected","uncertain")
    val state=submission.string("state").also { require(it in states) }
    val progress=json.getJSONObject("progress")
    progress.exact("csms_state","collector_state","sha256","bytes","check_state","checked_at","last_verified_at")
    val csms=progress.optionalString("csms_state")
    val collector=progress.optionalString("collector_state")
    val check=progress.string("check_state")
    require(csms==null || csms in states)
    require(collector in setOf(null,"pending","received","expired","revoked"))
    require(check in setOf("not_checked","verified","unavailable","stale","conflict"))
    val checked=if(progress.isNull("checked_at")) null else progress.timestamp("checked_at")
    val verified=if(progress.isNull("last_verified_at")) null else progress.timestamp("last_verified_at")
    require((check=="not_checked")== (checked==null))
    require((collector!=null)==(verified!=null))
    require(check!="verified" || (checked!=null && collector!=null && verified==checked))
    val digest=progress.optionalString("sha256")
    val size=if(progress.isNull("bytes")) null else progress.number("bytes",104857600,1)
    if(collector=="received") require(digest!=null && diagnosticDigest.matches(digest) && size!=null)
    else require(digest==null && size==null)
    return DiagnosticProgress(id,state,csms,collector,digest,size,check,checked,verified)
}
