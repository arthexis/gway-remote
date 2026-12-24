package com.arthexis.gwayremote.features.odoo

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.PersistableBundle
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowForward
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import com.arthexis.gwayremote.ApiClient
import com.arthexis.gwayremote.ui.components.ModulePage
import com.arthexis.gwayremote.ui.components.ModuleNotice
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import org.json.JSONObject

private fun copySensitive(context: Context, value: String) {
    val clip = ClipData.newPlainText("", value)
    clip.description.extras = PersistableBundle().apply {
        putBoolean("android.content.extra.IS_SENSITIVE", true)
    }
    context.getSystemService(ClipboardManager::class.java).setPrimaryClip(clip)
}

@Composable
internal fun OpportunityCopyDialog(
    opportunity: Opportunity,
    onDismiss: () -> Unit,
    onCopy: (String) -> Unit
) {
    var copied by remember(opportunity.id) { mutableIntStateOf(-1) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Copiar datos") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                opportunity.copyValues.forEachIndexed { index, value ->
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Text(value.ifBlank { "—" }, modifier = Modifier.weight(1f))
                        IconButton(enabled = value.isNotBlank(), onClick = {
                            onCopy(value)
                            copied = index
                        }, modifier = Modifier.testTag("opportunity-copy-$index")) {
                            Icon(Icons.Outlined.ContentCopy,
                                contentDescription = if (copied == index) "Copiado" else "Copiar línea ${index + 1}")
                        }
                    }
                    if (index < opportunity.copyValues.lastIndex) HorizontalDivider()
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Cerrar") } }
    )
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun OpportunityActions(opportunity: Opportunity, onCopy: () -> Unit, onOpen: (String) -> Unit) {
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedButton(onClick = onCopy) { Text("Copiar datos") }
        OutlinedButton(enabled = opportunity.consentUrl != null, onClick = {
            opportunity.consentUrl?.let(onOpen)
        }) { Text("Consentimiento") }
        OutlinedButton(enabled = opportunity.quotationUrl != null, onClick = {
            opportunity.quotationUrl?.let(onOpen)
        }) { Text(opportunity.quotationLabel) }
    }
    if (opportunity.consentUrl == null)
        Text("Carta no disponible", style = MaterialTheme.typography.labelSmall)
}

