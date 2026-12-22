package com.arthexis.gwayremote.features.liturgia

import android.content.Intent
import android.content.ActivityNotFoundException
import android.net.Uri
import androidx.compose.ui.platform.LocalContext
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.background
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.OpenInNew
import androidx.compose.ui.Alignment
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import java.util.Locale
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.arthexis.gwayremote.ui.components.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import java.time.Duration
import java.time.ZonedDateTime
import java.time.LocalDate
import java.time.ZoneId

private data class Load<T>(val value: T? = null, val loading: Boolean = false, val error: Boolean = false)
private suspend fun <T> load(block: suspend () -> T): Load<T> = try {
    Load(value = block())
} catch (e: CancellationException) {
    throw e
} catch (_: Exception) {
    // Do not expose raw server errors or potentially protected text in logs.
    Load(error = true)
}

private data class VerseRequest(val passage: Passage, val offset: Int = 0)
private data class SearchPageRequest(val query: SearchRequest, val offset: Int = 0)

// Save only local UI selections and reference metadata. Response pages,
// protected verse text, credentials, transport and in-flight work are never saved.
private val dateSaver = Saver<LocalDate, String>(
    save = { it.toString() }, restore = { runCatching { LocalDate.parse(it) }.getOrNull() }
)
private val verseRequestSaver = listSaver<VerseRequest?, Any>(
    save = { request -> request?.let {
        listOf(SavedPassage(DEFAULT_EDITION, it.passage).encode(), it.offset)
    }.orEmpty() },
    restore = { values ->
        if (values.size != 2) null else {
            val passage = (values[0] as? String)?.let(SavedPassage::decode)?.passage
            val offset = (values[1] as? Int)?.takeIf { it in 0..40000 }
            if (passage != null && offset != null) VerseRequest(passage, offset) else null
        }
    }
)
private val searchRequestSaver = listSaver<SearchPageRequest?, Any>(
    save = { request -> request?.let {
        listOf(it.query.query, it.query.mode, it.query.operator,
            it.query.testament.orEmpty(), it.query.bookId.orEmpty(), it.offset)
    }.orEmpty() },
    restore = { values ->
        if (values.size != 6) null else runCatching {
            val query = SearchRequest(values[0] as String, values[1] as String, values[2] as String,
                (values[3] as String).ifEmpty { null }, (values[4] as String).ifEmpty { null })
            val offset = values[5] as Int
            SearchPageRequest(query, offset).takeIf { query.valid() && offset in 0..40000 }
        }.getOrNull()
    }
)

private val liturgiaZone = ZoneId.of("America/Monterrey")

