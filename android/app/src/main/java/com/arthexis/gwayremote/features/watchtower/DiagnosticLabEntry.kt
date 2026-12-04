package com.arthexis.gwayremote.features.watchtower

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.arthexis.gwayremote.ui.components.ModuleNotice
import kotlinx.coroutines.CancellationException

/** Separate from the normal CSMS evidence list; never invent a field charger. */
@Composable
internal fun DiagnosticLabEntry(fleet: WatchtowerFleet, refresh: Int) {
    var advertised by remember(fleet,refresh) { mutableStateOf(false) }
    var expanded by remember(fleet,refresh) { mutableStateOf(false) }
    var identity by remember(fleet,refresh) { mutableStateOf<DiagnosticIdentity?>(null) }
    var error by remember(fleet,refresh) { mutableStateOf(false) }
    var attempt by remember(fleet,refresh) { mutableIntStateOf(0) }
    LaunchedEffect(fleet,refresh) {
        try { advertised=fleet.diagnosticLabAvailable() }
        catch (e: CancellationException) { throw e }
        catch (_: Exception) { advertised=false }
    }
    if (!advertised) return
    OutlinedCard(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp),verticalArrangement=Arrangement.spacedBy(6.dp)) {
            Text("Laboratorio OCPP · gway-001",style=MaterialTheme.typography.titleSmall)
            Text("Instancia sintética independiente del CSMS habitual.",style=MaterialTheme.typography.bodySmall)
            TextButton(onClick={
                expanded=!expanded
                identity=null
                error=false
                if(expanded) attempt++
            }) { Text(if(expanded) "Cerrar laboratorio" else "Abrir laboratorio") }
            if(expanded) {
                LaunchedEffect(fleet,attempt) {
                    identity=null
                    error=false
                    try { identity=fleet.diagnosticIdentity() }
                    catch(e: CancellationException) { throw e }
                    catch(_: Exception) { error=true }
                }
                if(error) {
                    ModuleNotice("No se pudo verificar tu identidad de Watchtower.",isError=true)
                    TextButton(onClick={ attempt++ }) { Text("Reintentar identificación") }
                } else if(identity==null) {
                    Text("Verificando identidad…")
                }
                identity?.let { current ->
                    Text("Tu identificador de operador",style=MaterialTheme.typography.titleSmall)
                    SelectionContainer { Text(current.principal) }
                    Text("Identificador para vinculación local. No es una credencial ni concede acceso.",
                        style=MaterialTheme.typography.bodySmall)
                    key(current.principal,attempt) {
                        WatchtowerDiagnostics(fleet,DIAGNOSTIC_LAB_NODE,DIAGNOSTIC_LAB_CHARGER,refresh)
                    }
                }
            }
        }
    }
}
