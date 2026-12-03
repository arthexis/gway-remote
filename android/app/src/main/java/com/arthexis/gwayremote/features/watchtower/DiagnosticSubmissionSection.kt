package com.arthexis.gwayremote.features.watchtower

import android.content.Context
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import com.arthexis.gwayremote.ui.components.ModuleNotice
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.UUID

private val diagnosticLedgerLock = Any()
private val localId = Regex("[0-9a-f]{32}")

/** Only non-secret request IDs; no raw receipt or credential is stored on-device.
 * A pending local ID blocks a new send until explicitly closed with exact evidence.
 */
internal class DiagnosticLocalLedger(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences("watchtower_diagnostic_requests",Context.MODE_PRIVATE)

    private fun key(target: DiagnosticTarget) = target.node + "/" + target.source + "/" + target.charger

    fun read(target: DiagnosticTarget): String? = synchronized(diagnosticLedgerLock) {
        prefs.getString(key(target),null)?.also { require(localId.matches(it)) }
    }

    fun reserve(target: DiagnosticTarget,id: String) = synchronized(diagnosticLedgerLock) {
        require(localId.matches(id) && !prefs.contains(key(target)) && prefs.all.size < 96)
        // commit is synchronous and checked before the first submit request.
        check(prefs.edit().putString(key(target),id).commit())
    }

    fun close(target: DiagnosticTarget,id: String,evidence: DiagnosticProgress) = synchronized(diagnosticLedgerLock) {
        require(localId.matches(id) && evidence.id==id && evidence.mayClose &&
            prefs.getString(key(target),null)==id)
        check(prefs.edit().remove(key(target)).commit())
    }
}

