package com.arthexis.gwayremote.features.odoo

import com.arthexis.gwayremote.*
import com.arthexis.gwayremote.ui.components.ModulePage
import com.arthexis.gwayremote.ui.components.ModuleLoading
import com.arthexis.gwayremote.ui.components.ModuleNotice
import com.arthexis.gwayremote.ui.components.ModuleActions

import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import java.net.URI
import com.arthexis.gwayremote.ui.components.CardLinkButton
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.FileDownload
import androidx.compose.ui.Alignment
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

internal fun quotationFooter(amount: String, date: String, state: String): String =
    "$amount · ${date.take(10)}" + if (state == "sent") " · Enviado" else ""

internal data class QuotationSummary(
    val id: Int, val name: String, val customer: String, val date: String,
    val state: String, val amount: String, val suggestedPdfFilename: String?,
    val brand: String?, val recordUrl: String?
)

internal fun validOdooRecordLink(raw: String?, id: Int): String? {
    if (id <= 0 || raw.isNullOrBlank() || raw.length > 512 ||
        raw.any { it.isWhitespace() || it == '\\' }) return null
    val url = runCatching { URI(raw) }.getOrNull() ?: return null
    return raw.takeIf { url.scheme == "https" && !url.host.isNullOrBlank() &&
        url.rawUserInfo == null && url.port in setOf(-1, 443) && url.path == "/web" &&
        url.rawQuery == null && url.rawFragment == "id=$id&model=sale.order&view_type=form" }
}

