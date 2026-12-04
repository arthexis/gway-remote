package com.arthexis.gwayremote.features.requests

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.platform.LocalContext
import com.arthexis.gwayremote.features.feed.PRODUCTION_PACKAGE
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.arthexis.gwayremote.ui.components.CardLinkButton
import com.arthexis.gwayremote.ui.components.ModuleActions
import com.arthexis.gwayremote.ui.components.ModuleNotice
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.withContext

/** This source is private to the current responder. Never copy it into the
 * public activity cache or identify it by the public feed sequence number. */
@Composable
internal fun FeedOperatorRequests(token: String, refreshRequest: Long, requestNavigation: Long, visible: Boolean) {
    if (LocalContext.current.packageName != PRODUCTION_PACKAGE || !validRequestToken(token)) return
    key(token) { RequestCards(token, refreshRequest, requestNavigation, visible) }
}

@Composable
private fun RequestCards(token: String, refreshRequest: Long, requestNavigation: Long, visible: Boolean) {
    val client = remember(token) { OperatorRequestTransport(token) }
    val scope = rememberCoroutineScope()
    var items by remember { mutableStateOf<List<OperatorRequest>>(emptyList()) }
    var cursor by remember { mutableStateOf(0L) }
    var more by remember { mutableStateOf(false) }
    var loadedPages by remember { mutableStateOf(1) }
    var windowStart by remember { mutableStateOf(0L) }
    var busy by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf("") }
    var loaded by remember { mutableStateOf(false) }
    var detailId by remember { mutableStateOf<String?>(null) }
    var confirmAnswer by remember { mutableStateOf<Pair<OperatorRequest, org.json.JSONObject>?>(null) }

    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var foreground by remember(lifecycle) { mutableStateOf(lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) }
    DisposableEffect(lifecycle) {
        val observer = LifecycleEventObserver { _, _ ->
            foreground = lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }

    suspend fun refresh(append: Boolean = false, nextWindow: Boolean = false): Boolean? {
        if (busy) return null
        busy = true
        notice = ""
        try {
            val start = if (nextWindow) cursor else windowStart
            var page = pendingOperatorRequests(client, if (append) cursor else start)
            if (nextWindow) { windowStart = start; loadedPages = 1 }
            // A restored database can invalidate a nonzero window; return to the beginning.
            if (!append && page.items.isEmpty() && start != 0L) {
                windowStart = 0L; loadedPages = 1
                page = pendingOperatorRequests(client)
            }
            val pending = page.items.toMutableList()
            if (append) loadedPages = requestPollPages(loadedPages + 1)
            else repeat(requestPollPages(loadedPages) - 1) {
                if (page.more) {
                    page = pendingOperatorRequests(client, page.next)
                    pending.addAll(page.items)
                }
            }
            val history = if (append) items else items.filter { it.state != "pending" }
            items = (pending + history).distinctBy { it.id }.sortedByDescending { it.seq }
            if (detailId != null && items.none { it.id == detailId }) detailId = null
            if (confirmAnswer?.first?.id?.let { !currentPending(items, it) } == true) confirmAnswer = null
            cursor = page.next
            more = page.more
            loaded = true
            return true
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) {
            items = emptyList()
            cursor = 0
            more = false
            windowStart = 0L
            loadedPages = 1
            detailId = null
            confirmAnswer = null
            loaded = false
            notice = "No se pudieron verificar las solicitudes. Reintenta."
            return false
        } finally { busy = false }
    }

    LaunchedEffect(client, visible, foreground, refreshRequest, requestNavigation) {
        if (!foreground || !visible) return@LaunchedEffect
        var failures = 0
        while (isActive) {
            // Revalidate loaded pages and dialogs; never interrupt an answer in progress.
            val outcome = if (busy) null
                else refresh()
            failures = nextRequestPollFailures(failures, outcome)
            delay(requestPollDelayMs(failures))
        }
    }

    fun submit(request: OperatorRequest, answer: org.json.JSONObject) {
        if (busy || items.none { it.id == request.id && it.state == "pending" }) return
        busy = true
        notice = ""
        scope.launch {
            try {
                val result = withContext(Dispatchers.IO) {
                    try { client.answer(request, answer) }
                    catch (e: CancellationException) { throw e }
                    catch (_: Exception) { client.get(request.id) }
                }
                items = items.map { if (it.id == request.id) result else it }
                notice = if (result.state == "answered" && result.answerId == answer.getString("id")) {
                    "Respuesta enviada."
                } else if (result.state == "pending") {
                    "La solicitud sigue pendiente. Puedes reintentar la misma respuesta."
                } else {
                    requestStateLabel(result.state)
                }
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) {
                notice = "No se pudo confirmar la respuesta. Actualiza antes de volver a enviarla."
            } finally { busy = false }
        }
    }

    if (visible) {
        ModuleNotice(notice)
        if (loaded && items.isEmpty()) Text("No hay solicitudes pendientes.")
        items.forEach { request ->
            key(request.id) {
                OutlinedCard(Modifier.fillMaxWidth().testTag("feed-request-${request.id}")) {
                    Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(request.title, Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
                            CardLinkButton("Ver detalle de la operación", onClick = { detailId = request.id })
                        }
                        if (request.state == "pending") {
                            Text(request.question, maxLines = 2, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis)
                            if (!request.multiple) {
                                ModuleActions {
                                    request.choices.forEach { choice ->
                                        OutlinedButton(enabled = !busy, onClick = {
                                            if (request.canAnswer(setOf(choice.id), "")) {
                                                confirmAnswer = request to request.answer(setOf(choice.id), "")
                                            }
                                        }) { Text(choice.label) }
                                    }
                                }
                            }
                            if (request.multiple || request.allowText) {
                                TextButton(enabled = !busy, onClick = { detailId = request.id }) { Text("Responder") }
                            }
                        } else {
                            Text(requestStateLabel(request.state))
                        }
                    }
                }
            }
        }
        if (windowStart != 0L) TextButton(enabled = !busy, onClick = {
            windowStart = 0L; loadedPages = 1; scope.launch { refresh() }
        }) { Text("Volver al inicio de solicitudes") }
        if (more && loadedPages >= REQUEST_POLL_MAX_PAGES) TextButton(enabled = !busy, onClick = {
            scope.launch { refresh(nextWindow = true) }
        }) { Text("Siguiente grupo de solicitudes") }
        if (more && loadedPages < REQUEST_POLL_MAX_PAGES) TextButton(onClick = { scope.launch { refresh(true) } }, enabled = !busy) {
            Text("Ver más solicitudes")
        }
    }
    items.firstOrNull { it.id == detailId }?.let { request ->
        Dialog(onDismissRequest = { detailId = null },
            properties = DialogProperties(usePlatformDefaultWidth = false)) {
            Surface(Modifier.fillMaxSize()) {
                Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    TextButton(onClick = { detailId = null }) { Text("Volver a Actividad reciente") }
                    if (request.state == "pending") OperatorRequestCard(request, busy) { submit(request, it) }
                    else {
                        Text(request.title, style = MaterialTheme.typography.titleMedium)
                        Text(request.task, style = MaterialTheme.typography.labelMedium)
                        Text(request.question)
                        Text(requestStateLabel(request.state))
                    }
                    ModuleNotice(notice)
                }
            }
        }
    }
    confirmAnswer?.let { (request, answer) ->
        RequestAnswerConfirmation(busy, onDismiss = { confirmAnswer = null }, onConfirm = {
            confirmAnswer = null
            submit(request, answer)
        })
    }
}

