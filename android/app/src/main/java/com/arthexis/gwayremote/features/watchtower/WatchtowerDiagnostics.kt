package com.arthexis.gwayremote.features.watchtower

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.arthexis.gwayremote.csmsReceiveTime
import com.arthexis.gwayremote.ui.components.ModuleActions
import com.arthexis.gwayremote.ui.components.ModuleLoading
import com.arthexis.gwayremote.ui.components.ModuleNotice
import kotlinx.coroutines.CancellationException

@Composable
internal fun WatchtowerDiagnostics(fleet: WatchtowerFleet, node: String, charger: String, refresh: Int) {
    var targets by remember(node,charger,refresh) { mutableStateOf<List<DiagnosticTarget>?>(null) }
    var chosen by remember(node,charger,refresh) { mutableStateOf<DiagnosticTarget?>(null) }
    var failed by remember(node,charger,refresh) { mutableStateOf(false) }
    LaunchedEffect(fleet,node,charger,refresh) {
        try {
            targets = fleet.diagnosticTargets(node,charger)
            chosen = targets?.singleOrNull()
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) { failed = true }
    }
    Text("Diagnósticos", style = MaterialTheme.typography.titleMedium)
    ModuleLoading(targets == null && !failed)
    if (failed) ModuleNotice("No se pudo verificar el acceso a diagnósticos.", isError = true)
    if (targets?.isEmpty() == true) ModuleNotice("Diagnósticos no disponibles para este nodo y cargador.")
    if ((targets?.size ?: 0) > 1) {
        Text("Origen Reports")
        ModuleActions {
            targets.orEmpty().forEach { target ->
                FilterChip(selected=chosen == target,onClick={ chosen=target },label={ Text(target.source) })
            }
        }
    }
    chosen?.let { target -> key(target,refresh) { DiagnosticEvidence(fleet,target) } }
}

@Composable
private fun DiagnosticEvidence(fleet: WatchtowerFleet, target: DiagnosticTarget) {
    var page by remember { mutableIntStateOf(1) }
    var eventPage by remember { mutableIntStateOf(1) }
    var reload by remember { mutableIntStateOf(0) }
    var history by remember(page,eventPage,reload) { mutableStateOf<DiagnosticHistory?>(null) }
    var failed by remember(page,eventPage,reload) { mutableStateOf(false) }
    var digest by remember(page,eventPage,reload) { mutableStateOf<String?>(null) }
    LaunchedEffect(fleet,target,page,eventPage,reload) {
        try { history = fleet.diagnosticHistory(target,page,eventPage) }
        catch (e: CancellationException) { throw e }
        catch (_: Exception) { failed = true }
    }
    Text("Origen: " + target.source, style=MaterialTheme.typography.bodySmall)
    DiagnosticSubmissionSection(fleet,target,reload)
    TextButton(onClick={ reload++ }) { Text("Actualizar diagnósticos") }
    ModuleLoading(history == null && !failed)
    if (failed) ModuleNotice("No se pudo verificar el historial de diagnósticos.", isError=true)
    history?.let { data ->
        Text("Archivos recibidos: " + data.total + " · Solicitudes pendientes: " + data.pending)
        Text("Archivos recibidos",style=MaterialTheme.typography.titleSmall)
        if (data.archives.isEmpty()) Text("No hay archivos en esta página.")
        data.archives.forEach { archive ->
            OutlinedCard(modifier=Modifier.fillMaxWidth(),onClick={ digest=archive.digest }) {
                Column(Modifier.padding(12.dp),verticalArrangement=Arrangement.spacedBy(4.dp)) {
                    Text(csmsReceiveTime(archive.receivedAt))
                    Text(archive.size.toString() + " B · SHA-256 " + archive.digest.take(12) + "…",
                        style=MaterialTheme.typography.bodySmall)
                    Text("Ver hallazgos")
                }
            }
        }
        digest?.let { id -> key(id) { DiagnosticFindings(fleet,target,id) } }
        Text("Solicitudes del Collector",style=MaterialTheme.typography.titleSmall)
        if (data.requests.isEmpty()) Text("No hay solicitudes en esta página.")
        data.requests.forEach { item ->
            val state = when(item.state) {
                "pending" -> "Pendiente"
                "received" -> if(item.archive) "Recibida" else "Recibida; original no disponible"
                "expired" -> "Expirada"
                else -> "Revocada"
            }
            Text(item.id.take(12) + "… · " + state)
            Text("Expira: " + csmsReceiveTime(item.expiresAt),style=MaterialTheme.typography.bodySmall)
        }
        Row {
            TextButton(onClick={ page-- },enabled=page>1) { Text("Anterior") }
            TextButton(onClick={ page++ },enabled=data.hasNext && page<1000) { Text("Siguiente") }
        }
        Text("Eventos OCPP",style=MaterialTheme.typography.titleSmall)
        Text("Uploaded no confirma recepción. Las asociaciones temporales no son comprobantes.",
            style=MaterialTheme.typography.bodySmall)
        if (data.events.isEmpty()) Text("No hay eventos en esta página.")
        data.events.forEach { event ->
            Text(event.action + (event.status?.let { " · " + it } ?: ""))
            val direction = when(event.direction) {
                "in" -> " · Cargador → CSMS"
                "out" -> " · CSMS → Cargador"
                else -> " · Dirección desconocida"
            }
            val correlation = when(event.correlation) {
                "temporal" -> " · Temporal"
                "ambiguous" -> " · Ambigua"
                else -> ""
            }
            Text(csmsReceiveTime(event.at) + direction + correlation,style=MaterialTheme.typography.bodySmall)
        }
        Row {
            TextButton(onClick={ eventPage-- },enabled=eventPage>1) { Text("Anterior") }
            TextButton(onClick={ eventPage++ },enabled=data.eventsHaveNext && eventPage<1000) { Text("Siguiente") }
        }
    }
}

