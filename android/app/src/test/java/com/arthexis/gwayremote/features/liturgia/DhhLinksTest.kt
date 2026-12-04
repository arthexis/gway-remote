package com.arthexis.gwayremote.features.liturgia

import java.net.URLDecoder
import java.time.LocalDate
import org.junit.Assert.*
import org.junit.Test

class DhhLinksTest {
    @Test fun combinedLinkPreservesOrderAndCrossChapterRange() {
        val url = dhhUrl(listOf(
            DhhPassage("REV", 20, 1, 20, 4),
            DhhPassage("REV", 20, 11, 21, 2),
            DhhPassage("PSA", 84, 2, 84, 5),
            DhhPassage("PSA", 84, 7),
            DhhPassage("LUK", 21, 29, 21, 33)))
        assertEquals("https://www.biblegateway.com/passage/?search=Apocalipsis 20:1-4, Apocalipsis 20:11-21:2, Salmos 84:2-5, Salmos 84:7, Lucas 21:29-33&version=DHH",
            URLDecoder.decode(url!!, "UTF-8"))
    }

    @Test fun compactDisplayPreservesDiscontinuousRanges() {
        val reading = Reading("psalm", "Salmo", "Ps 95:1-2, 6-7ab", "unverified", emptyList(),
            dhhPassages = listOf(DhhPassage("PSA",95,1,95,2), DhhPassage("PSA",95,6,95,7)))
        assertEquals("Salmos 95:1-2, 6-7", dailyDisplayReference(reading))
        assertEquals("Ps 95:1-2, 6-7ab", dailyDisplayReference(reading.copy(dhhPassages = emptyList())))
        assertEquals("Apocalipsis 20:11-21:2, Apocalipsis 21:4", dailyDisplayReference(
            reading.copy(dhhPassages = listOf(DhhPassage("REV",20,11,21,2), DhhPassage("REV",21,4)))))
    }

    @Test fun malformedRangesNeverOpenAnUnrelatedUrl() {
        assertNull(dhhUrl(listOf(DhhPassage("https://evil.example", 1, 1))))
        assertNull(dhhUrl(listOf(DhhPassage("GEN", 0, 1))))
        assertNull(dhhUrl(listOf(DhhPassage("GEN", 1, 9, 1, 2))))
        assertNull(dhhUrl(listOf(DhhPassage("GEN", 1, null, 1, 2))))
        assertNull(dhhUrl(listOf(DhhPassage("DAG", 13, 1))))
    }

    @Test fun deuterocanonicalsAreExplicitExternalCatalog() {
        assertEquals(setOf("TOB", "JDT", "WIS", "SIR", "BAR", "1MA", "2MA"), dhhOnlineBooks.map { it.id }.toSet())
        for (book in dhhOnlineBooks) {
            assertNotNull(dhhUrl(listOf(Passage(book.id, book.chapters.last()).asDhhPassage())))
        }
        assertTrue(dhhUrl(listOf(DhhPassage("SIR", 3, 1)))!!.contains("version=DHH"))
        assertFalse(mayDisplayText(DEFAULT_EDITION, true))
    }

    @Test fun completeSelectedFormRequiredEvenIfLocalTextIsMissing() {
        val reading = { role: String, bid: String -> Reading(role, role, "citation", "passage_unavailable",
            emptyList(), dhhPassages = listOf(DhhPassage(bid, 1, 1))) }
        val day = DayReadings(LocalDate.of(2026, 11, 27), null, "ordinary", "partial", "partial",
            listOf(reading("first", "TOB"), reading("psalm", "PSA"), reading("gospel", "LUK")), emptyList())
        assertNotNull(allDailyDhhUrl(day))
        assertNull(allDailyDhhUrl(day.copy(readings = day.readings.dropLast(1))))
        assertNull(allDailyDhhUrl(day.copy(readings = day.readings + reading("second", "unknown"))))
        assertNull(allDailyDhhUrl(day.copy(status = "stale")))
        assertNull(allDailyDhhUrl(day.copy(selectedForm = null)))
    }

    @Test fun partialDailyLinkOmitsWholeUnverifiedReadingsAndNamesMissingRoles() {
        val first = Reading("first", "Primera", "Provider citation", "reference_only", emptyList(),
            dhhPassages = listOf(DhhPassage("GEN", 1, 1)))
        val brokenPsalm = Reading("psalm", "Salmo", "Do not use this citation", "unverified", emptyList(),
            dhhPassages = listOf(DhhPassage("PSA", 95, 1), DhhPassage("DAG", 1, 1)))
        val day = DayReadings(LocalDate.of(2026, 11, 27), null, "ordinary", "partial", "partial",
            listOf(first, brokenPsalm), emptyList())
        val link = dailyDhhLink(day)!!
        assertEquals(listOf("Evangelio", "Salmo responsorial"), link.omitted)
        assertEquals("https://www.biblegateway.com/passage/?search=Génesis 1:1&version=DHH",
            java.net.URLDecoder.decode(link.url, "UTF-8"))
        assertNull(dailyDhhLink(day.copy(readings = listOf(brokenPsalm))))
        val unsafeStatuses = listOf("stale", "calendar_only", "cache_unavailable", "form_unavailable")
        for (status in unsafeStatuses) assertNull(dailyDhhLink(day.copy(status = status)))
        assertNull(dailyDhhLink(day.copy(selectedForm = null)))
    }
}
