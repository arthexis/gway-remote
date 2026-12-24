package com.arthexis.gwayremote

import org.json.JSONObject

/** Presentation labels follow the actual agent-observe states, not an invented workflow. */
internal enum class AgentSubmissionStatus(val label: String) {
    REQUESTED("Requested"), ACCEPTED("Accepted"), RELEASED("Released"),
    FINISHED("Completed"), CODEX_FAILED("Failed"), INTERRUPTED("Interrupted"),
    QUOTA_SUSPENDED("Waiting for quota"), EXTERNAL_WAITING("Waiting for external receipt"),
    RESUME_QUEUED("Resume queued"), RESUME_UNCERTAIN("Resume outcome unconfirmed"),
    YIELDED("Waiting for continuation"), REPORTED_UNKNOWN("Report status unknown"), UNKNOWN("Not found");

    companion object {
        fun parse(raw: String?): AgentSubmissionStatus = when (raw) {
            "requested" -> REQUESTED
            "accepted" -> ACCEPTED
            "released" -> RELEASED
            "finished" -> FINISHED
            "codex_failed" -> CODEX_FAILED
            "interrupted" -> INTERRUPTED
            "quota_suspended" -> QUOTA_SUSPENDED
            "external_waiting" -> EXTERNAL_WAITING
            "quota_resume_queued" -> RESUME_QUEUED
            "quota_resume_uncertain" -> RESUME_UNCERTAIN
            "yielded" -> YIELDED
            "reported_unknown" -> REPORTED_UNKNOWN
            else -> UNKNOWN
        }
    }

    val terminal: Boolean get() = this in setOf(FINISHED, CODEX_FAILED, INTERRUPTED)
}

/** Display-only gate; authoritative eligibility is rechecked by Agent Ops. */
internal fun agentIssueEligible(issue: JSONObject): Boolean = issue.optBoolean("eligible", false)

/** The issues endpoint enumerates only open GitHub issues. "Attended" means a
 * later comment, not that Codex finished or that GitHub closed the issue. */
internal fun assignmentGitHubState(issue: JSONObject): String =
    when (issue.optString("github_state", issue.optString("state"))) {
        "open", "sent", "attended" -> "Abierto"
        "closed" -> "Cerrado"
        else -> "Sin verificar"
    }

internal fun assignmentAgentState(issue: JSONObject, observed: AgentSubmissionStatus?): String =
    if (observed != null && observed != AgentSubmissionStatus.UNKNOWN) when (observed) {
        AgentSubmissionStatus.REQUESTED -> "Solicitado"
        AgentSubmissionStatus.ACCEPTED -> "Aceptado"
        AgentSubmissionStatus.RELEASED -> "Liberado · resultado pendiente"
        AgentSubmissionStatus.FINISHED -> "Terminado"
        AgentSubmissionStatus.CODEX_FAILED -> "Falló"
        AgentSubmissionStatus.INTERRUPTED -> "Interrumpido"
        AgentSubmissionStatus.QUOTA_SUSPENDED -> "Esperando cuota"
        AgentSubmissionStatus.EXTERNAL_WAITING -> "Esperando recibo externo"
        AgentSubmissionStatus.RESUME_QUEUED -> "Reanudación en cola"
        AgentSubmissionStatus.RESUME_UNCERTAIN -> "Reanudación sin confirmar"
        AgentSubmissionStatus.YIELDED -> "Esperando continuación"
        else -> "Resultado sin verificar"
    } else when (issue.optString("state")) {
        "open" -> "Sin envío registrado"
        "sent" -> "Enviado · resultado sin verificar"
        "attended" -> "Hay comentarios nuevos · resultado sin verificar"
        else -> "Sin datos"
    }

internal fun assignmentSubmissionLabel(issue: JSONObject, observed: AgentSubmissionStatus?): String? {
    if (!agentIssueEligible(issue) || assignmentGitHubState(issue) != "Abierto") return null
    return when (issue.optString("state")) {
        "open" -> "Enviar al agente"
        "sent", "attended" -> if (observed?.terminal == true) "Volver a enviar" else null
        else -> null
    }
}

internal fun sameAgentExecution(left: Pair<String, String>?, right: Pair<String, String>?): Boolean =
    left != null && right != null && left.first.equals(right.first, ignoreCase = true) &&
        runCatching { java.time.Instant.parse(left.second) == java.time.Instant.parse(right.second) }
            .getOrDefault(false)
