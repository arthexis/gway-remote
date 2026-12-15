package com.arthexis.gwayremote

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/** Fixed, reviewed Agent Ops commands. Never accept arbitrary command names from the UI. */
internal object AgentOpsRequests {
    fun observe(ref: String, at: String) = OperationRequest(
        "/api/v1/execute", "agent-observe", mapOf("ref" to ref, "at" to at))
    fun preview(ref: String) = OperationRequest(
        "/api/v1/execute", "agent-preview", mapOf("ref" to ref, "execution_mode" to "automatic"))
    fun send(ref: String, at: String) = OperationRequest(
        "/api/v1/execute", "agent-issue", mapOf("ref" to ref, "at" to at, "execution_mode" to "automatic"))
    fun assignments(cursor: String? = null) = OperationRequest(
        "/api/v1/execute", "agent-issues-page",
        if (cursor == null) mapOf("limit" to 25) else mapOf("limit" to 25, "cursor" to cursor))
    fun history() = OperationRequest("/api/v1/execute", "agent-history", mapOf("limit" to 50))
}

/**
 * All remote Agent Ops execution runs off the UI thread, independent of
 * recomposition. Clipboard integration remains in the composable.
 */
class AgentOpsViewModel : ViewModel() {
    private var credentials: () -> Pair<String, String> = { "" to "" }
    fun bindCredentials(provider: () -> Pair<String, String>) { credentials = provider }

    var observeLoading by mutableStateOf(false)
        private set
    var observedExecution by mutableStateOf<Pair<String, String>?>(null)
        private set
    var observeResult by mutableStateOf<String?>(null)
        private set
    var observeError by mutableStateOf<String?>(null)
        private set
    var sendLoading by mutableStateOf(false)
        private set
    var sendResult by mutableStateOf<String?>(null)
        private set
    var sendError by mutableStateOf<String?>(null)
        private set
    var issuesLoading by mutableStateOf(false)
        private set
    var issuesError by mutableStateOf("")
        private set
    var historyLoading by mutableStateOf(false)
        private set
    var historyError by mutableStateOf("")
        private set
    var historyRows by mutableStateOf(listOf<JSONObject>())
        private set
    var nextCursor by mutableStateOf<String?>(null)
        private set
    var availableLoaded by mutableStateOf(false)
        private set
    var autoAppendAllowed by mutableStateOf(false)
        private set
    var issues by mutableStateOf(listOf<JSONObject>())
        private set

    fun reportAssignmentsError(message: String) { issuesError = message }

    private suspend fun request(
        intent: OperationRequest,
        timeoutMs: Int = 10000,
        auth: Pair<String, String> = credentials()
    ): JSONObject {
        val (endpoint, token) = auth
        return withContext(Dispatchers.IO) {
            ApiClient(endpoint.trim(), token).request(
                intent.path, intent.command, intent.jsonArgs(), timeoutMs)
        }
    }

    fun observe(ref: String, at: String) {
        if (observeLoading) return
        val auth = credentials()
        observeLoading = true
        observedExecution = ref to at
        observeResult = null
        observeError = null
        viewModelScope.launch {
            try {
                val response = request(AgentOpsRequests.observe(ref, at), auth = auth)
                if (auth != credentials() || observedExecution != (ref to at)) return@launch
                observeResult = response.optJSONObject("result")
                    ?.optJSONObject("data")?.optString("state", "unknown") ?: "unknown"
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (auth == credentials() && observedExecution == (ref to at)) observeError = e.message ?: "Observation unavailable"
            } finally {
                observeLoading = false
            }
        }
    }

    fun preview(ref: String, onPrompt: (String) -> Unit) {
        viewModelScope.launch {
            try {
                val response = request(AgentOpsRequests.preview(ref))
                val prompt = response.optJSONObject("result")?.optJSONObject("data")
                    ?.optString("prompt", "").orEmpty()
                if (prompt.isBlank()) throw IllegalStateException("Prompt preview unavailable")
                onPrompt(prompt)
                sendResult = "Prompt copied for $ref; no issue was submitted."
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                sendError = e.message ?: "Prompt preview unavailable"
            }
        }
    }

