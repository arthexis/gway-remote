package com.arthexis.gwayremote

import com.arthexis.gwayremote.features.odoo.LastOdooReadPage
import com.arthexis.gwayremote.features.odoo.OdooScreenReadCache
import com.arthexis.gwayremote.features.odoo.QuotationSelection
import org.junit.Assert.*
import org.junit.Test

class OdooReadCacheTest {
    @Test fun retainsOnlyTheLastSuccessfulPageOfTheExactSelection() {
        val page = LastOdooReadPage<QuotationSelection, String>()
        val first = QuotationSelection("S10", 1)
        val otherPage = QuotationSelection("S10", 2)
        val otherQuery = QuotationSelection("", 1)
        val rows = mutableListOf("fixture")
        page.replace(first, rows, true)
        rows.clear()
        assertEquals(listOf("fixture"), page.forSelection(first)?.rows)
        assertTrue(page.forSelection(first)!!.hasNext)
        assertNull(page.forSelection(otherPage))
        assertNull(page.forSelection(otherQuery))

        page.replace(otherPage, emptyList(), false)
        assertNull(page.forSelection(first))
        assertNotNull(page.forSelection(otherPage))
        assertTrue(page.forSelection(otherPage)!!.rows.isEmpty())
        assertFalse(page.forSelection(otherPage)!!.hasNext)
    }

    @Test fun separateModulesAndCredentialsDoNotShareCachedPages() {
        val team = OdooScreenReadCache("https://team.example", "fixture-a")
        team.opportunities.replace(2, emptyList(), true)
        assertTrue(team.matches(" https://team.example ", "fixture-a"))
        assertFalse(team.matches("https://team.example", "fixture-b"))
        assertFalse(team.matches("https://other.example", "fixture-a"))
        assertNull(team.quotations.latest)
        assertNull(OdooScreenReadCache("https://team.example", "fixture-b").opportunities.latest)
    }
}