@Composable
internal fun DiagnosticSubmissionSection(fleet: WatchtowerFleet,target: DiagnosticTarget,refresh: Int) {
    val context = LocalContext.current
    val ledger = remember(context) { DiagnosticLocalLedger(context) }
    val scope = rememberCoroutineScope()
    var loaded by remember(target) { mutableStateOf(false) }
    var admitted by remember(target,refresh) { mutableStateOf(false) }
    var reserved by remember(target) { mutableStateOf(false) }
    var savedId by remember(target) { mutableStateOf<String?>(null) }
    var progress by remember(target) { mutableStateOf<DiagnosticProgress?>(null) }
    var checking by remember(target) { mutableStateOf(false) }
    var statusError by remember(target) { mutableStateOf(false) }
    var checkVersion by remember(target) { mutableIntStateOf(0) }
    var showFindings by remember(target) { mutableStateOf(false) }
    var confirmClose by remember(target) { mutableStateOf(false) }
    var busy by remember(target) { mutableStateOf(false) }
    var notice by remember(target) { mutableStateOf<String?>(null) }
    var preview by remember(target,refresh) { mutableStateOf<DiagnosticPreview?>(null) }
    LaunchedEffect(fleet,target,refresh) {
        loaded=false
        try {
            savedId=withContext(Dispatchers.IO) { ledger.read(target) }
            reserved=savedId!=null
            admitted=fleet.diagnosticCanSubmit(target)
            loaded=true
        } catch(e: CancellationException) { throw e }
        catch(_: Exception) { admitted=false; notice="No se pudo comprobar la disponibilidad del envío." }
    }
    LaunchedEffect(fleet,target,savedId,checkVersion,refresh,busy) {
        val id=savedId ?: return@LaunchedEffect
        if(busy) return@LaunchedEffect
        checking=true
        statusError=false
        // Never use old evidence to unlock after a failed new check.
        progress=null
        try { progress=fleet.diagnosticProgress(target,id) }
        catch(e: CancellationException) { throw e }
        catch(_: Exception) { statusError=true }
        finally { checking=false }
    }
    if (reserved) {
        Text("Solicitud registrada: " + (savedId ?: "identificador sin verificar"))
        Text("No se reenviará automáticamente.",style=MaterialTheme.typography.bodySmall)
        if(checking) LinearProgressIndicator(Modifier.fillMaxWidth())
        if(statusError) ModuleNotice("No se pudo verificar el recibo. Se conserva el bloqueo.",isError=true)
        progress?.let { observed ->
            Text("Envío: " + when(observed.csms ?: observed.submission) {
                "accepted" -> "Reconocido por CSMS"
                "rejected" -> "Rechazado"
                else -> "Sin confirmar"
            })
            Text("Collector: " + when(observed.collector) {
                "pending" -> "Pendiente"
                "received" -> "Recibido"
                "expired" -> "Expirado"
                "revoked" -> "Revocado"
                else -> "Sin evidencia"
            })
            Text(when(observed.check) {
                "verified" -> "Comprobación verificada"
                "stale" -> "Respuesta anterior a la evidencia guardada"
                "conflict" -> "Evidencia contradictoria"
                "unavailable" -> "Comprobación no disponible"
                else -> "Sin comprobar"
            },style=MaterialTheme.typography.bodySmall)
            observed.verifiedAt?.let { Text("Última verificación: " + it,style=MaterialTheme.typography.bodySmall) }
            observed.digest?.let { digest ->
                Text("SHA-256 " + digest.take(12) + "… · " + observed.size + " B",
                    style=MaterialTheme.typography.bodySmall)
                TextButton(onClick={ showFindings=!showFindings }) { Text(if(showFindings) "Ocultar hallazgos" else "Ver hallazgos del recibo") }
                if(showFindings) key(digest) { DiagnosticFindings(fleet,target,digest) }
            }
            if(observed.mayClose && !checking && !busy) {
                TextButton(onClick={ confirmClose=true }) { Text("Cerrar seguimiento") }
            }
        }
        TextButton(enabled=!checking && !busy && savedId!=null,onClick={ checkVersion++ }) { Text("Consultar progreso") }
        if(confirmClose) {
            AlertDialog(onDismissRequest={ confirmClose=false },
                title={ Text("Cerrar seguimiento local") },
                text={ Text("Se conservarán los recibos en Controller. Cerrar no cancela una operación ni borra archivos.") },
                confirmButton={ TextButton(enabled=!busy && !checking && progress?.mayClose==true,onClick={
                    val evidence=progress ?: return@TextButton
                    val id=savedId ?: return@TextButton
                    if(!evidence.mayClose || evidence.id!=id) return@TextButton
                    confirmClose=false
                    busy=true
                    scope.launch {
                        try {
                            withContext(Dispatchers.IO) { ledger.close(target,id,evidence) }
                            reserved=false
                            savedId=null
                            progress=null
                            showFindings=false
                            notice="Seguimiento local cerrado."
                        } catch(e: CancellationException) { throw e }
                        catch(_: Exception) { notice="No se pudo cerrar el seguimiento." }
                        finally { busy=false }
                    }
                }) { Text("Cerrar") } },
                dismissButton={ TextButton(onClick={ confirmClose=false }) { Text("Cancelar") } })
        }
    }
    ModuleNotice(notice,isError=false)
    if (loaded && admitted && !reserved) {
        Button(enabled=!busy && preview==null,onClick={
            if (busy || reserved) return@Button
            busy=true
            notice=null
            scope.launch {
                try {
                    val id=UUID.randomUUID().toString().replace("-","")
                    val result=fleet.diagnosticPreview(target,id)
                    if (result.ready) preview=result
                    else notice="El servicio no está listo para solicitar diagnósticos."
                } catch(e: CancellationException) { throw e }
                catch(_: Exception) { notice="No se pudo comprobar la solicitud. No se envió." }
                finally { busy=false }
            }
        }) { Text("Solicitar diagnósticos") }
    }
    if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
    preview?.let { value ->
        AlertDialog(
            onDismissRequest={ if(!busy) preview=null },
            title={ Text("Confirmar solicitud de diagnóstico") },
            text={ Column {
                Text("Nodo: " + value.target.node)
                Text("Origen: " + value.target.source)
                Text("Cargador: " + value.target.charger)
                Text("Destino: Collector")
                Text("Se enviará GetDiagnostics una sola vez. La respuesta OCPP no confirma la recepción.")
            } },
            confirmButton={
                TextButton(enabled=!busy,onClick={
                    if (busy || reserved || value.target!=target || !value.ready) return@TextButton
                    busy=true
                    preview=null
                    scope.launch {
                        try {
                            withContext(Dispatchers.IO) { ledger.reserve(target,value.id) }
                            reserved=true
                            savedId=value.id
                            val state=fleet.diagnosticSubmit(value)
                            notice=when(state) {
                                "accepted" -> "Solicitud reconocida por CSMS. Recepción aún no confirmada."
                                "rejected" -> "CSMS rechazó la solicitud antes del envío."
                                else -> "Resultado sin confirmar. No se reintentará."
                            }
                        } catch(e: CancellationException) { throw e }
                        catch(_: Exception) {
                            // Even a failed local commit is treated conservatively:
                            // a durable ID may exist. No new ID is offered.
                            reserved=true
                            savedId=withContext(Dispatchers.IO) { runCatching { ledger.read(target) }.getOrNull() }
                            notice="Solicitud no confirmada. No se reintentará."
                        } finally { busy=false }
                    }
                }) { Text("Confirmar envío") }
            },
            dismissButton={ TextButton(enabled=!busy,onClick={ preview=null }) { Text("Cancelar") } }
        )
    }
}
