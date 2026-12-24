package com.arthexis.gwayremote.features.feed

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.ui.Alignment
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import com.arthexis.gwayremote.features.requests.FeedOperatorRequests
import com.arthexis.gwayremote.features.githubhealth.GitHubActivityAlerts
import com.arthexis.gwayremote.ui.components.CardLinkButton
import com.arthexis.gwayremote.ui.components.ModuleNotice
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTagsAsResourceId

import kotlinx.coroutines.withContext

/** Wrap the existing Home scroll container; do not introduce a nested scroller. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun FeedRefreshHost(
    onRefreshHome: () -> Unit,
    content: @Composable (Long, (Boolean) -> Unit) -> Unit
) {
    var request by remember { mutableLongStateOf(0L) }
    var refreshing by remember { mutableStateOf(false) }
    val refresh: () -> Unit = {
        // A release check is independent of feed credentials and feed loading.
        onRefreshHome()
        if (!refreshing) request++
    }
    PullToRefreshBox(
        isRefreshing = refreshing,
        onRefresh = refresh,
        modifier = Modifier.fillMaxSize().testTag("rc-feed-pull-refresh").semantics {
            customActions = listOf(CustomAccessibilityAction("Actualizar actividad") {
                refresh()
                true
            })
        }
    ) {
        content(request) { refreshing = it }
    }
}

@Composable
internal fun ActivityFeedPanel(endpoint: String, token: String, onNavigate: (String) -> Unit,
                               refreshRequest: Long = 0L, onBusyChanged: (Boolean) -> Unit = {},
                               scrollState: ScrollState? = null, requestToken: String = "", requestNavigation: Long = 0L) {
    val context = LocalContext.current
    val cache = remember(context, endpoint) { FeedCache(context.applicationContext, endpoint) }
    val repository = remember(context, endpoint) { FeedRepository(context.applicationContext, endpoint) }
    val isCanary = context.packageName == CANARY_PACKAGE
    val configured = !isCanary && validMobileFeedKey(token) && runCatching { mobileFeedOrigin(endpoint) }.isSuccess
    var state by remember(endpoint, token) { mutableStateOf(FeedState()) }
    var category by remember(endpoint, token) { mutableStateOf<String?>(null) }
    var busy by remember(endpoint, token) { mutableStateOf(configured) }
    var paging by remember(endpoint, token) { mutableStateOf(false) }
    var offline by remember(endpoint, token) { mutableStateOf(false) }
    var notice by remember(endpoint, token) { mutableStateOf<String?>(null) }

    val refreshLock = remember(endpoint, token) { Mutex() }
    val currentRequest by rememberUpdatedState(refreshRequest)
    val busyCallback by rememberUpdatedState(onBusyChanged)
    LaunchedEffect(busy, paging) { busyCallback(busy && !paging) }

    suspend fun refresh(fresh: Boolean, cursor: Long? = null) = refreshLock.withLock {
        if (!configured) return@withLock
        if (!fresh && (!state.more || cursor == null || state.next != cursor || offline || notice != null)) return@withLock
        paging = !fresh
        busy = true
        try {
            val page = repository.page(token, cursor)
            state = state.merge(page, fresh, System.currentTimeMillis())
            offline = false
            notice = null
            val snapshot = state
            withContext(Dispatchers.IO) { runCatching { cache.write(token, snapshot) } }
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) {
            if (e is FeedHttpError && e.status in setOf(401, 403, 404, 405)) {
                state = FeedState()
                offline = false
                withContext(Dispatchers.IO) { cache.clear(token) }
                notice = if (e.status in setOf(401, 403)) "Acceso al feed no autorizado"
                    else "Actividad reciente aún no habilitada"
            } else {
                val now = System.currentTimeMillis()
                if (state.savedAt !in (now - CACHE_AGE_MS)..now) {
                    state = FeedState()
                    withContext(Dispatchers.IO) { cache.clear(token) }
                }
                offline = state.items.isNotEmpty()
                notice = if (offline) "Sin conexión · mostrando historial guardado" else "Actividad reciente no disponible"
            }
        } finally { busy = false; paging = false }
    }

    LaunchedEffect(endpoint, token) {
        if (configured) {
            // Snapshot before the initial load so an arrival during that load is not lost.
            var seen = currentRequest to FeedNotifications.changes.value
            val saved = withContext(Dispatchers.IO) { cache.read(token) }
            if (saved != null) { state = saved; offline = true }
            busy = false
            refresh(true)
            combine(snapshotFlow { currentRequest }, FeedNotifications.changes) { request, change -> request to change }
                .collect { signal ->
                    if (signal != seen) {
                        seen = signal
                        refresh(true)
                    }
                }
        }
    }
    val prefetchPx = with(LocalDensity.current) { 224.dp.roundToPx() }
    FeedAutoPagination(scrollState, prefetchPx, cursorAtEnd = {
        if (configured) state.prefetchCursor(busy, offline, notice) else null
    }, onLoad = { refresh(false, it) })
    if (isCanary) Text("Actividad reciente · CANARY (USB)", style = MaterialTheme.typography.labelMedium)
    if (!configured) {
        Text("Actividad reciente", style = MaterialTheme.typography.titleMedium)
        ModuleNotice(if (isCanary) "Feed aislado: requiere prueba USB autorizada." else "Configura la API Key y el endpoint HTTPS desde el menú lateral.")
    } else {
        FeedContent(state, category, busy, offline, notice,
            onCategory = { category = it },
            onRead = { seq ->
                val snapshot = state.mark(seq)
                // Publish only after the atomic local write succeeds.
                if (runCatching { cache.write(token, snapshot) }.getOrDefault(false)) {
                    state = snapshot
                    notice = null
                } else {
                    notice = "No se pudo marcar como leído"
                }
            },
            allowExternalActions = !isCanary,
            paging = paging,
            githubAlerts = { show -> GitHubActivityAlerts(endpoint, token, refreshRequest, show) },
            privateRequests = if (requestToken.isNotBlank()) {
                { show -> FeedOperatorRequests(requestToken, refreshRequest, requestNavigation, show) }
            } else null,
            onNavigate = onNavigate,
            onLink = { link ->
                safeFeedLink(link)?.let {
                    try { context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(it))) }
                    catch (_: Exception) { notice = "No se pudo abrir el enlace" }
                }
            })
    }
}

/** Observe the existing Home scroller, without nesting another scroll container. */
@Composable
internal fun FeedAutoPagination(
    scroll: ScrollState?, prefetchPx: Int,
    cursorAtEnd: () -> Long?, onLoad: suspend (Long) -> Unit
) {
    val cursorProvider by rememberUpdatedState(cursorAtEnd)
    val load by rememberUpdatedState(onLoad)
    LaunchedEffect(scroll, prefetchPx) {
        if (scroll == null) return@LaunchedEffect
        snapshotFlow {
            val max = scroll.maxValue
            if (max != Int.MAX_VALUE && max - scroll.value <= prefetchPx) cursorProvider() else null
        }.filterNotNull().collect { load(it) }
    }
}