internal fun localQuotationFilename(name: String, suggested: String?): String {
    val folio = Regex("^([A-Za-z]+[0-9]+)(?:\\s|$)").find(name)?.groupValues?.get(1)
    val candidate = suggested?.takeIf {
        folio != null && it.startsWith("Cotización $folio ") &&
            Regex("Cotización [A-Za-z]+[0-9]+ [A-Z]{1,16} - [A-Za-z][A-Za-z ]{0,30}\\.pdf").matches(it)
    }
    return candidate ?: name + ".pdf"
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun OdooQuotationsPanel(
    endpoint: String,
    token: String,
    cachedPages: OdooScreenReadCache? = null,
    loadQuotations: suspend (String, String, String, Int) -> JSONObject = { host, accessToken, query, page ->
        ApiClient(host.trim(), accessToken).requestOdooPage(
            "odoo-quotations", JSONObject().put("query", query)
                .put("limit", 10).put("page", page).put("details", true)
        )
    }
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val fallback = remember(endpoint, token) { OdooScreenReadCache(endpoint, token) }
    val cache = (cachedPages?.takeIf { it.matches(endpoint, token) } ?: fallback).quotations
    val cached = remember(cache) { cache.latest }
    var query by remember(cache) { mutableStateOf(cached?.selection?.query.orEmpty()) }
    var submittedQuery by remember(cache) { mutableStateOf(cached?.selection?.query.orEmpty()) }
    var page by remember(cache) { mutableIntStateOf(cached?.selection?.page ?: 1) }
    var hasNext by remember(cache) { mutableStateOf(cached?.hasNext ?: false) }
    var records by remember(cache) { mutableStateOf(cached?.rows.orEmpty()) }
    var loading by remember(endpoint, token) { mutableStateOf(false) }
    var downloading by remember(endpoint, token) { mutableStateOf(false) }
    var status by remember(endpoint, token) { mutableStateOf("") }
    var refresh by remember(endpoint, token) { mutableIntStateOf(0) }
    var pending by remember(endpoint, token) { mutableStateOf<QuotationSummary?>(null) }

    val picker = rememberLauncherForActivityResult(
        ActivityResultContracts.CreateDocument("application/pdf")
    ) { uri: Uri? ->
        val selected = pending
        pending = null
        if (uri != null && selected != null) {
            downloading = true
            scope.launch {
                try {
                    val size = withContext(Dispatchers.IO) {
                        try {
                            val stream = context.contentResolver.openOutputStream(uri, "w")
                                ?: throw IllegalStateException("Cannot create PDF")
                            stream.use { OdooPdfTransfer.download(endpoint.trim(), token, selected.id,
                                selected.name, it) }
                        } catch (e: Exception) {
                            // Never leave a misleading partial PDF in Downloads.
                            runCatching { context.contentResolver.delete(uri, null, null) }
                            throw e
                        }
                    }
                    status = "PDF guardado ($size bytes)"
                } catch (e: Exception) {
                    status = "Descarga fallida: ${e.message ?: "Inténtalo nuevamente"}"
                } finally { downloading = false }
            }
        }
    }

    LaunchedEffect(endpoint, token, submittedQuery, page, refresh) {
        if (endpoint.isBlank() || token.isBlank()) {
            status = "Configura el endpoint HTTPS y el token de GWay Remote."
            loading = false
            return@LaunchedEffect
        }
        val selection = QuotationSelection(submittedQuery, page)
        val generation = refresh
        fun current() = selection == QuotationSelection(submittedQuery, page) && generation == refresh
        loading = true
        try {
            val response = loadQuotations(endpoint, token, selection.query, selection.page)
            val result = response.getJSONObject("result")
            val rows = result.getJSONArray("quotations")
            val next = result.getBoolean("has_next")
            val loadedRecords = (0 until rows.length()).mapNotNull { index ->
                val row = rows.optJSONObject(index) ?: return@mapNotNull null
                val id = row.optInt("id")
                val name = row.optString("name")
                if (id <= 0 || name.isBlank()) return@mapNotNull null
                QuotationSummary(
                    id, name, row.optString("customer"), row.optString("date"),
                    row.optString("state"), "${row.opt("total")} ${row.optString("currency", "MXN")}",
                    row.opt("suggested_pdf_filename") as? String,
                    (row.opt("vehicle_brand") as? String)?.takeIf { it.isNotBlank() && it.length <= 64 },
                    validOdooRecordLink(row.opt("odoo_record_url") as? String, id)
                )
            }
            currentCoroutineContext().ensureActive()
            if (!current()) return@LaunchedEffect
            cache.replace(selection, loadedRecords, next)
            records = loadedRecords
            hasNext = next
            status = if (records.isEmpty()) "No hay cotizaciones para esta búsqueda." else ""
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            currentCoroutineContext().ensureActive()
            if (current()) {
                status = if (cache.forSelection(selection) != null)
                    "No se pudieron actualizar las cotizaciones. Se muestran los últimos datos recibidos."
                else "No se pudieron cargar las cotizaciones: ${e.message ?: "Error de conexión"}"
            }
        } finally { if (current()) loading = false }
    }

    fun reloadVisible() {
        if (!loading && !downloading && pending == null) {
            loading = true
            refresh++
        }
    }

    fun changePage(newPage: Int, newQuery: String = submittedQuery) {
        if (downloading || pending != null || newPage < 1) return
        val selection = QuotationSelection(newQuery, newPage)
        val previous = QuotationSelection(submittedQuery, page)
        if (loading && selection == previous) return
        if (selection != previous) {
            val cachedSelection = cache.forSelection(selection)
            records = cachedSelection?.rows.orEmpty()
            hasNext = cachedSelection?.hasNext ?: false
            status = ""
        }
        submittedQuery = newQuery
        page = newPage
        loading = true
        refresh++
    }

    PullToRefreshBox(
        isRefreshing = loading,
        onRefresh = { reloadVisible() },
        modifier = Modifier.fillMaxSize().testTag("odoo-quotations-refresh")
    ) {
        ModulePage {
        OutlinedTextField(
            value = query, onValueChange = { query = it.take(80) },
            label = { Text("Folio o cliente") }, singleLine = true,
            modifier = Modifier.fillMaxWidth()
        )
        ModuleActions {
            Button(onClick = {
                changePage(1, query.trim())
            }, enabled = !downloading && pending == null &&
                (!loading || query.trim() != submittedQuery || page != 1)) {
                Text(if (loading && query.trim() == submittedQuery && page == 1) "Buscando…" else "Buscar")
            }
            OutlinedButton(onClick = {
                query = ""
                changePage(1, "")
            }, enabled = !downloading && pending == null &&
                (!loading || submittedQuery.isNotEmpty() || page != 1)) {
                Text("Recientes")
            }
        }
        ModuleLoading(downloading)
        ModuleNotice(status, isError = status.startsWith("No se pudieron") || status.startsWith("Descarga fallida") || status.startsWith("Configura"))
        records.forEach { row ->
            HorizontalDivider()
            Row(
                modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Column(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(2.dp)
                ) {
                    Text(
                        row.name, style = MaterialTheme.typography.titleSmall,
                        color = MaterialTheme.colorScheme.onSurface,
                        maxLines = 1, overflow = TextOverflow.Ellipsis
                    )
                    Text(
                        listOfNotNull(row.customer, row.brand).joinToString(" · "), style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                        maxLines = 1, overflow = TextOverflow.Ellipsis
                    )
                    Text(
                        quotationFooter(row.amount, row.date, row.state),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1, overflow = TextOverflow.Ellipsis
                    )
                }
                row.recordUrl?.let { url ->
                    CardLinkButton("Abrir en Odoo", external = true, onClick = {
                        try { context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }
                        catch (_: ActivityNotFoundException) { status = "No se encontró un navegador" }
                        catch (_: SecurityException) { status = "No se pudo abrir Odoo" }
                    })
                }
                IconButton(
                    onClick = {
                        pending = row
                        picker.launch(localQuotationFilename(row.name, row.suggestedPdfFilename))
                    },
                    enabled = !downloading && !loading && pending == null,
                    modifier = Modifier.size(48.dp)
                ) {
                    Icon(
                        imageVector = Icons.Outlined.FileDownload,
                        contentDescription = "Descargar PDF de ${row.name}",
                        tint = MaterialTheme.colorScheme.primary
                    )
                }
            }
        }
        if (!loading && (records.isNotEmpty() || page > 1)) {
            HorizontalDivider()
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                OutlinedButton(
                    onClick = { changePage(page - 1) },
                    enabled = page > 1 && !downloading
                ) { Text("Anterior") }
                Text("Página $page", style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurface)
                OutlinedButton(
                    onClick = { changePage(page + 1) },
                    enabled = hasNext && !downloading
                ) { Text("Siguiente") }
            }
        }
    }
}
}
