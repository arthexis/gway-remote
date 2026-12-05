import unittest
from datetime import datetime, timezone
import tempfile
from pathlib import Path
from unittest.mock import patch
from gway_remote import mobile_odoo_opportunities as m

class OpportunityTests(unittest.TestCase):
    def test_legacy_porsche_vehicle_phrase_requires_exact_import_identity(self):
        from gway_remote.mobile_odoo_opportunities import _description_metadata
        description = "Porsche Example Sport, versión base modelo 2026. Nota de prueba."
        self.assertEqual(_description_metadata(description)[1], "")
        self.assertEqual(_description_metadata(description, porsche_import=True)[1],
                         "Porsche Example Sport")
        self.assertEqual(_description_metadata(
            description + "\nModelo: Etiqueta preferida", porsche_import=True,
        )[1], "Etiqueta preferida")

    def test_exact_installation_prose_identifies_type_and_address_without_guessing_vin(self):
        from gway_remote.mobile_odoo_opportunities import _description_metadata
        fixture = ("<p>Porsche Ticket: 123</p>"
                   "<p>Solicitud de instalación nueva (instalación estándar), prioridad urgente.</p>"
                   "<p>Vehículo: Roadster edición de prueba</p>"
                   "<p>Domicilio de instalación: Dirección de prueba 10</p>")
        self.assertEqual(_description_metadata(fixture),
                         ("new", "Roadster edición de prueba", "", "Dirección de prueba 10"))


    def setUp(self):
        p = patch.object(m, '_consent_bindings', return_value={})
        p.start()
        self.addCleanup(p.stop)

    def test_consent_identity(self):
        evidence = {'7': {'partner_id': 5, 'ticket': '42', 'file_id': 'example_file_12345'}}
        self.assertEqual(m._consent_url(evidence, 7, 5, '42'), 'https://drive.google.com/file/d/example_file_12345/view')
        for args in ((8, 5, '42'), (7, 6, '42'), (7, 5, '43'), (7, 5, None)):
            self.assertIsNone(m._consent_url(evidence, *args))
        evidence['7']['file_id'] = 'https://example.invalid'
        self.assertIsNone(m._consent_url(evidence, 7, 5, '42'))

    def test_request_type(self):
        self.assertEqual(m._request_type("<p>Urgente - Nueva - Model</p>"), "new")
        self.assertEqual(m._request_type("Alta - Desmontado y Montado - Model"), "remove_and_install")
        self.assertEqual(m._request_type("unverified Nueva"), "")

    def test_exact_lead_copy_metadata_in_one_query(self):
        lead = {"id": 17, "order_ids": [], "partner_name": "Cliente de prueba",
                "priority": "3", "mobile": "555", "city": "Ciudad",
                "description": "<p>Porsche Ticket: 44</p>"
                "<p>La solicitud es Nueva, con prioridad Alta.</p>"
                "<p>El modelo del vehículo es Model 5.</p>"
                "<p>Domicilio de instalación: Avenida de prueba 10, Ciudad</p>"
                "<p>VIN: 1hgcm82633a004352</p>"}
        with patch.object(m, "_query", return_value=[lead]) as query:
            row = m.search({})["opportunities"][0]
        query.assert_called_once()
        self.assertEqual(query.call_args.args[0], "crm.lead")
        self.assertEqual((row["request_type"], row["vehicle_model"], row["priority"]),
                         ("new", "Model 5", "Urgente"))
        self.assertEqual((row["vin"], row["complete_address"], row["phone"]),
                         ("1HGCM82633A004352", "Avenida de prueba 10, Ciudad", "555"))

    def test_description_conflicts_unlabeled_fields_and_native_address(self):
        self.assertEqual(m._description_metadata(
            "Solicitud: Nueva\nTipo de solicitud: Desmontado y Montado\n"
            "Modelo: Uno\nModelo del vehículo: Dos\n"
            "VIN: 1HGCM82633A004352\nVIN: inválido\n"
            "Domicilio de instalación: Calle 5\nDomicilio de instalación: Calle 6"),
            ("", "", "", ""))
        self.assertEqual(m._description_metadata(
            "1HGCM82633A004352\nDirección del cliente: Calle 10\n"
            "Se recibió nueva documentación del vehículo."),
            ("", "", "", ""))
        self.assertEqual(m._description_metadata("VIN: 1HGCMI2633A004352")[2], "")
        self.assertEqual(m._description_metadata(
            "<p>VIN: 1HGCM82633A004352<br>VIN: 1HGCM82633A004352</p>")[2],
            "1HGCM82633A004352")
        self.assertEqual(m._installation_address(
            {"street": "Calle local", "city": "Ciudad", "country_id": [1, "País"]},
            "Avenida alternativa"), "Calle local, Ciudad, País")
        self.assertEqual(m._installation_address({"city": "Ciudad"}, ""), "")

    def test_pagination_and_native_link(self):
        def query(model, domain, fields, limit, offset=0):
            if model == "crm.lead":
                self.assertEqual((limit, offset), (2, 1))
                return [{"id": 7, "name": "Porsche #42: Example", "stage_id": [99, "Pre-Check"], "priority": "3", "description": "Urgente - Nueva - Model", "partner_id": [5, "Example"], "phone": "555",
                         "street": "Example street", "order_ids": [10]}, {"id": 8}]
            if model == "sale.order":
                self.assertIn(["opportunity_id", "in", [7]], domain)
                return [{"id": 10, "name": "S00001", "state": "draft", "opportunity_id": [7, "Lead"]}]
            raise AssertionError(model)
        with patch.object(m, "_query", side_effect=query), patch.dict(
                m.os.environ, {"GWAY_REMOTE_ODOO_ORIGIN": "https://odoo.example.invalid"}):
            result = m.search({"limit": 1, "page": 2})
        self.assertTrue(result["has_next"])
        row = result["opportunities"][0]
        self.assertEqual((row["id"], row["quotation_name"], row["request_type"]), (7, "S00001", "new"))
        self.assertIsNone(row["consent_url"])
        self.assertEqual((row["customer"], row["phone"], row["complete_address"]),
                         ("Example", "555", "Example street"))
        self.assertEqual(row["quotation_id"], 10)
        self.assertEqual(row["quotation_url"],
                         "https://odoo.example.invalid/web#id=10&model=sale.order&view_type=form")
        self.assertEqual((row["stage_id"], row["stage_name"]), (99, "Pre-Check"))

    def test_ticket_marker_and_stage_are_dynamic(self):
        lead = {"name": "Example", "description": "<p>Porsche Ticket: 123<br/>Inspection</p>",
                "stage_id": [81, "Pre-Check"]}
        self.assertEqual(m._porsche_ticket(lead), "123")
        self.assertEqual(m._stage_name(lead), "Pre-Check")
        lead["name"] = "Porsche #124: Example"
        self.assertIsNone(m._porsche_ticket(lead))
        self.assertIsNone(m._stage_name({"stage_id": False}))

    def test_invalid_pagination(self):
        for args in ({"limit": 31}, {"page": True}, {"page": 0}, {"domain": []}):
            with self.assertRaises(ValueError):
                m.search(args)

    def test_sent_and_ambiguous(self):
        for orders in ([{"state": "sent", "opportunity_id": [1, "Lead"]}], [{"state": "draft", "opportunity_id": [1, "Lead"]}, {"state": "sent", "opportunity_id": [1, "Lead"]}]):
            with patch.object(m, "_query", side_effect=[[{"id": 1}], orders]):
                if len(orders) == 1:
                    self.assertEqual(m.search({})["opportunities"], [])
                else:
                    with self.assertRaises(RuntimeError):
                        m.search({})

    def test_full_page_two_queries_and_exact_bindings(self):
        leads = [{"id": i, "name": f"Porsche #{100+i}: Example",
                  "partner_id": [5, "Example"], "order_ids": [i] if i < 3 else []}
                 for i in range(1, 31)]
        orders = [{"id": 1, "opportunity_id": [1, "Lead"], "state": "sent"},
                  {"id": 2, "opportunity_id": [2, "Lead"], "state": "draft", "name": "S00002"}]
        evidence = {"2": {"partner_id": 5, "ticket": "102", "file_id": "example_file_12345"},
                    "3": {"partner_id": 5, "ticket": "102", "file_id": "example_file_12345"}}
        with patch.object(m, "_consent_bindings", return_value=evidence), patch.object(
                m, "_query", side_effect=[leads, orders]) as query:
            result = m.search({"limit": 30})
        calls = [c.args for c in query.call_args_list]
        self.assertEqual([c[0] for c in calls], ["crm.lead", "sale.order"])
        self.assertIn(["opportunity_id", "in", [1, 2]], calls[1][1])
        self.assertEqual(calls[1][3], 3)
        self.assertEqual([r["id"] for r in result["opportunities"]], list(range(2, 31)))
        rows = result["opportunities"]
        self.assertEqual(rows[0]["quotation_name"], "S00002")
        self.assertIsNotNone(rows[0]["consent_url"])
        self.assertIsNone(rows[1]["consent_url"])
        self.assertEqual(rows[0]["vin"], "")
        self.assertEqual(rows[0]["vehicle_model"], "")
        self.assertFalse(result["has_next"])

    def test_no_related_quotes_uses_only_leads(self):
        lead = {"id": 1, "order_ids": [], "partner_id": False, "contact_name": "Contact",
                "mobile": "555", "stage_id": [2, "Solicitud"],
                "date_last_stage_update": "2026-06-01 12:00:00"}
        with patch.object(m, "_query", return_value=[lead]) as query:
            row = m.search({})["opportunities"][0]
        self.assertEqual(query.call_count, 1)
        self.assertEqual((row["customer"], row["phone"]), ("Contact", "555"))
        self.assertEqual(row["stage_since"], "2026-06-01T12:00:00+00:00")
        self.assertGreaterEqual(row["stage_age_seconds"], 0)
        self.assertIsNone(row["quotation_id"])

    def test_stage_time_uses_utc_and_never_guesses(self):
        now = datetime(2026, 6, 2, 15, 30, tzinfo=timezone.utc)
        lead = {"stage_id": [2, "Solicitud"], "date_last_stage_update": "2026-06-01 12:00:00"}
        self.assertEqual(m._stage_timing(lead, now), ("2026-06-01T12:00:00+00:00", 99000))
        for bad in (False, None, "invalid", "2026-06-03 12:00:00"):
            self.assertEqual(m._stage_timing(dict(lead, date_last_stage_update=bad), now), (None, None))
        self.assertEqual(m._stage_timing(dict(lead, stage_id=False), now), (None, None))

    def test_wrong_quote_relation_fails_closed(self):
        with patch.object(m, "_query", side_effect=[[{"id": 7}],
                [{"state": "draft", "opportunity_id": [8, "Other"]}]]):
            with self.assertRaisesRegex(RuntimeError, "odoo_response_invalid"):
                m.search({})

    def test_empty_or_won_page_skips_related_queries(self):
        for leads in ([], [{"id": 1, "probability": 100}]):
            with patch.object(m, "_query", return_value=leads) as query:
                self.assertEqual(m.search({})["opportunities"], [])
                self.assertEqual(query.call_count, 1)