@OptIn(ExperimentalLayoutApi::class, ExperimentalComposeUiApi::class, ExperimentalMaterial3Api::class)
@Composable
internal fun FeedContent(state: FeedState, category: String?, busy: Boolean, offline: Boolean,
                         notice: String?, onCategory: (String?) -> Unit,
                         onRead: (Long) -> Unit,
                         onNavigate: (String) -> Unit, onLink: (String) -> Unit,
                         allowExternalActions: Boolean = true, paging: Boolean = false,
                         privateRequests: (@Composable (Boolean) -> Unit)? = null,
                         githubAlerts: (@Composable (Boolean) -> Unit)? = null) {
    HorizontalDivider()
    Text("Actividad reciente", style = MaterialTheme.typography.titleLarge,
        modifier = if (!busy && !offline && notice == null)
            Modifier.testTag("rc-feed-ready").semantics { testTagsAsResourceId = true }
        else Modifier)
    if (busy && !paging) LinearProgressIndicator(Modifier.fillMaxWidth())
    if (offline) Text("Historial offline", color = MaterialTheme.colorScheme.onSurfaceVariant)
    ModuleNotice(notice)
    // Use the whole list that can actually be shown, not the currently selected
    // slice, read receipts, or merely configured auxiliary panels.
    val categories = state.visible(null).map { it.category }.filter { it.isNotBlank() }.distinct().sorted()
    val activeCategory = category?.takeIf { it in categories }
    val updateCategory by rememberUpdatedState(onCategory)
    LaunchedEffect(category, activeCategory) {
        if (category != activeCategory) updateCategory(activeCategory)
    }
    if (categories.isNotEmpty()) {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            FilterChip(selected = activeCategory == null, onClick = { onCategory(null) }, label = { Text("Todos") })
            categories.forEach { value ->
                FilterChip(selected = activeCategory == value, onClick = { onCategory(value) },
                    label = { Text(value) })
            }
        }
    }
    privateRequests?.invoke(activeCategory == null || activeCategory == "Operaciones")
    githubAlerts?.invoke(activeCategory == null || activeCategory == "github" || activeCategory == "ci")
    val visible = state.visible(activeCategory)
    if (visible.isEmpty() && !busy && activeCategory != "Operaciones") Text("No hay actividad para mostrar")
    for (item in visible) {
        key(item.seq) {
            val dismissAction by rememberUpdatedState(onRead)
            val canDismiss by rememberUpdatedState(!busy)
            val dismiss = rememberSwipeToDismissBoxState(
                confirmValueChange = { value ->
                    if (canDismiss && value == SwipeToDismissBoxValue.EndToStart) dismissAction(item.seq)
                    // Only the durable read-state update removes the card. A failed write
                    // returns it to its resting position instead of hiding the receipt.
                    false
                }
            )
            SwipeToDismissBox(
                state = dismiss,
                enableDismissFromStartToEnd = false,
                enableDismissFromEndToStart = !busy,
                modifier = Modifier.fillMaxWidth().testTag("feed-item-${item.seq}").semantics {
                    customActions = if (busy) emptyList() else listOf(
                        CustomAccessibilityAction("Marcar leído") { dismissAction(item.seq); true }
                    )
                },
                backgroundContent = {
                    if (dismiss.dismissDirection == SwipeToDismissBoxValue.EndToStart) {
                        Surface(Modifier.fillMaxSize(), shape = MaterialTheme.shapes.medium,
                            color = MaterialTheme.colorScheme.secondaryContainer) {
                            Box(Modifier.fillMaxSize().padding(end = 16.dp), contentAlignment = Alignment.CenterEnd) {
                                Icon(Icons.Filled.Check, contentDescription = null,
                                    tint = MaterialTheme.colorScheme.onSecondaryContainer)
                            }
                        }
                    }
                }
            ) {
                OutlinedCard(Modifier.fillMaxWidth()) {
                    Row(Modifier.fillMaxWidth().padding(start = 12.dp, top = 10.dp, bottom = 10.dp, end = 4.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                            Text(item.title, style = MaterialTheme.typography.titleSmall)
                            Text(item.summary, style = MaterialTheme.typography.bodyMedium)
                            Text(listOf(item.category, item.severity, item.node, item.repository)
                                .filter { it.isNotBlank() }.joinToString(" · "), style = MaterialTheme.typography.bodySmall)
                            Text(runCatching { java.time.Instant.parse(item.time).atZone(java.time.ZoneId.systemDefault())
                                .format(java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm")) }
                                .getOrDefault(item.time), style = MaterialTheme.typography.bodySmall)
                        }
                        if (allowExternalActions) {
                            // Keep independent internal/external destinations, without a bottom action row.
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                item.moduleId?.let { id ->
                                    CardLinkButton("Abrir módulo", enabled = !busy,
                                        onClick = { onRead(item.seq); onNavigate(id) })
                                }
                                safeFeedLink(item.url)?.let { link ->
                                    CardLinkButton("Abrir enlace", enabled = !busy, external = true,
                                        onClick = { onRead(item.seq); onLink(link) })
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    if (paging) LinearProgressIndicator(Modifier.fillMaxWidth())
    else if (!state.more && state.items.size >= CACHE_LIMIT) Text("Límite de historial local alcanzado")
}
