package com.arthexis.gwayremote.features.odoo

import org.json.JSONObject
import java.net.URI
import java.text.DateFormat
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone

/** Proposed read-only CRM contract; do not infer opportunity identity from a partner. */
internal data class Opportunity(
    val id: Int,
    val customer: String,
    val phone: String,
    val address: String,
    val priority: String,
    val requestType: String,
    val consentUrl: String?,
    val quotationName: String?,
    val quotationState: String?,
    val stageId: Int? = null,
    val stageName: String? = null,
    val title: String = "",
    val stageSince: String? = null,
    val stageAgeSeconds: Long? = null,
    val quotationUrl: String? = null,
    val vehicleModel: String = "",
    val vin: String = "",
) {
    val copyValues: List<String> get() = listOf(
        customer, phone, address,
        listOf(priority, requestType, vehicleModel).filter(String::isNotBlank).joinToString(" - "),
        vin,
    )
    val status: String get() = stageName?.takeIf { it.isNotBlank() } ?: "Etapa no disponible"
    val hasQuotation: Boolean get() = quotationState == "draft"
    val quotationLabel: String get() = when {
        !hasQuotation -> "Sin cotización"
        !quotationName.isNullOrBlank() -> "Cotización ${quotationName}"
        else -> "Cotización"
    }
    val stageDuration: String get() {
        val seconds = stageAgeSeconds ?: return "Tiempo en etapa no disponible"
        val days = seconds / 86400
        val hours = seconds / 3600
        val minutes = seconds / 60
        return when {
            days == 1L -> "1 día en etapa"
            days > 1 -> "${days} días en etapa"
            hours == 1L -> "1 hora en etapa"
            hours > 1 -> "${hours} horas en etapa"
            minutes == 1L -> "1 minuto en etapa"
            minutes > 1 -> "${minutes} minutos en etapa"
            else -> "Menos de un minuto en etapa"
        }
    }

    fun stageSinceDisplay(): String? {
        val timestamp = stageSince ?: return null
        val parsed = runCatching {
            SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'+00:00'", Locale.ROOT).apply {
                isLenient = false
                timeZone = TimeZone.getTimeZone("UTC")
            }.parse(timestamp)
        }.getOrNull() ?: return null
        return DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT).format(parsed)
    }
}

internal fun consentDocumentUrl(raw: String?): String? {
    val uri = raw?.let { runCatching { URI(it) }.getOrNull() } ?: return null
    if (!uri.scheme.equals("https", true) || !uri.host.equals("drive.google.com", true) ||
        uri.rawUserInfo != null || uri.port != -1 || uri.rawQuery != null || uri.rawFragment != null)
        return null
    if (!Regex("/file/d/[A-Za-z0-9_-]{10,150}/view").matches(uri.rawPath ?: "")) return null
    return uri.toASCIIString()
}

internal data class OpportunityPage(val rows: List<Opportunity>, val hasNext: Boolean)

internal fun parseOpportunityPage(response: JSONObject): OpportunityPage {
    val result = response.getJSONObject("result")
    val array = result.getJSONArray("opportunities")
    require(array.length() <= 30)
    val rows = mutableListOf<Opportunity>()
    val seen = mutableSetOf<Int>()
    for (index in 0 until array.length()) {
        val row = array.getJSONObject(index)
        val id = row.getInt("id")
        require(id > 0 && seen.add(id))
        fun value(key: String): String = (row.opt(key) as? String).orEmpty().trim()
        val stage = value("disposition")
        require(stage in setOf("pending", "lost", "cancelled", "closed"))
        val state = value("quotation_state").ifEmpty { null }
        if (stage != "pending" || state in setOf("sent", "sale", "done")) continue
        require(state == null || state == "draft" || state == "cancel")
        val type = when (value("request_type")) {
            "new" -> "Nueva"
            "remove_and_install" -> "Desmontado y Montado"
            else -> ""
        }
        rows += Opportunity(id, value("customer"), value("phone"), value("complete_address"),
            value("priority"), type,
            consentDocumentUrl(value("consent_url")), value("quotation_name").takeIf { it.isNotBlank() },
            state, (row.opt("stage_id") as? Number)?.toInt()?.takeIf { it > 0 },
            value("stage_name").ifEmpty { null }, title = value("title"),
            stageSince = value("stage_since").takeIf {
                Regex("""\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00""").matches(it)
            },
            stageAgeSeconds = (row.opt("stage_age_seconds") as? Number)?.toLong()?.takeIf { it >= 0 },
            quotationUrl = if (state == "draft")
                (row.opt("quotation_id") as? Number)?.toInt()?.takeIf { it > 0 }?.let {
                    validOdooRecordLink(value("quotation_url"), it)
                } else null,
            vehicleModel = value("vehicle_model").takeIf { it.length <= 100 && it.none(Char::isISOControl) }.orEmpty(),
            vin = value("vin").takeIf { Regex("[A-HJ-NPR-Z0-9]{17}").matches(it) }.orEmpty())
    }
    return OpportunityPage(rows, result.getBoolean("has_next"))
}