@Composable
internal fun DiagnosticFindings(fleet: WatchtowerFleet,target: DiagnosticTarget,digest: String) {
    var result by remember { mutableStateOf<DiagnosticAnalysis?>(null) }
    var failed by remember { mutableStateOf(false) }
    LaunchedEffect(fleet,target,digest) {
        try { result = fleet.diagnosticAnalysis(target,digest) }
        catch (e: CancellationException) { throw e }
        catch (_: Exception) { failed = true }
    }
    OutlinedCard(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp),verticalArrangement=Arrangement.spacedBy(4.dp)) {
            Text("Hallazgos · " + digest.take(12) + "…",style=MaterialTheme.typography.titleSmall)
            ModuleLoading(result == null && !failed)
            if (failed) ModuleNotice("No se pudo verificar el análisis.",isError=true)
            result?.let { data ->
                if (data.unavailable) Text("Análisis no disponible.")
                else {
                    Text(data.errors.toString() + " errores · " + data.warnings + " advertencias")
                    Text(data.scanned.toString() + "/" + data.eligible + " archivos · " + data.bytes + " B analizados")
                    if (data.partial) Text("Cobertura parcial.")
                    data.groups.forEach { group ->
                        val label = when(group.category) {
                            "ntp" -> "NTP / reloj"
                            "dns" -> "DNS"
                            "tls" -> "TLS / certificados"
                            "ocpp" -> "OCPP"
                            "network" -> "Red"
                            else -> "General"
                        }
                        Text(label + " · " + (if(group.severity=="error") "Error" else "Advertencia") + " · " + group.count)
                        Text(group.references.joinToString(" · ") { "Archivo " + it.first + ", línea " + it.second },
                            style=MaterialTheme.typography.bodySmall)
                    }
                    Text("Indicios en el texto analizado; no acreditan la salud del cargador.",
                        style=MaterialTheme.typography.bodySmall)
                }
            }
        }
    }
}