@Composable
private fun OpportunityDetail(
    opportunity: Opportunity,
    error: String,
    onBack: () -> Unit,
    onCopy: () -> Unit,
    onOpen: (String) -> Unit,
) {
    val scroll = rememberScrollState()
    BackHandler(onBack = onBack)
    ModulePage(scrollState = scroll) {
        TextButton(onClick = onBack) { Text("Volver a Oportunidades") }
        Text(opportunity.customer.ifBlank { "Cliente pendiente" }, style = MaterialTheme.typography.headlineSmall)
        ModuleNotice(error, isError = true)
        Text(opportunity.status, style = MaterialTheme.typography.titleMedium)
        Text(opportunity.stageDuration)
        opportunity.stageSinceDisplay()?.let { Text("En esta etapa desde: $it") }
        listOf(
            "Oportunidad" to opportunity.title, "Teléfono" to opportunity.phone,
            "Dirección" to opportunity.address, "Prioridad" to opportunity.priority,
            "Tipo de solicitud" to opportunity.requestType
        ).filter { it.second.isNotBlank() }.forEach { (label, value) ->
            Column {
                Text(label, style = MaterialTheme.typography.labelMedium)
                Text(value, style = MaterialTheme.typography.bodyMedium)
            }
        }
        OpportunityActions(opportunity, onCopy, onOpen)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun OdooOpportunitiesPanel(
    endpoint: String,
    token: String,
    cachedPages: OdooScreenReadCache? = null,
    loadOpportunities: suspend (String, String, Int) -> JSONObject = { host, accessToken, page ->
        ApiClient(host.trim(), accessToken).requestOdooPage(
            "odoo-opportunities", JSONObject().put("page", page).put("limit", 20)
        )
    }
) {
    val context = LocalContext.current
    val fallback = remember(endpoint, token) { OdooScreenReadCache(endpoint, token) }
    val cache = (cachedPages?.takeIf { it.matches(endpoint, token) } ?: fallback).opportunities
    val cached = remember(cache) { cache.latest }
    var records by remember(cache) { mutableStateOf(cached?.rows.orEmpty()) }
    var page by remember(cache) { mutableIntStateOf(cached?.selection ?: 1) }
    var hasNext by remember(cache) { mutableStateOf(cached?.hasNext ?: false) }
    var refresh by remember(endpoint, token) { mutableIntStateOf(0) }
    var loading by remember(endpoint, token) { mutableStateOf(true) }
    var error by remember(endpoint, token) { mutableStateOf("") }
    var linkError by remember(endpoint, token) { mutableStateOf("") }
    var selectedId by remember(endpoint, token) { mutableStateOf<Int?>(null) }
    var detailId by remember(endpoint, token) { mutableStateOf<Int?>(null) }
    val listScroll = rememberScrollState()

    LaunchedEffect(endpoint, token, page, refresh) {
        if (endpoint.isBlank() || token.isBlank()) {
            error = "Configura el acceso de GWay Remote."
            loading = false
            return@LaunchedEffect
        }
        val requestPage = page
        val generation = refresh
        fun current() = requestPage == page && generation == refresh
        loading = true
        try {
            val result = parseOpportunityPage(loadOpportunities(endpoint, token, requestPage))
            currentCoroutineContext().ensureActive()
            if (!current()) return@LaunchedEffect
            cache.replace(requestPage, result.rows, result.hasNext)
            records = result.rows
            hasNext = result.hasNext
            if (records.none { it.id == selectedId }) selectedId = null
            if (records.none { it.id == detailId }) detailId = null
            error = ""
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            currentCoroutineContext().ensureActive()
            if (current()) {
                error = if (cache.forSelection(requestPage) == null)
                    "Oportunidades no disponibles. Verifica el acceso a CRM."
                else "No se pudo actualizar. Se muestran los últimos datos recibidos."
            }
        } finally { if (current()) loading = false }
    }

    fun reload() {
        if (!loading) { loading = true; refresh++ }
    }
    fun changePage(next: Int) {
        if (!loading && next > 0) {
            selectedId = null
            detailId = null
            loading = true
            val prior = cache.forSelection(next)
            records = prior?.rows.orEmpty()
            hasNext = prior?.hasNext ?: false
            page = next
        }
    }

    fun openDocument(url: String) {
        try {
            context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            linkError = ""
        } catch (_: Exception) {
            linkError = "No se pudo abrir el enlace."
        }
    }

    val detailed = records.firstOrNull { it.id == detailId }
    if (detailed != null) {
        OpportunityDetail(detailed, linkError, onBack = { detailId = null; linkError = "" },
            onCopy = { selectedId = detailed.id }, onOpen = ::openDocument)
    } else PullToRefreshBox(isRefreshing = loading, onRefresh = ::reload,
        modifier = Modifier.fillMaxSize().testTag("odoo-opportunities-refresh")) {
        ModulePage(scrollState = listScroll) {
            ModuleNotice(error, isError = true)
            ModuleNotice(linkError, isError = true)
            if (!loading && error.isEmpty() && records.isEmpty())
                Text("No hay oportunidades pendientes.")
            records.forEach { opportunity ->
                HorizontalDivider()
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                        Text(opportunity.customer.ifBlank { "Cliente pendiente" },
                            style = MaterialTheme.typography.titleMedium)
                        Text(opportunity.status, style = MaterialTheme.typography.bodyMedium)
                        Text(opportunity.stageDuration, style = MaterialTheme.typography.labelMedium)
                    }
                    IconButton(onClick = { detailId = opportunity.id; linkError = "" }) {
                        Icon(Icons.AutoMirrored.Filled.ArrowForward, contentDescription = "Ver detalles")
                    }
                }
                OpportunityActions(opportunity, onCopy = { selectedId = opportunity.id }, onOpen = ::openDocument)
            }
            if (page > 1 || hasNext) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically) {
                    OutlinedButton(enabled = !loading && page > 1, onClick = { changePage(page - 1) }) { Text("Anterior") }
                    Text("Página $page")
                    OutlinedButton(enabled = !loading && hasNext, onClick = { changePage(page + 1) }) { Text("Siguiente") }
                }
            }
        }
    }
    records.firstOrNull { it.id == selectedId }?.let { opportunity ->
        OpportunityCopyDialog(opportunity, { selectedId = null }) { value -> copySensitive(context, value) }
    }
}
