package com.arthexis.gwayremote

import com.arthexis.gwayremote.features.odoo.*
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class OdooOpportunityTest {
    private fun row(id: Int = 1, state: String? = null, disposition: String = "pending") =
        JSONObject().put("id", id).put("customer", "Cliente de prueba")
            .put("phone", "5550100000").put("complete_address", "Calle de prueba 10, Ciudad")
            .put("priority", "Urgente").put("request_type", "new")
            .put("consent_url", "https://drive.google.com/file/d/test_document_123/view")
            .put("quotation_state", state ?: JSONObject.NULL).put("disposition", disposition)

    private fun response(vararg rows: JSONObject, next: Boolean = false) =
        JSONObject().put("result", JSONObject().put("opportunities", JSONArray(rows.toList()))
            .put("has_next", next))

    @Test fun copyValuesNeedNoVehicle() {
        val r = parseOpportunityPage(response(row())).rows.single()
        assertEquals(listOf("Cliente de prueba", "5550100000", "Calle de prueba 10, Ciudad",
            "Urgente - Nueva", ""), r.copyValues)
        assertEquals("Etapa no disponible", r.status)
    }

    @Test fun modelAndVinFillDedicatedCopyPositions() {
        val valid = row().put("vehicle_model", "Model 5").put("vin", "1HGCM82633A004352")
        val fields = parseOpportunityPage(response(valid)).rows.single().copyValues
        assertEquals("Urgente - Nueva - Model 5", fields[3])
        assertEquals("1HGCM82633A004352", fields[4])
        valid.put("vin", "1HGCMI2633A004352").put("vehicle_model", "Model\nExtra")
        val malformed = parseOpportunityPage(response(valid)).rows.single().copyValues
        assertEquals("Urgente - Nueva", malformed[3])
        assertEquals("", malformed[4])
    }

    @Test fun stageNameIsDynamicAndBackwardCompatible() {
        val r = parseOpportunityPage(response(row().put("stage_id", 987).put("stage_name", "Pre-Check"))).rows.single()
        assertEquals(987, r.stageId)
        assertEquals("Pre-Check", r.status)
        assertEquals("Etapa no disponible", parseOpportunityPage(response(row())).rows.single().status)
    }

    @Test fun onlyAssociatedSentOrLaterAndExplicitlyClosedAreExcluded() {
        val p = parseOpportunityPage(response(row(1), row(2, "draft"), row(3, "sent"),
            row(4, "sale"), row(5, "done"), row(6, null, "lost"), row(7, "cancel"),
            row(8, null, "cancelled"), next = true))
        assertEquals(listOf(1, 2, 7), p.rows.map { it.id })
        assertTrue(p.rows[1].hasQuotation)
        assertEquals("Cotización", p.rows[1].quotationLabel)
        assertEquals("Sin cotización", p.rows[2].quotationLabel)
        assertTrue(p.hasNext)
    }

    @Test fun requestTypeIsNormalizedAndIncompleteValuesAreNotInvented() {
        val r = parseOpportunityPage(response(row().put("request_type", "remove_and_install")
            .put("phone", JSONObject.NULL))).rows.single()
        assertEquals("", r.copyValues[1])
        assertEquals("Urgente - Desmontado y Montado", r.copyValues[3])
        assertEquals("Urgente", parseOpportunityPage(response(row().put("request_type", "unknown")))
            .rows.single().copyValues[3])
    }

    @Test fun stateAgeAndBoundQuotationAreIndependent() {
        val good = "https://odoo.example.invalid/web#id=25&model=sale.order&view_type=form"
        val data = row(state = "draft").put("stage_name", "Solicitud")
            .put("stage_age_seconds", 90000).put("stage_since", "2026-06-01T12:00:00+00:00")
            .put("quotation_id", 25).put("quotation_url", good).put("quotation_name", "S00025")
        val r = parseOpportunityPage(response(data)).rows.single()
        assertEquals("Solicitud", r.status)
        assertEquals("1 día en etapa", r.stageDuration)
        assertNotNull(r.stageSinceDisplay())
        assertEquals("Cotización S00025", r.quotationLabel)
        assertEquals(good, r.quotationUrl)
        data.put("quotation_id", 26)
        assertNull(parseOpportunityPage(response(data)).rows.single().quotationUrl)
        assertEquals("Tiempo en etapa no disponible",
            parseOpportunityPage(response(row())).rows.single().stageDuration)
    }

    @Test fun onlyDirectDriveDocumentLinksAreAllowed() {
        val good = "https://drive.google.com/file/d/test_document_123/view"
        assertEquals(good, consentDocumentUrl(good))
        listOf("http://drive.google.com/file/d/test_document_123/view",
            "https://drive.google.com.evil.test/file/d/test_document_123/view",
            "https://user@drive.google.com/file/d/test_document_123/view",
            "https://drive.google.com/file/d/test_document_123/view?token=secret",
            "https://drive.google.com/drive/folders/test_document_123",
            "javascript:alert(1)").forEach { assertNull(consentDocumentUrl(it)) }
    }

    @Test fun duplicateIdsAndUnknownStatesFailClosed() {
        assertTrue(runCatching { parseOpportunityPage(response(row(1), row(1))) }.isFailure)
        assertTrue(runCatching { parseOpportunityPage(response(row(state = "unknown"))) }.isFailure)
        assertTrue(runCatching { parseOpportunityPage(response(row(disposition = "unknown"))) }.isFailure)
    }

    @Test fun nativeNavigationEntryDoesNotGrantCommandAuthority() {
        val feature = FeatureRegistry.get("odoo-opportunities")!!
        assertEquals(FeatureKind.LOCAL_PANEL, feature.kind)
        assertNull(feature.operation)
        assertEquals(ModuleDestination.Screen("odoo-opportunities"),
            ModuleRegistry.get("odoo-opportunities")!!.destination)
    }
}
