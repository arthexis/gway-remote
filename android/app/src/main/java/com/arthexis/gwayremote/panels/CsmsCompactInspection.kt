package com.arthexis.gwayremote

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import java.time.OffsetDateTime
import java.time.temporal.ChronoUnit

/**
 * Presentation-only adapter for the CSMS CLI output. The authoritative CLI text
 * remains available and no positional column schema is assumed.
 */
internal data class CsmsLine(val label: String, val detail: String, val state: String?) {
    companion object {
        private val stateWords = Regex(
            """\b(Charging|Available|Preparing|SuspendedEVSE|SuspendedEV|Finishing|Faulted|Unavailable|Open|Stopped|Connected|Healthy|Error|Warning)\b""",
            RegexOption.IGNORE_CASE
        )
        fun parse(line: String): CsmsLine {
            val trimmed = line.trim()
            val first = trimmed.split(Regex("""\s{2,}|\s*\|\s*"""), limit = 2)
            val label = first.firstOrNull().orEmpty().ifBlank { trimmed }
            val detail = first.getOrNull(1).orEmpty()
            return CsmsLine(label, detail, stateWords.find(trimmed)?.value)
        }
    }
}

internal fun compactDuration(text: String): String =
    text.replace(Regex("""\b(\d+)\s+days?\s+(\d+)\s+hours?\b"""), "$1d $2h")
        .replace(Regex("""\b(\d+)\s+hours?\s+(\d+)\s+minutes?\b"""), "$1h $2m")
        .replace(Regex("""\b(\d+)\s+minutes?\s+(\d+)\s+seconds?\b"""), "$1m $2s")

@Composable
internal fun CsmsCompactInspection(view: String, output: String) {
    var showRaw by remember(output, view) { mutableStateOf(false) }
    val rows = remember(output) { output.lineSequence().filter { it.isNotBlank() }.map(CsmsLine::parse).toList() }
    if (rows.isEmpty()) {
        Text("No hay datos para esta consulta", style = MaterialTheme.typography.bodySmall)
        return
    }
    // Remaining CLI views have no stable JSON format. Keep their text as
    // expandable cards, and preserve the unmodified source as an escape hatch.
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text("${view.replace('-', ' ').replaceFirstChar { it.uppercase() }}", style = MaterialTheme.typography.titleSmall)
        rows.forEachIndexed { index, row ->
            var expanded by remember(output, index) { mutableStateOf(false) }
            val color = when (row.state?.lowercase()) {
                "charging", "connected", "healthy" -> MaterialTheme.colorScheme.primary
                "faulted", "error" -> MaterialTheme.colorScheme.error
                "preparing", "warning" -> MaterialTheme.colorScheme.tertiary
                else -> MaterialTheme.colorScheme.onSurfaceVariant
            }
            Column(Modifier.fillMaxWidth().clickable { expanded = !expanded }.padding(vertical = 5.dp)) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(row.label, modifier = Modifier.weight(1f), maxLines = 1,
                        overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
                    row.state?.let { Text(it, color = color, style = MaterialTheme.typography.labelSmall) }
                }
                if (row.detail.isNotBlank()) Text(compactDuration(row.detail), maxLines = if (expanded) Int.MAX_VALUE else 1,
                    overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                if (expanded) Text(compactDuration(output.lines().filter { it.isNotBlank() }.getOrNull(index).orEmpty()),
                    fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
            }
            HorizontalDivider()
        }
    }
    TextButton(onClick = { showRaw = !showRaw }) { Text(if (showRaw) "Ocultar salida original" else "Ver salida original") }
    if (showRaw) Text(output, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
}

internal fun csmsReceiveTime(iso: String): String =
    runCatching { OffsetDateTime.parse(iso).truncatedTo(ChronoUnit.SECONDS).toString() }.getOrDefault(iso)

@Composable
internal fun CsmsStructuredInspection(view: String, payload: JSONObject) {
    val data = payload.optJSONObject("data") ?: return
    val schema = payload.optString("schema")
    val key = when (schema) {
        "ocpp-csms/status/v1" -> "chargers"
        "ocpp-csms/events/v1" -> "events"
        "ocpp-csms/alert/v1" -> "alerts"
        else -> return
    }
    if (schema == "ocpp-csms/status/v1" && view == "status") {
        data.optJSONObject("server")?.let { server ->
            Text("Servidor · " + (server.opt("state") as? String ?: "Sin datos"),
                style = MaterialTheme.typography.titleSmall)
        }
    }
    val rows = data.optJSONArray(key)
    if (rows == null || rows.length() == 0) Text("No hay datos para esta consulta")
    for (index in 0 until (rows?.length() ?: 0)) {
        val row = rows?.optJSONObject(index) ?: continue
        fun field(name: String): String? = (row.opt(name) as? String)?.takeIf(String::isNotBlank)
        val title = if (key == "chargers") field("id") else field("action") ?: field("kind") ?: field("category")
        val time = field("at")
        val summary = listOfNotNull(
            field("charger_id").takeIf { key != "chargers" },
            field("derived_status") ?: field("status"),
            field("severity"), field("error_code"), field("direction")
        ).distinct().joinToString(" · ")
        var expanded by remember(payload, index) { mutableStateOf(false) }
        OutlinedCard(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                Text(title ?: if (key == "alerts") "Alerta" else "Registro",
                    style = MaterialTheme.typography.titleSmall)
                time?.let { Text("Recibido: " + csmsReceiveTime(it), style = MaterialTheme.typography.labelSmall) }
                if (summary.isNotBlank()) Text(summary)
                TextButton(onClick = { expanded = !expanded }) {
                    Text(if (expanded) "Ocultar detalle" else "Ver detalle")
                }
                if (expanded) GenericResultRenderer(row.toString(2))
            }
        }
    }
    if (schema == "ocpp-csms/status/v1" && view == "status") {
        var diagnostics by remember(payload) { mutableStateOf(false) }
        TextButton(onClick = { diagnostics = !diagnostics }) {
            Text(if (diagnostics) "Ocultar diagnóstico" else "Ver diagnóstico")
        }
        if (diagnostics) GenericResultRenderer(data.toString(2))
    }
}