/** A dedicated module view; the shell will register it after transport acceptance. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun LiturgiaPanel(source: LiturgiaSource, libraryOverride: LiturgiaLocalLibrary? = null,
    externalOpener: ((String) -> Unit)? = null) {
    val context = LocalContext.current
    var browserError by remember(source) { mutableStateOf(false) }
    val openDhh: (String) -> Unit = { url ->
        browserError = false
        try {
            if (externalOpener != null) externalOpener(url)
            else context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        } catch (_: ActivityNotFoundException) { browserError = true }
          catch (_: SecurityException) { browserError = true }
    }
    val library = remember(context, libraryOverride) { libraryOverride ?: LiturgiaLocalLibrary(context) }
    var bookmarks by remember(library) { mutableStateOf(library.bookmarks()) }
    var history by remember(library) { mutableStateOf(library.history()) }
    var readingMode by rememberSaveable(source) { mutableStateOf(false) }
    var tab by rememberSaveable(source) { mutableIntStateOf(0) }
    var edition by rememberSaveable(source) { mutableStateOf(DEFAULT_EDITION) }
    var editions by remember(source) { mutableStateOf(Load<List<Edition>>(loading = true)) }
    var books by remember(source, edition) { mutableStateOf(Load<List<BibleBook>>(loading = true)) }
    var today by remember { mutableStateOf(LocalDate.now(liturgiaZone)) }
    var day by rememberSaveable(source, stateSaver = dateSaver) { mutableStateOf(today) }
    LaunchedEffect(Unit) {
        while (true) {
            val now = ZonedDateTime.now(liturgiaZone)
            today = now.toLocalDate()
            delay(Duration.between(now, today.plusDays(1).atStartOfDay(liturgiaZone)).toMillis().coerceAtLeast(1))
        }
    }
    var form by rememberSaveable(source) { mutableStateOf("auto") }
    var dayData by remember(source, day, form) { mutableStateOf(Load<DayReadings>(loading = true)) }
    var bookId by rememberSaveable(source, edition) { mutableStateOf("") }
    var chapter by rememberSaveable(source, edition) { mutableIntStateOf(1) }
    var verses by rememberSaveable(source, edition) { mutableStateOf("") }
    var request by rememberSaveable(source, edition, stateSaver = verseRequestSaver) { mutableStateOf<VerseRequest?>(null) }
    var passageData by remember(source, edition, request) { mutableStateOf(Load<VersePage>()) }
    var query by rememberSaveable(source) { mutableStateOf("") }
    var mode by rememberSaveable(source) { mutableStateOf("phrase") }
    var operator by rememberSaveable(source) { mutableStateOf("AND") }
    var scope by rememberSaveable(source, edition) { mutableStateOf("all") }
    var searchBook by rememberSaveable(source, edition) { mutableStateOf("") }
    var searchRequest by rememberSaveable(source, edition, stateSaver = searchRequestSaver) { mutableStateOf<SearchPageRequest?>(null) }
    var searchData by remember(source, edition, searchRequest) { mutableStateOf(Load<VersePage>()) }
    var compareEdition by rememberSaveable(source, edition) { mutableStateOf("") }
    var comparison by remember(source, edition, request, compareEdition) { mutableStateOf(Load<VersePage>()) }
    var statistics by remember(source, edition) { mutableStateOf(Load<BibleStats>()) }
    var retry by remember(source) { mutableIntStateOf(0) }
    var info by remember(source, day, form) { mutableStateOf(false) }

    LaunchedEffect(source, retry) {
        editions = Load(loading = true)
        editions = load { source.translations() }
    }
    LaunchedEffect(source, edition, retry) {
        books = Load(loading = true)
        books = load { source.books(edition) }
    }
    LaunchedEffect(source, day, form, retry) {
        dayData = Load(loading = true)
        dayData = load { source.readings(day, form, DEFAULT_EDITION) }
    }
    LaunchedEffect(source, edition, request, retry) {
        val current = request
        passageData = if (current == null) Load() else {
            passageData = Load(loading = true)
            load { source.verse(current.passage, edition, current.offset).also { require(it.translationId == edition) } }
        }
    }
    LaunchedEffect(source, edition, searchRequest, retry) {
        val current = searchRequest
        searchData = if (current == null) Load() else {
            searchData = Load(loading = true)
            load { source.search(current.query, edition, current.offset).also { require(it.translationId == edition) } }
        }
    }

    LaunchedEffect(edition, request, passageData.value) {
        val current = request
        if (current != null && passageData.value?.items?.isNotEmpty() == true)
            history = library.record(SavedPassage(edition, current.passage))
    }
    LaunchedEffect(source, edition, tab, retry) {
        if (tab == 1) statistics = load { source.analytics(edition) }
    }
    LaunchedEffect(source, request, compareEdition, retry) {
        val current = request
        val other = compareEdition
        if (current != null && other.isNotBlank()) {
            comparison = Load(loading = true)
            comparison = load { source.verse(current.passage, other, current.offset).also { require(it.translationId == other) } }
        }
    }

    fun openPassage(passage: Passage) {
        bookId = passage.bookId
        chapter = passage.chapter
        verses = passage.first?.let { first ->
            if (passage.last != null && passage.last != first) "$first-${passage.last}" else "$first"
        } ?: ""
        request = VerseRequest(passage)
        tab = 1
    }

    val refreshing = editions.loading || books.loading || dayData.loading || passageData.loading ||
        searchData.loading || comparison.loading
    val refresh: () -> Unit = { if (!refreshing) { today = LocalDate.now(liturgiaZone); retry++ } }
    PullToRefreshBox(isRefreshing = refreshing, onRefresh = refresh,
        modifier = Modifier.fillMaxSize().testTag("liturgia-refresh").semantics {
            customActions = listOf(CustomAccessibilityAction("Actualizar") {
                if (refreshing) false else { refresh(); true }
            })
        }) {
        ModulePage {
            Text("Lecturas, Biblia y búsqueda", style = MaterialTheme.typography.bodyMedium)
            ModuleNotice(if (browserError) "No se pudo abrir el navegador." else null, browserError)
            val available = editions.value.orEmpty()
            val selected = available.firstOrNull { it.id == edition }
            if (tab == 1 || tab == 2) {
                ModuleLoading(editions.loading)
                ModuleNotice(if (editions.error) "No se pudieron consultar las traducciones." else null, editions.error)
                Choice("Traducción", selected?.name ?: edition, available.map { it.id to it.name }) { edition = it }
                if (selected != null && !mayDisplayText(edition, selected.textAvailable)) {
                    ModuleNotice("Esta edición solo tiene referencias disponibles para consulta remota.")
                    if (edition == DEFAULT_EDITION) ModuleNotice("Los enlaces abren DHH, edición en línea, en tu navegador.")
                }
                if (available.isNotEmpty() && selected == null) {
                    ModuleNotice("La edición seleccionada no está instalada. Elige otra explícitamente.")
                }
            }
            TabRow(selectedTabIndex = tab) {
                listOf("Hoy", "Biblia", "Buscar", "Calendario").forEachIndexed { i, title ->
                    Tab(selected = tab == i, onClick = { tab = i }, text = { Text(title) })
                }
            }
            when (tab) {
                0 -> {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        OutlinedButton(onClick = { day = day.minusDays(1) },
                            contentPadding = PaddingValues(0.dp),
                            modifier = Modifier.size(48.dp).semantics { contentDescription = "Día anterior" }) { Text("‹") }
                        TextButton(onClick = { today = LocalDate.now(liturgiaZone); day = today },
                            contentPadding = PaddingValues(horizontal = 4.dp, vertical = 6.dp),
                            modifier = Modifier.weight(1f).semantics { contentDescription = "Volver a hoy" }) {
                            LiturgiaDatePair(day, today)
                        }
                        OutlinedButton(onClick = { day = day.plusDays(1) },
                            contentPadding = PaddingValues(0.dp),
                            modifier = Modifier.size(48.dp).semantics { contentDescription = "Día siguiente" }) { Text("›") }
                    }
                    LongYearTracker(day)
                    var formMenu by remember { mutableStateOf(false) }
                    val forms = listOf("auto" to "Automática", "ordinary" to "Ordinaria", "proper" to "Propia")
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Text("Formulario", style = MaterialTheme.typography.labelMedium, modifier = Modifier.weight(1f))
                        Box {
                            TextButton(onClick = { formMenu = true }) { Text(forms.first { it.first == form }.second) }
                            DropdownMenu(expanded = formMenu, onDismissRequest = { formMenu = false }) {
                                forms.forEach { (id, label) ->
                                    DropdownMenuItem(text = { Text(label) }, onClick = { form = id; formMenu = false })
                                }
                            }
                        }
                    }
                    val loadedDay = dayData.value
                    val link = loadedDay?.let(::dailyDhhLink)
                    val omitted = link?.omitted.orEmpty()
                    val linkTag = when {
                        link == null -> "rc-liturgia-dhh-disabled"
                        omitted.isNotEmpty() -> "rc-liturgia-dhh-partial"
                        else -> "rc-liturgia-dhh-complete"
                    }
                    Button(onClick = { link?.let { openDhh(it.url) } }, enabled = link != null,
                        modifier = Modifier.fillMaxWidth().testTag(linkTag)) {
                        Text("Leer en DHH")
                        Spacer(Modifier.width(8.dp))
                        Icon(Icons.Default.OpenInNew, contentDescription = null, modifier = Modifier.size(18.dp))
                    }
                    if (omitted.isNotEmpty()) {
                        Text("Se omiten lecturas sin referencias DHH verificadas: " +
                            omitted.joinToString(", ") + ".",
                            modifier = Modifier.testTag("rc-liturgia-dhh-omitted"),
                            style = MaterialTheme.typography.bodySmall)
                    } else if (link == null && !dayData.loading) {
                        val reason = when (loadedDay?.status) {
                            "stale" -> "Las referencias están desactualizadas. Actualiza para consultar."
                            "cache_unavailable", "calendar_only" -> "Las lecturas de este día no están disponibles."
                            "form_unavailable" -> "El formulario seleccionado no está disponible."
                            else -> "No hay referencias DHH verificadas para abrir."
                        }
                        Text(reason, modifier = Modifier.testTag("rc-liturgia-dhh-unavailable"),
                            style = MaterialTheme.typography.bodySmall)
                    }
                    ModuleLoading(dayData.loading)
                    ModuleNotice(if (dayData.error) "Lecturas no disponibles." else null, dayData.error)
                    loadedDay?.let { result ->
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            liturgicalColor(result.color)?.let { color ->
                                Box(Modifier.size(12.dp).background(color, CircleShape)
                                    .semantics { contentDescription = "Color litúrgico: " + liturgicalColorName(result.color) })
                                Spacer(Modifier.width(8.dp))
                            }
                            Column(Modifier.weight(1f)) {
                                Text(result.celebration ?: "Celebración no identificada",
                                    style = MaterialTheme.typography.titleMedium)
                                Text(when (result.selectedForm) {
                                    "ordinary" -> "Liturgia ordinaria"
                                    "proper" -> "Liturgia propia"
                                    else -> "Formulario no disponible"
                                }, style = MaterialTheme.typography.bodySmall)
                            }
                            IconButton(onClick = { info = true }) {
                                Icon(Icons.Default.Info, contentDescription = "Información litúrgica")
                            }
                        }
                        if (info) AlertDialog(onDismissRequest = { info = false },
                            title = { Text("Información litúrgica") },
                            text = {
                                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                    ModuleNotice(result.selectionSource)
                                    Text("Pasajes bíblicos; no incluye las oraciones del misal.")
                                    result.readings.forEach { reading ->
                                        reading.dhhNote?.let { note -> Text(listOfNotNull(reading.citation, note).joinToString(" · ")) }
                                        if (reading.dhhPassages.isEmpty()) {
                                            if (reading.linkPassages().isNotEmpty()) {
                                                Text("${reading.citation} · DHH abre versículos completos según la cita del día.")
                                            } else reading.note?.let { Text(it) }
                                        }
                                    }
                                    result.sources.forEach { Text(it, style = MaterialTheme.typography.bodySmall) }
                                }
                            }, confirmButton = { TextButton(onClick = { info = false }) { Text("Cerrar") } })
                        Column(Modifier.fillMaxWidth().testTag("rc-liturgia-today"),
                            verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            result.readings.forEachIndexed { index, reading ->
                                Column(Modifier.fillMaxWidth().padding(start = 8.dp, top = 2.dp, bottom = 2.dp)) {
                                    Text(if (reading.role == "psalm") "Salmo responsorial" else reading.label,
                                        style = MaterialTheme.typography.titleSmall)
                                    Text(dailyDisplayReference(reading),
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                                if (index != result.readings.lastIndex) HorizontalDivider()
                            }
                        }

                    }
                }
                1 -> {
                    val localCatalog = books.value.orEmpty()
                    val onlineOnly = if (edition == DEFAULT_EDITION)
                        dhhOnlineBooks.filter { online -> localCatalog.none { it.id == online.id } }
                        else emptyList()
                    val catalog = localCatalog + onlineOnly
                    val book = catalog.firstOrNull { it.id == bookId }
                    val externalOnly = onlineOnly.any { it.id == bookId }
                    ModuleLoading(books.loading)
                    ModuleNotice(if (books.error) "Catálogo no disponible." else null, books.error)
                    Choice("Libro", book?.name ?: "Seleccionar", catalog.map {
                        it.id to (it.name + if (onlineOnly.any { online -> online.id == it.id }) " (solo en línea)" else "")
                    }) {
                        bookId = it
                        chapter = catalog.first { b -> b.id == it }.chapters.firstOrNull() ?: 1
                        request = null
                    }
                    Choice("Capítulo", chapter.toString(), book?.chapters.orEmpty().map { it.toString() to it.toString() }) {
                        chapter = it.toInt()
                        request = null
                    }
                    OutlinedTextField(verses, { verses = it; request = null }, label = { Text("Versículos (opcional, 1-10)") },
                        modifier = Modifier.fillMaxWidth(), singleLine = true)
                    val range = parseRange(verses)
                    val validPassage = book != null && chapter in book.chapters && (verses.isBlank() || range != null)
                    Button(enabled = validPassage && !externalOnly,
                        onClick = { request = VerseRequest(Passage(bookId, chapter, range?.first, range?.last)) }) { Text("Consultar") }
                    if (edition == DEFAULT_EDITION && validPassage) {
                        dhhUrl(listOf(Passage(bookId, chapter, range?.first, range?.last).asDhhPassage()))?.let { url ->
                            TextButton(onClick = { openDhh(url) }) { Text("Leer pasaje en DHH") }
                        }
                    }
                    if (externalOnly) ModuleNotice("Libro no instalado en DHH local. Disponible en la edición en línea.")
                    ModuleActions {
                        val chapters = book?.chapters.orEmpty()
                        val index = chapters.indexOf(chapter)
                        OutlinedButton(enabled = index > 0, onClick = {
                            if (externalOnly) { chapter = chapters[index - 1]; verses = ""; request = null }
                            else openPassage(Passage(bookId, chapters[index - 1]))
                        }) { Text("Anterior") }
                        OutlinedButton(enabled = index >= 0 && index < chapters.lastIndex,
                            onClick = {
                                if (externalOnly) { chapter = chapters[index + 1]; verses = ""; request = null }
                                else openPassage(Passage(bookId, chapters[index + 1]))
                            }) { Text("Siguiente") }
                    }
                    statistics.value?.let { Text("${it.books} libros · ${it.chapters} capítulos instalados") }
                    request?.let { current ->
                        val saved = SavedPassage(edition, current.passage)
                        ModuleActions {
                            OutlinedButton(onClick = { readingMode = !readingMode }) { Text(if (readingMode) "Tamaño normal" else "Lectura ampliada") }
                            OutlinedButton(onClick = { bookmarks = library.toggle(saved) }) { Text(if (saved in bookmarks) "Quitar marcador" else "Guardar") }
                            OutlinedButton(onClick = {
                                val intent = Intent(Intent.ACTION_SEND).apply {
                                    type = "text/plain"
                                    putExtra(Intent.EXTRA_TEXT, saved.label)
                                }
                                context.startActivity(Intent.createChooser(intent, "Compartir referencia"))
                            }) { Text("Compartir") }
                        }
                        Choice("Comparar traducción", available.firstOrNull { it.id == compareEdition }?.name ?: "Sin comparación",
                            listOf("" to "Sin comparación") + available.filter { it.id != edition }.map { it.id to it.name }) { compareEdition = it }
                    }
                    ResultPage(passageData, request?.offset ?: 0, pageSize = 100,
                        onPage = { offset -> request = request?.copy(offset = offset) }, enlarged = readingMode, onDhh = openDhh)
                    if (compareEdition.isNotBlank() && request != null) {
                        Text("Comparación", style = MaterialTheme.typography.titleMedium)
                        ResultPage(comparison, request?.offset ?: 0, pageSize = 100,
                            onPage = { offset -> request = request?.copy(offset = offset) }, enlarged = readingMode, onDhh = openDhh)
                    }
                    Text("Marcadores", style = MaterialTheme.typography.titleMedium)
                    bookmarks.filter { it.edition == edition }.forEach { saved ->
                        TextButton(onClick = { openPassage(saved.passage) }) { Text(saved.label) }
                    }
                    Text("Historial local", style = MaterialTheme.typography.titleMedium)
                    history.filter { it.edition == edition }.forEach { saved ->
                        TextButton(onClick = { openPassage(saved.passage) }) { Text(saved.label) }
                    }
                    if (history.isNotEmpty()) TextButton(onClick = { history = library.clearHistory() }) { Text("Borrar historial") }
                }
                3 -> FixedCalendarView(day, today, dayData.value?.takeIf { it.date == day }?.color, onSelect = { day = it; tab = 0 }, onToday = { today = LocalDate.now(liturgiaZone); day = today; tab = 0 })
                else -> {
                    OutlinedTextField(query, { query = it }, label = { Text("Palabra o frase") },
                        modifier = Modifier.fillMaxWidth(), singleLine = true)
                    Choice("Modo", mode, listOf("phrase" to "Frase", "words" to "Palabras", "wildcard" to "Comodín")) { mode = it }
                    if (mode == "words") Choice("Operador", operator, listOf("AND" to "Todas", "OR" to "Alguna", "NOT" to "Excluir")) { operator = it }
                    Choice("Buscar en", scope, listOf("all" to "Toda la Biblia", "OT" to "Antiguo Testamento",
                        "NT" to "Nuevo Testamento", "DEU" to "Deuterocanónicos", "book" to "Libro")) { scope = it }
                    if (edition == DEFAULT_EDITION && (scope == "DEU" || scope == "all"))
                        ModuleNotice("La búsqueda usa los libros instalados; los deuterocanónicos no instalados se consultan en línea desde Biblia.")
                    if (scope == "book") Choice("Libro", searchBook.ifBlank { "Seleccionar" },
                        books.value.orEmpty().map { it.id to it.name }) { searchBook = it }
                    val search = SearchRequest(query.trim(), mode, operator,
                        testament = scope.takeIf { it in setOf("OT", "NT", "DEU") }, bookId = searchBook.takeIf { scope == "book" && it.isNotBlank() })
                    Button(enabled = search.valid() && (scope != "book" || searchBook.isNotBlank()),
                        onClick = { searchRequest = SearchPageRequest(search) }) { Text("Buscar") }
                    searchRequest?.let { Text("Resultados: " + it.query.query) }
                    ResultPage(searchData, searchRequest?.offset ?: 0, pageSize = 25,
                        onPage = { searchRequest = searchRequest?.copy(offset = it) },
                        onVerse = { openPassage(Passage(it.bookId, it.chapter, it.number, it.number)) }, onDhh = openDhh)
                }
            }
        }
    }
}

private fun liturgicalColor(value: String?): Color? = when (value?.lowercase(Locale.ROOT)) {
    "green" -> Color(0xFF47804A)
    "red" -> Color(0xFFC33C42)
    "white" -> Color(0xFFE3D9BE)
    "purple", "violet" -> Color(0xFF7852A2)
    "rose", "pink" -> Color(0xFFD97F9D)
    "black" -> Color(0xFF555555)
    else -> null
}

private fun liturgicalColorName(value: String?): String = when (value?.lowercase(Locale.ROOT)) {
    "green" -> "verde"
    "red" -> "rojo"
    "white" -> "blanco"
    "purple", "violet" -> "morado"
    "rose", "pink" -> "rosa"
    "black" -> "negro"
    else -> ""
}

internal fun parseRange(value: String): IntRange? {
    val match = Regex("""(\d{1,3})(?:-(\d{1,3}))?""").matchEntire(value.trim()) ?: return null
    val first = match.groupValues[1].toInt()
    val last = match.groupValues[2].ifBlank { match.groupValues[1] }.toInt()
    return if (first in 1..200 && last in first..200) first..last else null
}

@Composable
private fun Choice(label: String, selected: String, items: List<Pair<String, String>>, onSelect: (String) -> Unit) {
    var expanded by remember { mutableStateOf(false) }
    Column {
        Text(label, style = MaterialTheme.typography.labelMedium)
        Box {
            OutlinedButton(onClick = { expanded = true }, enabled = items.isNotEmpty()) { Text(selected) }
            DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
                items.forEach { (id, name) ->
                    DropdownMenuItem(text = { Text(name) }, onClick = { expanded = false; onSelect(id) })
                }
            }
        }
    }
}

@Composable
private fun ResultPage(state: Load<VersePage>, offset: Int, pageSize: Int, onPage: (Int) -> Unit, onVerse: ((Verse) -> Unit)? = null, enlarged: Boolean = false, onDhh: ((String) -> Unit)? = null) {
    ModuleLoading(state.loading)
    ModuleNotice(if (state.error) "Consulta no disponible." else null, state.error)
    state.value?.let { result ->
        Text("${result.total} versículos · ${result.translationId}")
        if (result.total == 0) ModuleNotice("Sin resultados en esta edición instalada.")
        else if (result.items.isEmpty()) ModuleNotice("No hay referencias en esta página.")
        val showText = mayDisplayText(result.translationId, result.textAvailable)
        if (!showText && result.total > 0) ModuleNotice(
            if (result.translationId == DEFAULT_EDITION) "Coincidencias con referencia; lee el texto en DHH en línea."
            else "Texto no disponible para consulta remota.")
        result.items.forEach { verse ->
            ElevatedCard(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(12.dp)) {
                    Text(verse.reference, style = MaterialTheme.typography.labelMedium)
                    if (showText) verse.text?.let { Text(it, style = if (enlarged) MaterialTheme.typography.headlineSmall else MaterialTheme.typography.bodyLarge) }
                    if (onVerse != null) TextButton(onClick = { onVerse(verse) }) { Text("Abrir") }
                    if (result.translationId == DEFAULT_EDITION && onDhh != null) {
                        dhhUrl(listOf(DhhPassage(verse.bookId, verse.chapter, verse.number)))?.let { url ->
                            TextButton(onClick = { onDhh(url) }) { Text("Leer en DHH") }
                        }
                    }
                }
            }
        }
        ModuleActions {
            OutlinedButton(enabled = offset > 0, onClick = { onPage((offset - pageSize).coerceAtLeast(0)) }) { Text("Anterior") }
            OutlinedButton(enabled = result.nextOffset != null, onClick = { result.nextOffset?.let(onPage) }) { Text("Más") }
        }
    }
}
