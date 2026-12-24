package com.arthexis.gwayremote

import org.junit.Assert.*
import org.junit.Test

class LocalPanelStateTest {
    @Test fun localPanelsOpenCloseAndReorder() {
        val opened = LocalPanelState().open("deployments").open("odoo-quotations")
        assertEquals(listOf("odoo-quotations", "deployments"), opened.openIds)
        assertEquals(listOf("deployments", "odoo-quotations"),
            opened.move("deployments", 0).openIds)
        assertEquals(listOf("odoo-quotations"), opened.close("deployments").openIds)
        assertEquals(opened, opened.open("odoo-quotations"))
    }

    @Test fun updateActionIsNotAPanel() {
        assertFalse(LocalPanelState.isPanel("app-update"))
        assertTrue(LocalPanelState.isPanel("deployments"))
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsUnknownPanel() {
        LocalPanelState().open("not-registered")
    }
}
