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
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
internal fun OperatorRequestsPanel(token: String, refreshRequest: Long = 0L) {
    if (LocalContext.current.packageName != PRODUCTION_PACKAGE) {
        Text("Solicitudes de operador no disponibles en esta instalación de pruebas.")
        return
    }
    if (!validRequestToken(token)) {
        Text("Conecta GWay Remote a https://remote.arthexis.com desde Configuración.")
        return
    }
    key(token) { RequestList(token, refreshRequest) }
}

@Composable
private fun RequestList(token: String, refreshRequest: Long) {
    val client = remember(token) { OperatorRequestTransport(token) }
    val scope = rememberCoroutineScope()
    var items by remember { mutableStateOf<List<OperatorRequest>>(emptyList()) }
    var cursor by remember { mutableStateOf(0L) }
    var more by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf("") }
    var loaded by remember { mutableStateOf(false) }

    suspend fun refresh(append: Boolean = false) {
        if (busy) return
        busy = true
        notice = ""
        try {
            val page = withContext(Dispatchers.IO) { client.pending(if (append) cursor else 0) }
            items = (if (append) items + page.items else page.items).distinctBy { it.id }
            cursor = page.next
            more = page.more
            loaded = true
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) {
            items = emptyList()
            cursor = 0
            more = false
            loaded = false
            notice = "No se pudieron verificar las solicitudes. Reintenta."
        } finally { busy = false }
    }

    LaunchedEffect(client, refreshRequest) { refresh() }
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text("Solicitudes pendientes", style = MaterialTheme.typography.titleLarge, modifier = Modifier.weight(1f))
        TextButton(onClick = { scope.launch { refresh() } }, enabled = !busy) { Text("Actualizar") }
    }
    if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
    if (notice.isNotEmpty()) Text(notice, color = MaterialTheme.colorScheme.onSurfaceVariant)
    if (loaded && items.isEmpty()) Text("No hay solicitudes pendientes.")
    items.forEach { request ->
        key(request.id) {
            OperatorRequestCard(request, busy) { answer ->
                scope.launch {
                    if (busy) return@launch
                    busy = true
                    notice = ""
                    try {
                        val result = withContext(Dispatchers.IO) {
                            try { client.answer(request, answer) }
                            catch (e: CancellationException) { throw e }
                            catch (_: Exception) { client.get(request.id) }
                        }
                        if (result.state != "pending") {
                            items = items.filterNot { it.id == request.id }
                            notice = when {
                                result.state == "answered" && result.answerId == answer.getString("id") ->
                                    "Respuesta enviada."
                                result.state == "answered" -> "La solicitud ya fue respondida."
                                result.state == "expired" -> "La solicitud ha caducado."
                                else -> "La solicitud fue cancelada."
                            }
                        } else {
                            notice = "La solicitud sigue pendiente. Puedes reintentar la misma respuesta."
                        }
                    } catch (e: CancellationException) { throw e }
                    catch (_: Exception) {
                        notice = "No se pudo confirmar la respuesta. Actualiza antes de volver a enviarla."
                    } finally { busy = false }
                }
            }
        }
    }
    if (more) OutlinedButton(onClick = { scope.launch { refresh(true) } }, enabled = !busy) {
        Text("Cargar más")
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
    if (confirm) AlertDialog(onDismissRequest = { confirm = false },
        title = { Text("Confirmar respuesta") },
        text = { Text("Se enviará la respuesta al solicitante. No se ejecutará ningún comando directamente.") },
        confirmButton = {
            TextButton(onClick = {
                confirm = false
                if (request.canAnswer(selected, text)) onAnswer(request.answer(selected, text))
            }, enabled = !busy) { Text("Confirmar") }
        }, dismissButton = { TextButton(onClick = { confirm = false }) { Text("Cancelar") } })
}