    fun send(ref: String, at: String) {
        if (sendLoading) return
        val auth = credentials()
        sendLoading = true
        observeResult = null
        observeError = null
        sendResult = null
        sendError = null
        viewModelScope.launch {
            try {
                val response = request(AgentOpsRequests.send(ref, at), timeoutMs = 30000, auth = auth)
                if (auth != credentials()) return@launch
                sendResult = response.optJSONObject("result")?.toString(2) ?: response.toString(2)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (auth == credentials()) sendError = e.message ?: "Agent submission unavailable"
            } finally {
                sendLoading = false
            }
        }
    }

    private var pageJob: Job? = null
    private var historyJob: Job? = null
    private var readGeneration = 0L
    private var pageRevision = 0L
    private var historyRevision = 0L
    private val seenCursors = mutableSetOf<String>()

    fun resetAssignments() {
        readGeneration += 1
        pageJob?.cancel()
        historyJob?.cancel()
        issues = emptyList()
        issuesError = ""
        issuesLoading = false
        availableLoaded = false
        autoAppendAllowed = false
        nextCursor = null
        seenCursors.clear()
        historyRows = emptyList()
        historyError = ""
        historyLoading = false
        observedExecution = null
        observeResult = null
        observeError = null
        sendResult = null
        sendError = null
    }

    fun refreshAssignments() {
        pageJob?.cancel()
        seenCursors.clear()
        nextCursor = null
        availableLoaded = false
        autoAppendAllowed = false
        issues = emptyList()
        loadIssues(null)
    }

    fun loadNextAssignments() {
        if (!issuesLoading) nextCursor?.let(::loadIssues)
    }
    private fun loadIssues(cursor: String?) {
        val auth = credentials()
        val generation = readGeneration
        val revision = ++pageRevision
        fun current() = revision == pageRevision && generation == readGeneration && auth == credentials()
        issuesError = ""
        issuesLoading = true
        pageJob = viewModelScope.launch {
            try {
                val data = request(AgentOpsRequests.assignments(cursor), 30000, auth)
                    .getJSONObject("result").getJSONObject("data")
                val rows = data.getJSONArray("issues")
                val next = if (data.isNull("next_cursor")) null else data.getString("next_cursor")
                if (!current()) return@launch
                check(data.has("next_cursor") && rows.length() <= 25)
                val page = (0 until rows.length()).map { rows.getJSONObject(it) }
                check(next == null || (Regex("[A-Za-z0-9_-]{1,768}").matches(next) && seenCursors.add(next)))
                val before = if (cursor == null) emptyList() else issues
                val merged = deduplicateAssignmentIssues(before + page)
                autoAppendAllowed = merged.size > before.size
                issues = merged
                nextCursor = next
                availableLoaded = true
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                if (current()) issuesError = "No se pudieron cargar los issues disponibles."
            } finally {
                if (current()) issuesLoading = false
            }
        }
    }

    fun refreshAssignmentHistory() {
        historyJob?.cancel()
        val auth = credentials()
        val generation = readGeneration
        val revision = ++historyRevision
        fun current() = revision == historyRevision && generation == readGeneration && auth == credentials()
        historyLoading = true
        historyError = ""
        historyJob = viewModelScope.launch {
            try {
                val rows = request(AgentOpsRequests.history(), 30000, auth)
                    .getJSONObject("result").getJSONObject("data").getJSONArray("executions")
                check(rows.length() <= 50)
                if (current()) historyRows = (0 until rows.length()).map { rows.getJSONObject(it) }
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                if (current()) historyError = "No se pudo consultar el historial de este nodo."
            } finally {
                if (current()) historyLoading = false
            }
        }
    }
}
