package com.arthexis.gwayremote.features.liturgia

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.background
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.Alignment
import androidx.compose.ui.graphics.Color
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import java.util.Locale

private val spanishDate = DateTimeFormatter.ofPattern("EEEE d MMMM yyyy", Locale("es", "MX"))
private val roman = listOf("I", "II", "III", "IV", "V", "VI")

@Composable
internal fun LiturgiaDatePair(day: LocalDate, today: LocalDate) {
    val formatted = day.format(spanishDate)
    val fixed = FixedDate.from(day)
    val fixedWeekday = fixed.day?.let {
        listOf("domingo", "lunes", "martes", "miércoles", "jueves", "viernes", "sábado")[(it - 1) % 7]
    } ?: "fuera de semana"
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(if (day == today) "$formatted (hoy)" else formatted, textAlign = TextAlign.Center)
        Text("${fixed.label()} · $fixedWeekday IFC", textAlign = TextAlign.Center,
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
internal fun LongYearTracker(day: LocalDate) {
    val tracker = longYear(day)
    var expanded by rememberSaveable { mutableStateOf(false) }
    TextButton(onClick = { expanded = true }, modifier = Modifier.semantics {
        contentDescription = "Año Largo, fase ${roman[tracker.phase]}, ciclo ${tracker.sundayCycle}, ferial representativo ${tracker.representativeFerial}. Abrir detalles"
    }) {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text("Año Largo · ${roman[tracker.phase]}/VI · ${tracker.sundayCycle}–${tracker.representativeFerial}")
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                (0..5).forEach { i ->
                    Box(Modifier.weight(1f).height(5.dp).background(
                        if (i == tracker.phase) MaterialTheme.colorScheme.primary
                        else if (i < tracker.phase) MaterialTheme.colorScheme.secondary
                        else MaterialTheme.colorScheme.surfaceVariant, CircleShape))
                }
            }
        }
    }
    if (expanded) AlertDialog(onDismissRequest = { expanded = false }, title = { Text("Año Largo: convención de seis fases") },
        text = { Column(Modifier.verticalScroll(rememberScrollState())) {
            Text("Referido a la fecha seleccionada. No sustituye el calendario católico. El ciclo ferial representativo corresponde al año civil en que termina cada año litúrgico; se aplica en Tiempo Ordinario.")
            Text("Progreso: ${tracker.elapsedDays} de ${tracker.totalDays} días")
            LinearProgressIndicator(progress = { tracker.elapsedDays.toFloat() / tracker.totalDays }, modifier = Modifier.fillMaxWidth())
            (0..5).forEach { i ->
                val start = adventStart(tracker.startYear + i)
                val end = adventStart(tracker.startYear + i + 1)
                Text("${roman[i]} · ${listOf("A", "B", "C", "A", "B", "C")[i]}–${if (i % 2 == 0) "I" else "II"}: $start – $end (inicio siguiente)")
            }
            Text("Próximo inicio: ${tracker.end}")
        } }, confirmButton = { TextButton(onClick = { expanded = false }) { Text("Cerrar") } })
}

@Composable
internal fun FixedCalendarView(selected: LocalDate, today: LocalDate, selectedColor: String?, onSelect: (LocalDate) -> Unit, onToday: () -> Unit) {
    val initial = FixedDate.from(selected)
    var year by rememberSaveable { mutableIntStateOf(initial.year) }
    var month by rememberSaveable { mutableIntStateOf(initial.month ?: if (initial.special == FixedSpecial.LEAP_DAY) 6 else 13) }
    var menu by remember { mutableStateOf(false) }
    fun move(delta: Int) {
        val index = month - 1 + delta
        year += Math.floorDiv(index, 13)
        month = Math.floorMod(index, 13) + 1
    }
    Text("Calendario fijo internacional (IFC)", style = MaterialTheme.typography.titleMedium)
    Text("Seleccionado: ${FixedDate.from(selected).label()} · gregoriano: ${selected.format(spanishDate)}${if (selected == today) " (hoy)" else ""}")
    val colorName = when (selectedColor?.lowercase(Locale.ROOT)) {
        "green" -> "verde"; "red" -> "rojo"; "white" -> "blanco"; "purple", "violet" -> "morado"
        "rose", "pink" -> "rosa"; "black" -> "negro"; else -> null
    }
    val markerColor = when (colorName) {
        "verde" -> Color(0xFF388E3C)
        "rojo" -> Color(0xFFD32F2F)
        "blanco" -> Color(0xFFF5F5F5)
        "morado" -> Color(0xFF7B1FA2)
        "rosa" -> Color(0xFFEC407A)
        "negro" -> Color(0xFF212121)
        else -> null
    }
    colorName?.let { Text("Color litúrgico seleccionado según la fuente: $it", style = MaterialTheme.typography.bodySmall) }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        TextButton(onClick = { move(-1) }, modifier = Modifier.semantics { contentDescription = "Mes anterior" }) { Text("‹") }
        Box { TextButton(onClick = { menu = true }) { Text("${fixedMonthNames[month - 1]} $year") }
            DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                fixedMonthNames.forEachIndexed { i, name -> DropdownMenuItem(text = { Text(name) }, onClick = { month = i + 1; menu = false }) }
            }
        }
        TextButton(onClick = { move(1) }, modifier = Modifier.semantics { contentDescription = "Mes siguiente" }) { Text("›") }
    }
    Row(Modifier.fillMaxWidth()) { listOf("D", "L", "M", "M", "J", "V", "S").forEach { Text(it, Modifier.weight(1f), textAlign = TextAlign.Center) } }
    Text("Días de la semana IFC; el día católico sigue el calendario gregoriano.", style = MaterialTheme.typography.bodySmall)
    (0..3).forEach { week -> Row(Modifier.fillMaxWidth()) {
        (1..7).forEach { weekday ->
            val n = week * 7 + weekday
            val date = FixedDate(year, month, n).toGregorian()
            TextButton(onClick = { onSelect(date) }, modifier = Modifier.weight(1f).padding(0.dp).semantics {
                contentDescription = "$n ${fixedMonthNames[month - 1]} $year IFC, ${date.format(spanishDate)} gregoriano${if (date == selected) ", seleccionado" else ""}"
            }, contentPadding = PaddingValues(0.dp)) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(if (date == selected) "[$n]" else "$n")
                    if (date == selected && markerColor != null) Box(Modifier.size(6.dp).background(markerColor, CircleShape))
                }
            }
        }
    } }
    if (month == 6 && java.time.Year.isLeap(year.toLong())) TextButton(onClick = { onSelect(FixedDate(year, special = FixedSpecial.LEAP_DAY).toGregorian()) }) { Text("Día bisiesto (fuera de semana)") }
    if (month == 13) TextButton(onClick = { onSelect(FixedDate(year, special = FixedSpecial.YEAR_DAY).toGregorian()) }) { Text("Día del año (fuera de semana)") }
    TextButton(onClick = onToday) { Text("Volver a hoy y lecturas") }
}
