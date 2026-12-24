package com.arthexis.gwayremote.features.odoo

/** One successful page per module, kept in the authenticated app shell. */
class OdooScreenReadCache internal constructor(private val endpoint: String, private val token: String) {
    internal val quotations = LastOdooReadPage<QuotationSelection, QuotationSummary>()
    internal val opportunities = LastOdooReadPage<Int, Opportunity>()
    internal fun matches(host: String, accessToken: String) =
        endpoint.trim() == host.trim() && token == accessToken
}

internal data class QuotationSelection(val query: String, val page: Int)
internal data class OdooPageSnapshot<K, V>(val selection: K, val rows: List<V>, val hasNext: Boolean)

internal class LastOdooReadPage<K, V> {
    var latest: OdooPageSnapshot<K, V>? = null
        private set

    fun forSelection(selection: K) = latest?.takeIf { it.selection == selection }

    fun replace(selection: K, rows: List<V>, hasNext: Boolean) {
        latest = OdooPageSnapshot(selection, rows.toList(), hasNext)
    }
}
