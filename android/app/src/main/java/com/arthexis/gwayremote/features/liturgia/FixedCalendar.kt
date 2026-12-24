package com.arthexis.gwayremote.features.liturgia

import java.time.DayOfWeek
import java.time.LocalDate
import java.time.temporal.ChronoUnit
import java.time.temporal.TemporalAdjusters

internal val fixedMonthNames = listOf("Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Sol", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre")
internal enum class FixedSpecial { LEAP_DAY, YEAR_DAY }
internal data class FixedDate(val year: Int, val month: Int? = null, val day: Int? = null, val special: FixedSpecial? = null) {
    init {
        require(if (special == null) month != null && month in 1..13 && day != null && day in 1..28
            else month == null && day == null && (special != FixedSpecial.LEAP_DAY || java.time.Year.isLeap(year.toLong())))
        LocalDate.of(year, 1, 1)
    }
    fun toGregorian(): LocalDate {
        val index = when (special) {
            FixedSpecial.YEAR_DAY -> if (java.time.Year.isLeap(year.toLong())) 365 else 364
            FixedSpecial.LEAP_DAY -> 168
            null -> (month!! - 1) * 28 + day!! - 1 + if (java.time.Year.isLeap(year.toLong()) && month > 6) 1 else 0
        }
        return LocalDate.of(year, 1, 1).plusDays(index.toLong())
    }
    fun label(): String = when (special) {
        FixedSpecial.LEAP_DAY -> "Día bisiesto $year"
        FixedSpecial.YEAR_DAY -> "Día del año $year"
        null -> "$day ${fixedMonthNames[month!! - 1]} $year"
    }
    companion object {
        fun from(date: LocalDate): FixedDate {
            val index = date.dayOfYear - 1
            val leap = date.isLeapYear
            if (index == if (leap) 365 else 364) return FixedDate(date.year, special = FixedSpecial.YEAR_DAY)
            if (leap && index == 168) return FixedDate(date.year, special = FixedSpecial.LEAP_DAY)
            val regular = index - if (leap && index > 168) 1 else 0
            return FixedDate(date.year, regular / 28 + 1, regular % 28 + 1)
        }
    }
}

internal fun adventStart(civilYear: Int): LocalDate = LocalDate.of(civilYear, 11, 27)
    .with(TemporalAdjusters.nextOrSame(DayOfWeek.SUNDAY))

internal data class LongYear(val startYear: Int, val phase: Int, val start: LocalDate, val end: LocalDate, val elapsedDays: Long, val totalDays: Long) {
    val sundayCycle: String get() = listOf("A", "B", "C", "A", "B", "C")[phase]
    val representativeFerial: String get() = if (phase % 2 == 0) "I" else "II"
}
internal fun longYear(date: LocalDate): LongYear {
    val liturgicalStartYear = if (date >= adventStart(date.year)) date.year else date.year - 1
    val offset = liturgicalStartYear - 2022
    val phase = Math.floorMod(offset, 6)
    val startYear = liturgicalStartYear - phase
    val start = adventStart(startYear)
    val end = adventStart(startYear + 6)
    return LongYear(startYear, phase, start, end, ChronoUnit.DAYS.between(start, date), ChronoUnit.DAYS.between(start, end))
}
