package com.arthexis.gwayremote

import android.os.Build
import androidx.compose.material3.MaterialTheme
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.test.platform.app.InstrumentationRegistry
import com.arthexis.gwayremote.features.liturgia.*
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.After
import org.junit.Rule
import org.junit.Test
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import java.util.Locale
import java.util.concurrent.CopyOnWriteArrayList

/** Hosted emulator only, fixed fake transport. No live Bible, account or network access. */
class AndroidRcLiturgiaContractTest {
    @get:Rule val rule = createComposeRule()
    private var isolated = false
    private val prefsName = "rc_liturgia_fixture_" + java.util.UUID.randomUUID()
    private lateinit var library: LiturgiaLocalLibrary
    private val restricted = "FIXTURE RESTRICTED TEXT"
    private val permitted = "FIXTURE PERMITTED TEXT"
    private val context get() = InstrumentationRegistry.getInstrumentation().targetContext

    @Before fun requireEmulator() {
        assumeTrue("Fixture suite requires an emulator", Build.HARDWARE in setOf("ranchu", "goldfish"))
        isolated = true
        library = LiturgiaLocalLibrary(context.getSharedPreferences(prefsName, 0))
    }

    @After fun clearFixtureState() {
        if (isolated) context.deleteSharedPreferences(prefsName)
    }

    private inner class Fixture(private val complete: Boolean = true,
        private val linkable: Boolean = true, private val dayStatus: String = "partial") : LiturgiaSource {
        val dailyEditions = CopyOnWriteArrayList<String>()
        val days = CopyOnWriteArrayList<Pair<LocalDate, String>>()
        val searches = CopyOnWriteArrayList<Int>()
        val reads = CopyOnWriteArrayList<Pair<String, Passage>>()
        override suspend fun analytics(edition: String) = BibleStats(1, 2)
        override suspend fun translations() = listOf(
            Edition("spanishdhh", "Fixture DHH", true), Edition("sblm", "Fixture permitted", true))
        override suspend fun books(edition: String) = listOf(BibleBook("GEN", "Fixture Genesis", "OT", listOf(1, 2)))
        override suspend fun readings(day: LocalDate, form: String, edition: String): DayReadings {
            days.add(day to form)
            dailyEditions.add(edition)
            return DayReadings(day, "Fixture celebration", if (form == "auto") "ordinary" else form, "partial", dayStatus,
                listOf(Reading("first", "Fixture reading", "GEN 1:1", "text_available",
                    listOf(Passage("GEN", 1, 1, 1)), verses = listOf(Verse("GEN", 1, 1, restricted)),
                    dhhPassages = if (linkable) listOf(DhhPassage("GEN", 1, 1)) else emptyList()),
                    Reading("psalm", "Fixture psalm", "PSA 95:1-2, 6-7", "unverified", emptyList(), note = "Local range unavailable",
                        dhhPassages = if (complete && linkable) listOf(DhhPassage("PSA", 95, 1, 95, 2), DhhPassage("PSA", 95, 6, 95, 7)) else emptyList()),
                    Reading("gospel", "Fixture gospel", "LUK 21:34-36", "reference_only", emptyList(),
                        dhhPassages = if (linkable) listOf(DhhPassage("LUK", 21, 34, 21, 36)) else emptyList())),
                listOf("Fixture source"))
        }
        override suspend fun verse(passage: Passage, edition: String, offset: Int): VersePage {
            reads.add(edition to passage)
            return VersePage(edition, true, listOf(Verse(passage.bookId, passage.chapter,
                passage.first ?: 1, if (edition == "spanishdhh") restricted else permitted)), 1, null)
        }
        override suspend fun search(request: SearchRequest, edition: String, offset: Int): VersePage {
            searches.add(offset)
            if (request.query == "offline") error("FIXTURE PRIVATE ERROR")
            return VersePage(edition, true, listOf(Verse("GEN", 1, if (offset == 0) 1 else 26,
                restricted)), 26, if (offset == 0) 25 else null)
        }
    }

    private fun click(label: String) {
        rule.onNodeWithText(label).performScrollTo().performClick()
    }

