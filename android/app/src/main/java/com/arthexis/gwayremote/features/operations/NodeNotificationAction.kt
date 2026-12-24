package com.arthexis.gwayremote.features.operations

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.arthexis.gwayremote.ApiClient
import com.arthexis.gwayremote.ui.components.ModuleNotice
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

private val sounds = linkedMapOf("ok" to "Bien", "notice" to "Aviso", "attention" to "Atención",
    "warning" to "Advertencia", "error" to "Error", "busy" to "Ocupado", "critical" to "Crítico")

@Composable
internal fun NodeNotificationAction(
    endpoint: String, token: String, node: String, origin: String = node,
    forward: (suspend (JSONObject) -> JSONObject)? = null
) {
    val scope = rememberCoroutineScope()
    var open by remember { mutableStateOf(false) }
    var first by remember { mutableStateOf("") }
    var second by remember { mutableStateOf("") }
    var sound by remember { mutableStateOf<String?>(null) }
    var choices by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf<String?>(null) }
    val validLcd = (first + second).all { it.code in 32..126 }
    val hasText = first.isNotEmpty() || second.isNotEmpty()
    OutlinedButton(onClick = {
        first = ""; second = ""; sound = null; status = null
        open = true
    }, enabled = !busy) { Text("Enviar notificación") }
    if (open) AlertDialog(
        onDismissRequest = { if (!busy) open = false },
        title = { Text("Enviar notificación") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Origen: " + origin)
                Text("Destino: " + node + if (forward == null) " (local)" else " (vía Watchtower)")
                OutlinedTextField(first, { if (it.length <= 16) first = it }, singleLine = true,
                    enabled = !busy, label = { Text("LCD · Línea 1") })
                OutlinedTextField(second, { if (it.length <= 16) second = it }, singleLine = true,
                    enabled = !busy, label = { Text("LCD · Línea 2") })
                ModuleNotice(if (validLcd) null else "El LCD admite solo caracteres ASCII imprimibles.", isError = true)
                Box {
                    OutlinedButton(onClick = { choices = true }, enabled = !busy) {
                        Text("Sonido: " + (sound?.let { sounds[it] } ?: "Ninguno"))
                    }
                    DropdownMenu(expanded = choices, onDismissRequest = { choices = false }) {
                        DropdownMenuItem(text = { Text("Ninguno") }, onClick = { sound = null; choices = false })
                        sounds.forEach { (id, label) ->
                            DropdownMenuItem(text = { Text(label) }, onClick = { sound = id; choices = false })
                        }
                    }
                }
                if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
                ModuleNotice(status)
            }
        },
        confirmButton = {
            if (status == null) TextButton(enabled = !busy && validLcd && (hasText || sound != null), onClick = {
                if (!busy) {
                    val args = JSONObject().put("node", node)
                    if (hasText) args.put("lcd", JSONObject().put("line1", first).put("line2", second))
                    sound?.let { args.put("sound", it) }
                    busy = true
                    scope.launch {
                        try {
                            val delivered = forward?.invoke(args) ?: withContext(Dispatchers.IO) {
                                ApiClient(endpoint.trim(), token).request("/api/v1/execute", "node-notification", args)
                                    .getJSONObject("result")
                            }
                            if (delivered.optString("origin") != origin || delivered.optString("destination") != node) {
                                status = "No se pudo verificar el destino de la respuesta."
                            } else {
                                status = listOfNotNull(
                                    when (delivered.optString("lcd")) {
                                        "queued" -> "LCD: en cola (no confirma que se mostró)."
                                        "accepted" -> "LCD: solicitud aceptada por Watchtower."
                                        "failed" -> "LCD: falló el envío."
                                        else -> null
                                    },
                                    when (delivered.optString("sound")) {
                                        "played" -> "Sonido: reproducido."
                                        "accepted" -> "Sonido: solicitud aceptada por Watchtower."
                                        "unconfirmed" -> "Sonido: sin confirmación. No se reintentó."
                                        "failed" -> "Sonido: falló la reproducción."
                                        else -> null
                                    }
                                ).joinToString(" ").ifBlank { "Resultado sin confirmar." }
                            }
                        } catch (e: CancellationException) { throw e }
                        catch (_: Exception) {
                            status = "Envío sin confirmar. No se reintentó automáticamente."
                        } finally { busy = false }
                    }
                }
            }) { Text("Enviar") }
        },
        dismissButton = {
            TextButton(onClick = { open = false }, enabled = !busy) {
                Text(if (status == null) "Cancelar" else "Cerrar")
            }
        }
    )
}
