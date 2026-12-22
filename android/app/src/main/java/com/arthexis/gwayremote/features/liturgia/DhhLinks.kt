package com.arthexis.gwayremote.features.liturgia

import java.net.URLEncoder

/** Typed references only. Never open a provider-supplied URL or fetch licensed text. */
internal data class DhhPassage(val bookId: String, val chapter: Int, val first: Int?,
    val endChapter: Int = chapter, val last: Int? = first)

private val dhhNames = mapOf(
    "GEN" to "Génesis", "EXO" to "Éxodo", "LEV" to "Levítico", "NUM" to "Números",
    "DEU" to "Deuteronomio", "JOS" to "Josué", "JDG" to "Jueces", "RUT" to "Rut",
    "1SA" to "1 Samuel", "2SA" to "2 Samuel", "1KI" to "1 Reyes", "2KI" to "2 Reyes",
    "1CH" to "1 Crónicas", "2CH" to "2 Crónicas", "EZR" to "Esdras", "NEH" to "Nehemías",
    "EST" to "Ester", "JOB" to "Job", "PSA" to "Salmos", "PRO" to "Proverbios",
    "ECC" to "Eclesiastés", "SNG" to "Cantares", "ISA" to "Isaías", "JER" to "Jeremías",
    "LAM" to "Lamentaciones", "EZK" to "Ezequiel", "DAN" to "Daniel", "HOS" to "Oseas",
    "JOL" to "Joel", "AMO" to "Amós", "OBA" to "Abdías", "JON" to "Jonás",
    "MIC" to "Miqueas", "NAH" to "Nahúm", "HAB" to "Habacuc", "ZEP" to "Sofonías",
    "HAG" to "Hageo", "ZEC" to "Zacarías", "MAL" to "Malaquías", "MAT" to "Mateo",
    "MRK" to "Marcos", "LUK" to "Lucas", "JHN" to "Juan", "ACT" to "Hechos",
    "ROM" to "Romanos", "1CO" to "1 Corintios", "2CO" to "2 Corintios", "GAL" to "Gálatas",
    "EPH" to "Efesios", "PHP" to "Filipenses", "COL" to "Colosenses", "1TH" to "1 Tesalonicenses",
    "2TH" to "2 Tesalonicenses", "1TI" to "1 Timoteo", "2TI" to "2 Timoteo", "TIT" to "Tito",
    "PHM" to "Filemón", "HEB" to "Hebreos", "JAS" to "Santiago", "1PE" to "1 Pedro",
    "2PE" to "2 Pedro", "1JN" to "1 Juan", "2JN" to "2 Juan", "3JN" to "3 Juan",
    "JUD" to "Judas", "REV" to "Apocalipsis",
    "TOB" to "Tobit", "JDT" to "Judit", "WIS" to "Sabiduría", "SIR" to "Eclesiástico",
    "BAR" to "Baruc", "1MA" to "1 Macabeos", "2MA" to "2 Macabeos"
)

// Independent external catalog, not represented as locally installed text.
internal val dhhOnlineBooks = listOf("TOB" to 14, "JDT" to 16, "WIS" to 19, "SIR" to 51,
    "BAR" to 6, "1MA" to 16, "2MA" to 15).map { (id, count) ->
    BibleBook(id, dhhNames.getValue(id), "DEU", (1..count).toList())
}

internal fun Passage.asDhhPassage() = DhhPassage(bookId, chapter, first, chapter, last ?: first)

private fun formatDhh(p: DhhPassage): String? {
    val name = dhhNames[p.bookId] ?: return null
    if (p.chapter !in 1..150 || p.endChapter !in p.chapter..150 ||
        p.endChapter - p.chapter > 3) return null
    val first = p.first
    val last = p.last
    if (first == null && last == null && p.endChapter == p.chapter) return "$name ${p.chapter}"
    if (first == null || last == null || first !in 1..200 || last !in 1..200 ||
        (p.endChapter == p.chapter && last < first)) return null
    val tail = when {
        p.endChapter != p.chapter -> "-${p.endChapter}:$last"
        last != first -> "-$last"
        else -> ""
    }
    return "$name ${p.chapter}:$first$tail"
}

/** Display only validated ranges, without changing the citation used for the URL.
 * The source citation remains available when no complete mapping exists.
 */
internal fun dailyDisplayReference(reading: Reading): String {
    val passages = reading.dhhPassages
    if (passages.isEmpty() || passages.any { formatDhh(it) == null })
        return reading.citation ?: "Referencia no disponible"
    return passages.mapIndexed { index, p ->
        val full = formatDhh(p)!!
        val previous = passages.getOrNull(index - 1)
        if (previous != null && previous.bookId == p.bookId && previous.chapter == p.chapter &&
            previous.endChapter == p.chapter && p.endChapter == p.chapter && p.first != null)
            full.substringAfter(':')
        else full
    }.joinToString(", ")
}

