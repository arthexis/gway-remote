package com.arthexis.gwayremote.features.liturgia

import org.junit.Assert.*
import org.junit.Test
import java.time.LocalDate
import java.time.ZoneId
import java.time.Instant

class FixedCalendarTest {
    @Test fun roundTripsAcrossYearsAndCenturyRules() {
        for (year in listOf(1900, 2000, 2100) + (2022..2028)) {
            var date = LocalDate.of(year, 1, 1)
            while (date.year == year) {
                assertEquals(date, FixedDate.from(date).toGregorian())
                assertEquals(date.dayOfWeek, FixedDate.from(date).toGregorian().dayOfWeek)
                date = date.plusDays(1)
            }
        }
    }
    @Test fun specialDaysAndSol() {
        assertEquals(LocalDate.of(2024, 6, 16), FixedDate(2024, 6, 28).toGregorian())
        assertEquals(LocalDate.of(2024, 6, 17), FixedDate(2024, special = FixedSpecial.LEAP_DAY).toGregorian())
        assertEquals(LocalDate.of(2024, 6, 18), FixedDate(2024, 7, 1).toGregorian())
        assertEquals(LocalDate.of(2026, 11, 30), FixedDate(2026, 12, 26).toGregorian())
        assertEquals(FixedSpecial.YEAR_DAY, FixedDate.from(LocalDate.of(2100, 12, 31)).special)
        listOf<() -> Unit>({ FixedDate(1900, special = FixedSpecial.LEAP_DAY) }, { FixedDate(2024, 14, 1) }, { FixedDate(2024, 1, 29) }, { FixedDate(2024, 1, 1, FixedSpecial.YEAR_DAY) }).forEach {
            try { it(); fail("invalid date accepted") } catch (_: IllegalArgumentException) { }
        }
    }
    @Test fun adventAndSixYearProgress() {
        assertEquals(LocalDate.parse("2022-11-27"), adventStart(2022))
        assertEquals(LocalDate.parse("2026-11-29"), adventStart(2026))
        assertEquals(LocalDate.parse("2028-12-03"), adventStart(2028))
        for (i in 0..5) {
            val start = adventStart(2022 + i)
            val tracker = longYear(start)
            assertEquals(i, tracker.phase)
            assertEquals(listOf("A", "B", "C", "A", "B", "C")[i], tracker.sundayCycle)
            assertEquals(if (i % 2 == 0) "I" else "II", tracker.representativeFerial)
            assertEquals(if (i == 0) 0L else java.time.temporal.ChronoUnit.DAYS.between(adventStart(2022), start), tracker.elapsedDays)
        }
        assertEquals(5, longYear(adventStart(2022).minusDays(1)).phase)
        assertEquals(0L, longYear(adventStart(2028)).elapsedDays)
        assertEquals(4, longYear(LocalDate.parse("2026-11-30")).phase)
        assertEquals(LocalDate.parse("2028-12-03"), longYear(LocalDate.parse("2026-11-30")).end)
    }
    @Test fun monterreyDateSelectionPreservesCivilDay() {
        val date = Instant.parse("2026-12-01T02:00:00Z").atZone(ZoneId.of("America/Monterrey")).toLocalDate()
        assertEquals(LocalDate.parse("2026-11-30"), FixedDate.from(date).toGregorian())
    }
}
