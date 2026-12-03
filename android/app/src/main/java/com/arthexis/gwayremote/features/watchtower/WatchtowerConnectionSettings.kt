package com.arthexis.gwayremote.features.watchtower

import android.content.Intent
import android.net.Uri
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import com.arthexis.gwayremote.features.feed.PRODUCTION_PACKAGE
import com.arthexis.gwayremote.ui.components.ModuleNotice
import com.arthexis.gwayremote.ui.components.ModuleSectionTitle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

@Composable
internal fun WatchtowerConnectionSettings(session: WatchtowerSession) {
    val context = LocalContext.current
    if (context.packageName != PRODUCTION_PACKAGE) return
    val account by session.status.collectAsState()
    var notice by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    HorizontalDivider()
    ModuleSectionTitle("Watchtower")
    Text(when {
        account.scopes.isEmpty() -> "Sin vincular para acceso multinodo."
        "gway:execute" in account.scopes -> "Vinculado. Watchtower verifica los permisos de cada operación."
        else -> "Vinculado para consultas de solo lectura."
    })
    ModuleNotice(notice ?: account.notice)
    OutlinedButton(enabled = !busy, onClick = {
        busy = true
        notice = null
        scope.launch {
            try {
                val url = session.begin()
                context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addCategory(Intent.CATEGORY_BROWSABLE))
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) { notice = "No se pudo abrir el inicio de sesión." }
            finally { busy = false }
        }
    }) { Text(if (account.scopes.isEmpty()) "Vincular Watchtower" else "Volver a vincular") }
    if (account.scopes.isNotEmpty()) TextButton(enabled = !busy, onClick = {
        busy = true
        scope.launch {
            try { session.unlink() }
            catch (e: CancellationException) { throw e }
            catch (_: Exception) { notice = "No se pudo desvincular Watchtower." }
            finally { busy = false }
        }
    }) { Text("Desvincular de este dispositivo") }
}