internal fun dhhUrl(passages: List<DhhPassage>): String? {
    if (passages.isEmpty() || passages.size > 40) return null
    val references = passages.map { formatDhh(it) ?: return null }.distinct()
    val query = URLEncoder.encode(references.joinToString(", "), "UTF-8")
    return "https://www.biblegateway.com/passage/?search=$query&version=DHH"
}

private val requiredDailyRoles = linkedMapOf(
    "first" to "Primera lectura",
    "psalm" to "Salmo responsorial",
    "gospel" to "Evangelio",
)

private fun dailyDhhAllowed(day: DayReadings): Boolean =
    day.status !in setOf("stale", "calendar_only", "cache_unavailable", "form_unavailable") &&
        day.selectedForm in setOf("ordinary", "proper")

// The calendar can supply an explicit citation but no typed DHH mapping,
// particularly for numbered books and canticles outside the Psalter.
// Only accept whole, single-chapter citations with known book names.
// Do not infer psalm numbering, alternatives or translations from free text.
private val citationBooks = mapOf(
    "1 Samuel" to ("1SA" to 31), "2 Samuel" to ("2SA" to 24),
    "1 Kings" to ("1KI" to 22), "2 Kings" to ("2KI" to 25),
    "1 Chronicles" to ("1CH" to 29), "2 Chronicles" to ("2CH" to 36),
    "1 Corinthians" to ("1CO" to 16), "2 Corinthians" to ("2CO" to 13),
    "1 Thessalonians" to ("1TH" to 5), "2 Thessalonians" to ("2TH" to 3),
    "1 Timothy" to ("1TI" to 6), "2 Timothy" to ("2TI" to 4),
    "1 Peter" to ("1PE" to 5), "2 Peter" to ("2PE" to 3),
    "1 John" to ("1JN" to 5), "2 John" to ("2JN" to 1), "3 John" to ("3JN" to 1),
    "Exodus" to ("EXO" to 40), "Isaiah" to ("ISA" to 66), "Luke" to ("LUK" to 24)
)
private val citationHeader = Regex("""((?:[1-3] )?[A-Za-z]+) ([1-9][0-9]{0,2}):(.+)""")
// Bible Gateway opens the containing verse for lectionary fragments such as 8abcd.
private const val versePart = "([1-9][0-9]{0,2})(?:abcd|abc|bcd|ab|bc|cd|[a-d])?"
private val citationVerses = Regex("$versePart(?:[-–]$versePart)?")

private fun citationPassages(citation: String): List<DhhPassage> {
    if (citation.length > 512) return emptyList()
    val (name, chapter, verses) = citationHeader.matchEntire(citation.trim())?.destructured
        ?: return emptyList()
    val (id, chapters) = citationBooks[name] ?: return emptyList()
    if (chapter.toInt() > chapters) return emptyList()
    val parts = verses.split(',')
    if (parts.size > 40) return emptyList()
    return parts.map { part ->
        val (start, end) = citationVerses.matchEntire(part.trim())?.destructured ?: return emptyList()
        val ref = DhhPassage(id, chapter.toInt(), start.toInt(), last = end.ifEmpty { start }.toInt())
        if (formatDhh(ref) == null) return emptyList()
        ref
    }
}

internal fun Reading.linkPassages(): List<DhhPassage> {
    if (dhhPassages.isNotEmpty() || status != "unverified" || ranges.isNotEmpty() ||
        !dhhNote.isNullOrBlank()) return dhhPassages
    return citation?.let(::citationPassages).orEmpty()
}

internal fun allDailyDhhUrl(day: DayReadings): String? =
    dailyDhhLink(day)?.takeIf { it.omitted.isEmpty() }?.url

internal data class DailyDhhLink(val url: String, val omitted: List<String> = emptyList())

/** Never include a partial parse or discard an explicit provider mapping. */
internal fun dailyDhhLink(day: DayReadings): DailyDhhLink? {
    if (!dailyDhhAllowed(day)) return null

    val omitted = requiredDailyRoles.filterKeys { role ->
        day.readings.none { it.role == role }
    }.values.toMutableList()
    val passages = mutableListOf<DhhPassage>()
    for (reading in day.readings) {
        val refs = reading.linkPassages().distinct()
        val combined = (passages + refs).distinct()
        if (refs.isEmpty() || refs.any { formatDhh(it) == null } || combined.size > 40) {
            omitted.add(requiredDailyRoles[reading.role] ?: reading.label.ifBlank { "Otra lectura" })
        } else {
            passages.clear()
            passages.addAll(combined)
        }
    }
    val url = dhhUrl(passages) ?: return null
    return DailyDhhLink(url, omitted.distinct())
}