    private fun assertSelectedDate(day: LocalDate, today: Boolean) {
        val dateLabel = day.format(DateTimeFormatter.ofPattern("EEEE d MMMM yyyy", Locale("es", "MX")))
        val expected = if (today) "$dateLabel (hoy)" else dateLabel
        rule.onNode(hasContentDescription("Volver a hoy") and hasText(expected) and
            hasText(FixedDate.from(day).label(), substring = true)).assertExists()
    }

    @Test fun datesShareTheSpaceBetweenArrowsAndReadingsAreInset() {
        val source = Fixture()
        rule.setContent { MaterialTheme { LiturgiaPanel(source, library) } }
        val day = source.days.first().first
        val gregorian = rule.onNodeWithText("(hoy)", substring = true, useUnmergedTree = true)
            .fetchSemanticsNode().boundsInRoot
        val fixed = rule.onNodeWithText(FixedDate.from(day).label(), substring = true, useUnmergedTree = true)
            .fetchSemanticsNode().boundsInRoot
        val left = rule.onNodeWithContentDescription("Día anterior").fetchSemanticsNode().boundsInRoot
        val right = rule.onNodeWithContentDescription("Día siguiente").fetchSemanticsNode().boundsInRoot
        val middle = (left.right + right.left) / 2f
        assertTrue(fixed.top >= gregorian.bottom)
        for (date in listOf(gregorian, fixed)) {
            assertEquals(middle, date.center.x, 2f)
            assertTrue(date.left >= left.right && date.right <= right.left)
        }
        val start = rule.onNodeWithTag("rc-liturgia-today").fetchSemanticsNode().positionInRoot.x
        for (label in listOf("Fixture reading", "Salmo responsorial", "Fixture gospel",
            "Génesis 1:1", "Salmos 95:1-2, 6-7", "Lucas 21:34-36")) {
            assertTrue(rule.onNodeWithText(label).fetchSemanticsNode().positionInRoot.x > start)
        }
    }

    @Test fun calendarNavigationAndTrackerKeepReadingSelection() {
        val source = Fixture()
        rule.setContent { MaterialTheme { LiturgiaPanel(source, library) } }
        rule.onNodeWithContentDescription("Año Largo", substring = true).performScrollTo().performClick()
        rule.onNodeWithText("Año Largo: convención de seis fases").assertExists()
        rule.onNodeWithText("Cerrar").performClick()
        click("Calendario")
        rule.onNodeWithText("Calendario fijo internacional (IFC)").assertExists()
        val count = source.days.size
        rule.onNodeWithContentDescription("Mes siguiente").performScrollTo().performClick()
        rule.waitForIdle()
        assertEquals(count, source.days.size)
        rule.onAllNodes(hasContentDescription("1 ", substring = true) and hasText("1"))[0].performScrollTo().performClick()
        rule.onNodeWithText("Fixture celebration").assertExists()
        rule.onNodeWithContentDescription("Volver a hoy").performScrollTo().performClick()
    }