@Composable
internal fun OperatorRequestCard(
    request: OperatorRequest,
    busy: Boolean,
    onAnswer: (org.json.JSONObject) -> Unit
) {
    var selected by remember(request.id) { mutableStateOf(emptySet<String>()) }
    var text by remember(request.id) { mutableStateOf("") }
    var confirm by remember(request.id) { mutableStateOf(false) }
    ElevatedCard(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(request.title, style = MaterialTheme.typography.titleMedium)
            Text(request.task, style = MaterialTheme.typography.labelMedium)
            Text(request.question)
            Text("Vence: " + request.expires, style = MaterialTheme.typography.labelSmall)
            request.choices.forEach { choice ->
                val checked = choice.id in selected
                val control = if (request.multiple) Modifier.toggleable(checked, enabled = !busy, role = Role.Checkbox) {
                    selected = if (it) selected + choice.id else selected - choice.id
                } else Modifier.selectable(checked, enabled = !busy, role = Role.RadioButton) {
                    selected = if (checked) emptySet() else setOf(choice.id)
                }
                Row(Modifier.fillMaxWidth().testTag("request-choice-" + choice.id).then(control)
                    .padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    if (request.multiple) Checkbox(checked, onCheckedChange = null, enabled = !busy)
                    else RadioButton(checked, onClick = null, enabled = !busy)
                    Text(choice.label, Modifier.padding(start = 12.dp))
                }
            }
            if (request.allowText) {
                OutlinedTextField(text, { if (it.length <= 2048) text = it },
                    label = { Text("Respuesta adicional o alternativa") }, modifier = Modifier.fillMaxWidth().testTag("request-text"),
                    enabled = !busy, singleLine = true)
            }
            Button(onClick = { confirm = true }, enabled = !busy && request.canAnswer(selected, text)) {
                Text("Enviar respuesta")
            }
        }
    }
    if (confirm) RequestAnswerConfirmation(busy, onDismiss = { confirm = false }, onConfirm = {
        confirm = false
        if (request.canAnswer(selected, text)) onAnswer(request.answer(selected, text))
    })
}

private fun requestStateLabel(state: String): String = when (state) {
    "answered" -> "Solicitud respondida."
    "expired" -> "La solicitud ha caducado."
    "cancelled" -> "La solicitud fue cancelada."
    else -> "Pendiente"
}

@Composable
private fun RequestAnswerConfirmation(busy: Boolean, onDismiss: () -> Unit, onConfirm: () -> Unit) =
    AlertDialog(onDismissRequest = onDismiss,
        title = { Text("Confirmar respuesta") },
        text = { Text("Se enviará la respuesta al solicitante. No se ejecutará ningún comando directamente.") },
        confirmButton = { TextButton(onClick = onConfirm, enabled = !busy) { Text("Confirmar") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancelar") } })