    @Test fun leapAndYearDaysAreSelectable() {
        var selected: LocalDate? = null
        rule.setContent { MaterialTheme {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                FixedCalendarView(LocalDate.of(2024, 6, 16), LocalDate.of(2024, 1, 1), null, { selected = it }, {})
            }
        } }
        rule.onNodeWithText("Día bisiesto (fuera de semana)").performScrollTo().performClick()
        assertEquals(LocalDate.of(2024, 6, 17), selected)
        rule.onNodeWithText("Junio 2024").performScrollTo().performClick()
        rule.onNodeWithText("Diciembre").performClick()
        rule.onNodeWithText("Día del año (fuera de semana)").performScrollTo().performClick()
        assertEquals(LocalDate.of(2024, 12, 31), selected)
    }

    @Test fun dailyButtonIncludesSamuelCanticleAndGospelWhenOnlyGospelIsMapped() {
        val source = object : LiturgiaSource by Fixture() {
            override suspend fun readings(day: LocalDate, form: String, edition: String) =
                DayReadings(day, "Adviento", "ordinary", "partial", "partial", listOf(
                    Reading("first", "Primera lectura", "1 Samuel 1:24-28", "unverified", emptyList()),
                    Reading("psalm", "Cántico", "1 Samuel 2:1, 4-5, 6-7, 8abcd", "unverified", emptyList()),
                    Reading("gospel", "Evangelio", "Luke 1:46-56", "reference_only", emptyList(),
                        dhhPassages = listOf(DhhPassage("LUK", 1, 46, 1, 56)))
                ), emptyList())
        }
        val opened = CopyOnWriteArrayList<String>()
        rule.setContent { MaterialTheme { LiturgiaPanel(source, library, { url -> opened.add(url) }) } }
        rule.onNodeWithTag("rc-liturgia-dhh-complete").assertIsEnabled()
        rule.onNodeWithTag("rc-liturgia-dhh-omitted").assertDoesNotExist()
        click("Leer en DHH")
        assertEquals("https://www.biblegateway.com/passage/?search=1 Samuel 1:24-28, 1 Samuel 2:1, " +
            "1 Samuel 2:4-5, 1 Samuel 2:6-7, 1 Samuel 2:8, Lucas 1:46-56&version=DHH",
            java.net.URLDecoder.decode(opened.single(), "UTF-8"))
    }

    @Test fun dayFormAndRightsBoundary() {
        val source = Fixture()
        val opened = CopyOnWriteArrayList<String>()
        rule.setContent { MaterialTheme { LiturgiaPanel(source, library, { url -> opened.add(url) }) } }
        rule.onNodeWithText("Fixture celebration").assertExists()
        rule.onNodeWithText("Cobertura: partial").assertDoesNotExist()
        rule.onNodeWithText(restricted, substring = true).assertDoesNotExist()
        rule.onNodeWithText("Fixture reading").assertExists()
        rule.onNodeWithText("Salmo responsorial").assertExists()
        rule.onNodeWithText("Local range unavailable").assertDoesNotExist()
        rule.onNodeWithText("Fixture gospel").assertExists()
        rule.onAllNodesWithText("Leer en DHH").assertCountEquals(1)
        rule.onNodeWithTag("rc-liturgia-dhh-complete").assertIsEnabled()
        rule.onNodeWithTag("rc-liturgia-dhh-omitted").assertDoesNotExist()
        rule.onNodeWithText("Consultar GEN 1:1").assertDoesNotExist()
        rule.onNodeWithText("Salmos 95:1-2, 6-7").assertExists()
        click("Leer en DHH")
        assertEquals(1, opened.size)
        assertEquals("https://www.biblegateway.com/passage/?search=Génesis 1:1, Salmos 95:1-2, Salmos 95:6-7, Lucas 21:34-36&version=DHH",
            java.net.URLDecoder.decode(opened.single(), "UTF-8"))
        assertTrue(source.reads.isEmpty())
        assertTrue(source.dailyEditions.all { it == DEFAULT_EDITION })
        val first = source.days.first().first
        click("›")
        rule.waitUntil(5000) { source.days.any { it.first == first.plusDays(1) } }
        assertSelectedDate(first.plusDays(1), today = false)
        click("Automática")
        rule.onNodeWithText("Propia").performClick()
        rule.waitUntil(5000) { source.days.any { it == (first.plusDays(1) to "proper") } }
        rule.onNodeWithText(restricted, substring = true).assertDoesNotExist()
    }

    @Test fun pullRefreshKeepsSelectedDateAndTodayLabelTracksNavigation() {
        val source = Fixture()
        rule.setContent { MaterialTheme { LiturgiaPanel(source, library) } }
        val today = source.days.first().first
        assertSelectedDate(today, today = true)
        rule.onNodeWithContentDescription("Actualizar").assertDoesNotExist()
        rule.onNodeWithContentDescription("Día anterior").performClick()
        val previous = today.minusDays(1)
        rule.waitUntil(5000) { source.days.lastOrNull() == (previous to "auto") }
        assertSelectedDate(previous, today = false)
        val before = source.days.size
        rule.onNodeWithTag("liturgia-refresh").performTouchInput { swipeDown() }
        rule.waitUntil(5000) { source.days.size > before && source.days.last() == (previous to "auto") }
        assertSelectedDate(previous, today = false)
        rule.onNodeWithContentDescription("Volver a hoy").performClick()
        assertSelectedDate(today, today = true)
    }

    @Test fun incompleteDailyReferencesLinkOnlyVerifiedReadingsAndNameOmissions() {
        val source = Fixture(complete = false)
        val opened = CopyOnWriteArrayList<String>()
        rule.setContent { MaterialTheme { LiturgiaPanel(source, library, { url -> opened.add(url) }) } }
        rule.onNodeWithText("Salmo responsorial").assertExists()
        rule.onNodeWithText("Local range unavailable").assertDoesNotExist()
        rule.onNodeWithContentDescription("Información litúrgica").performScrollTo().performClick()
        rule.onNodeWithText("Local range unavailable").assertExists()
        rule.onNodeWithText("Cerrar").performClick()
        rule.onNodeWithTag("rc-liturgia-dhh-omitted").assertTextEquals(
            "Se omiten lecturas sin referencias DHH verificadas: Salmo responsorial.")
        rule.onNodeWithTag("rc-liturgia-dhh-partial").assertIsEnabled()
        rule.onNodeWithText("Consultar GEN 1:1").assertDoesNotExist()
        click("Leer en DHH")
        assertEquals("https://www.biblegateway.com/passage/?search=Génesis 1:1, Lucas 21:34-36&version=DHH",
            java.net.URLDecoder.decode(opened.single(), "UTF-8"))
        assertTrue(source.reads.isEmpty())
    }

    @Test fun withoutVerifiedReadingsTheDhhButtonIsVisibleButCannotOpen() {
        val opened = CopyOnWriteArrayList<String>()
        val source = Fixture(linkable = false)
        rule.setContent { MaterialTheme { LiturgiaPanel(source, library, { opened.add(it) }) } }
        rule.onNodeWithText("Leer en DHH").assertExists()
        rule.onNodeWithTag("rc-liturgia-dhh-disabled").assertIsNotEnabled()
        rule.onNodeWithTag("rc-liturgia-dhh-unavailable").assertTextEquals(
            "No hay referencias DHH verificadas para abrir.")
        rule.onNodeWithText("Leer en DHH").performScrollTo().performTouchInput { click() }
        assertTrue(opened.isEmpty())
    }

    @Test fun staleReadingsDoNotEnableTheDhhButton() {
        val opened = CopyOnWriteArrayList<String>()
        val source = Fixture(dayStatus = "stale")
        rule.setContent { MaterialTheme { LiturgiaPanel(source, library, { opened.add(it) }) } }
        rule.onNodeWithText("Leer en DHH").assertExists()
        rule.onNodeWithTag("rc-liturgia-dhh-disabled").assertIsNotEnabled()
        rule.onNodeWithTag("rc-liturgia-dhh-unavailable").assertTextEquals(
            "Las referencias están desactualizadas. Actualiza para consultar.")
        rule.onNodeWithText("Leer en DHH").performScrollTo().performTouchInput { click() }
        assertTrue(opened.isEmpty())
    }

    @Test fun daySelectionAndAccessibleDateControlsSurviveRestoration() {
        val source = Fixture()
        val restoration = StateRestorationTester(rule)
        restoration.setContent { MaterialTheme { LiturgiaPanel(source, library) } }
        rule.onNodeWithContentDescription("Día anterior").assertExists()
        rule.onNodeWithContentDescription("Volver a hoy").assertExists()
        val day = source.days.first().first.plusDays(1)
        rule.onNodeWithContentDescription("Día siguiente").performScrollTo().performClick()
        click("Automática")
        rule.onNodeWithText("Propia").performClick()
        rule.waitUntil(5000) { source.days.contains(day to "proper") }
        val before = source.days.size
        restoration.emulateSavedInstanceStateRestore()
        rule.waitUntil(5000) { source.days.size > before && source.days.last() == (day to "proper") }
        assertSelectedDate(day, today = false)
        rule.onNodeWithText("Propia").assertExists()
        rule.onNodeWithText(restricted, substring = true).assertDoesNotExist()
    }

    @Test fun submittedSearchAndPageSurviveRestoration() {
        val source = Fixture()
        val restoration = StateRestorationTester(rule)
        restoration.setContent { MaterialTheme { LiturgiaPanel(source, library) } }
        click("Buscar")
        rule.onNodeWithText("Palabra o frase").performScrollTo().performTextInput("amor")
        rule.onAllNodesWithText("Buscar")[1].performScrollTo().performClick()
        click("Más")
        rule.waitUntil(5000) { source.searches.contains(25) }
        val before = source.searches.size
        restoration.emulateSavedInstanceStateRestore()
        rule.waitUntil(5000) { source.searches.size > before && source.searches.last() == 25 }
        rule.onNodeWithText("Resultados: amor").assertExists()
        rule.onNodeWithText("GEN 1:26").assertExists()
        rule.onNodeWithText(restricted, substring = true).assertDoesNotExist()
    }

    @Test fun readerComparisonBookmarkAndHistory() {
        val source = Fixture()
        val opened = CopyOnWriteArrayList<String>()
        rule.setContent { MaterialTheme { LiturgiaPanel(source, library, { url -> opened.add(url) }) } }
        click("Biblia")
        click("Seleccionar")
        rule.onNodeWithText("Fixture Genesis").performClick()
        click("Leer pasaje en DHH")
        assertTrue(java.net.URLDecoder.decode(opened.single(), "UTF-8").contains("Génesis 1&version=DHH"))
        click("Consultar")
        rule.onNodeWithText("GEN 1:1").assertExists()
        rule.onNodeWithText(restricted, substring = true).assertDoesNotExist()
        click("Sin comparación")
        rule.onNodeWithText("Fixture permitted").performClick()
        rule.onNodeWithText(permitted).assertExists()
        rule.onNodeWithText(restricted, substring = true).assertDoesNotExist()
        assertTrue(source.reads.any { it.first == "sblm" })
        click("Guardar")
        rule.onNodeWithText("Quitar marcador").assertExists()
        rule.runOnIdle {
            assertEquals(listOf(SavedPassage("spanishdhh", Passage("GEN", 1))), library.bookmarks())
            assertTrue(library.history().contains(SavedPassage("spanishdhh", Passage("GEN", 1))))
        }
        click("Quitar marcador")
        rule.onNodeWithText("Guardar").assertExists()
        click("Lectura ampliada")
        rule.onNodeWithText("Tamaño normal").assertExists()
        click("Borrar historial")
        rule.runOnIdle {
            assertTrue(library.bookmarks().isEmpty())
            assertTrue(library.history().isEmpty())
        }
    }

    @Test fun searchPaginationAndSanitizedError() {
        val source = Fixture()
        val opened = CopyOnWriteArrayList<String>()
        rule.setContent { MaterialTheme { LiturgiaPanel(source, library, { url -> opened.add(url) }) } }
        click("Buscar")
        rule.onAllNodesWithText("Buscar")[1].assertIsNotEnabled()
        rule.onNodeWithText("Palabra o frase").performScrollTo().performTextInput("amor")
        rule.onAllNodesWithText("Buscar")[1].performScrollTo().performClick()
        rule.onNodeWithText("GEN 1:1").assertExists()
        rule.onNodeWithText(restricted, substring = true).assertDoesNotExist()
        click("Leer en DHH")
        assertTrue(java.net.URLDecoder.decode(opened.single(), "UTF-8").contains("Génesis 1:1&version=DHH"))
        rule.onNodeWithText("Sin resultados en esta edición instalada.").assertDoesNotExist()
        click("Más")
        rule.waitUntil(5000) { source.searches.contains(25) }
        rule.onNodeWithText("GEN 1:26").assertExists()
        rule.onNodeWithText("GEN 1:1").assertDoesNotExist()
        rule.onNodeWithText("Palabra o frase").performScrollTo().performTextReplacement("offline")
        rule.onAllNodesWithText("Buscar")[1].performScrollTo().performClick()
        rule.onNodeWithText("Consulta no disponible.").assertExists()
        rule.onNodeWithText("FIXTURE PRIVATE ERROR", substring = true).assertDoesNotExist()
        rule.onNodeWithText("GEN 1:26").assertDoesNotExist()
        assertEquals(listOf(0, 25, 0), source.searches.toList())
    }
}
