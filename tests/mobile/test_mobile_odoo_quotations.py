"""Odoo mobile API bridge: strict input, fixed CLIs, no credential disclosure."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gway_remote import mobile_odoo_quotations as odoo


class OdooMobileBridgeTests(unittest.TestCase):
    def test_suggested_name_uses_real_template_and_native_folio(self):
        base = {"name": "S100", "partner_id": [12, "Andrés Duarte Luna"]}
        for template, make in (
            ("Instalación Porsche 9-10 kW 40A", "Porsche"),
            ("Inst. Porsche 9-10 kW 40A +CFE", "Porsche"),
            ("Instalación Audi 9-10 kW 40A", "Audi"),
            ("Instalación Tesla 7-7.5 kW 32A", "Tesla"),
            ("Instalación Mini Cooper 7-7.5 kW 32A", "Mini Cooper"),
        ):
            with self.subTest(template=template):
                self.assertEqual(odoo.suggested_pdf_filename(
                    dict(base, sale_order_template_id=[9, template])),
                    f"Cotización S100 ADL - {make}.pdf")

    def test_suggested_name_missing_unknown_or_bad_metadata(self):
        base = {"name": "S100", "partner_id": [12, "Ángel / Díaz"],
                "sale_order_template_id": [9, "Instalación Porsche 40A"]}
        self.assertEqual(odoo.suggested_pdf_filename(base),
                         "Cotización S100 AD - Porsche.pdf")
        for changes in ({"sale_order_template_id": False},
                        {"sale_order_template_id": [2, "Instalación Siemens"]},
                        {"sale_order_template_id": [2, "Porsche/../../bad"]},
                        {"partner_id": False}, {"partner_id": [1, "123"]},
                        {"name": "../S100"}):
            self.assertIsNone(odoo.suggested_pdf_filename(dict(base, **changes)))

    def test_search_exposes_suggestion_without_changing_native_name(self):
        row = {"id": 100, "name": "S100", "state": "draft",
               "partner_id": [12, "Andrés Duarte Luna"],
               "sale_order_template_id": [9, "Instalación Porsche 40A"]}
        with patch.object(odoo, "_run", return_value=json.dumps([row])) as run:
            result = odoo.search({})["quotations"][0]
        self.assertEqual(result["name"], "S100")
        self.assertEqual(result["suggested_pdf_filename"],
                         "Cotización S100 ADL - Porsche.pdf")
        self.assertIn("sale_order_template_id", run.call_args.args[1][5])

    def test_details_get_brand_from_same_order_read_not_the_template(self):
        order = {"id": 100, "name": "S100", "state": "sent",
                 "partner_id": [12, "Fixture"], "gelectriic_vehicle_brand": " Porsche ",
                 "sale_order_template_id": [9, "Instalación Tesla 40A"]}
        with patch.dict("os.environ", {"GWAY_REMOTE_ODOO_ORIGIN": "https://odoo.example"}):
            with patch.object(odoo, "_run", return_value=json.dumps([order])) as run:
                row = odoo.search({"details": True, "page": 2})["quotations"][0]
            run.assert_called_once()
            command, args = run.call_args.args
            self.assertEqual(command, "odoo-domain")
            self.assertEqual(args[:2], ["--model", "sale.order"])
            self.assertIn("gelectriic_vehicle_brand", args[5].split(","))
            self.assertEqual(args[-4:], ["--limit", "11", "--offset", "10"])
            self.assertEqual(row["vehicle_brand"], "Porsche")
            self.assertTrue(row["suggested_pdf_filename"].endswith(" - Tesla.pdf"))
            self.assertEqual(row["odoo_record_url"],
                             "https://odoo.example/web#id=100&model=sale.order&view_type=form")

    def test_blank_or_malformed_brand_is_not_inferred(self):
        order = {"id": 100, "name": "S100", "state": "draft",
                 "partner_id": [12, "Fixture"], "sale_order_template_id": [9, "Instalación Audi"]}
        for value in (False, None, "", "  ", [], "A" * 65, "Aud\ni"):
            with self.subTest(value=value), patch.object(odoo, "_run", return_value=json.dumps(
                [dict(order, gelectriic_vehicle_brand=value)]
            )) as run:
                self.assertIsNone(odoo.search({"details": True})["quotations"][0]["vehicle_brand"])
                run.assert_called_once()
        with patch.object(odoo, "_run", return_value=json.dumps([order])) as run:
            self.assertNotIn("vehicle_brand", odoo.search({})["quotations"][0])
            self.assertNotIn("gelectriic_vehicle_brand", run.call_args.args[1][5])

    def test_optional_field_rejection_retries_only_same_order_read(self):
        order = {"id": 100, "name": "S100", "state": "draft", "partner_id": [12, "Fixture"]}
        with patch.object(odoo, "_run", side_effect=[
            odoo._OptionalBrandQueryFailed("field not readable"), json.dumps([order]),
        ]) as run:
            self.assertIsNone(odoo.search({"details": True, "query": "S100"})["quotations"][0]["vehicle_brand"])
        first, fallback = (call.args[1] for call in run.call_args_list)
        self.assertEqual(first[5].split(",")[:-1], fallback[5].split(","))
        self.assertEqual(first[:5] + first[6:], fallback[:5] + fallback[6:])
        self.assertLessEqual(run.call_args.kwargs["timeout"], 26)

    def test_transport_or_auth_failure_does_not_retry(self):
        with patch.object(odoo, "_run", side_effect=RuntimeError("odoo_operation_failed")) as run:
            with self.assertRaisesRegex(RuntimeError, "odoo_operation_failed"):
                odoo.search({"details": True})
            run.assert_called_once()

    def test_cli_fallback_only_accepts_sanitized_marker_for_brand_query(self):
        from types import SimpleNamespace

        command = ["--model", "sale.order", "--fields", "id,gelectriic_vehicle_brand"]
        with patch.object(Path, "is_file", return_value=True), patch.object(
            odoo.subprocess, "run",
            return_value=SimpleNamespace(returncode=2, stderr="odoo-domain: rpc_unavailable\n"),
        ) as proc:
            with self.assertRaises(odoo._OptionalBrandQueryFailed):
                odoo._run("odoo-domain", command)
            with self.assertRaisesRegex(RuntimeError, "^odoo_operation_failed$"):
                odoo._run("odoo-domain", command[:-1] + ["id"])
            proc.return_value.stderr = "odoo-domain: authentication_failed"
            with self.assertRaisesRegex(RuntimeError, "^odoo_operation_failed$"):
                odoo._run("odoo-domain", command)

    def test_record_link_never_includes_credentials_query_or_untrusted_path(self):
        for invalid in ("", "http://odoo.example", "https://token@odoo.example",
                        "https://odoo.example/web", "https://odoo.example?token=secret"):
            with self.subTest(origin=invalid):
                self.assertIsNone(odoo.quotation_record_url(10, invalid))

    def test_search_is_read_only_and_bounded(self):
        calls = []
        def runner(executable, args, timeout=30):
            calls.append((executable, args))
            return json.dumps([
                {"id":857,"name":"S30958 Subestación 1","state":"draft",
                 "partner_id":[594,"Subestación 1"],"date_order":"2026-11-04 21:30:00",
                 "amount_total":364240.0,"currency_id":[33,"MXN"]},
                {"id":856,"name":"S30957","state":"sale",
                 "partner_id":[55,"Other"],"date_order":False,
                 "amount_total":1,"currency_id":[33,"MXN"]},
            ])
        with patch.object(odoo, "_run", side_effect=runner):
            result = odoo.search({"query":"Subestación", "limit":10})
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["quotations"][0]["name"], "S30958 Subestación 1")
        self.assertEqual(calls[0][0], "odoo-domain")
        self.assertEqual(calls[0][1][0:2], ["--model", "sale.order"])
        self.assertEqual(calls[0][1][-4:], ["--limit", "11", "--offset", "0"])
        domain = json.loads(calls[0][1][3])
        self.assertEqual(domain[1], ["state", "in", ["draft", "sent"]])
        self.assertEqual(domain[3], ["name", "ilike", "Subestación"])
        self.assertEqual(result["page"], 1)
        self.assertFalse(result["has_next"])

    def test_search_rejects_unbounded_input(self):
        cases = [
            {"query": "x"*81}, {"query": "bad\nnewline"}, {"query":3},
            {"limit":0}, {"limit":100}, {"limit":True},
            {"page":0}, {"page":1001}, {"page":True}, {"page":"2"},
            {"query":"","extra":1}, ["str"],
        ]
        for arguments in cases:
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                odoo.search(arguments)

    def test_newest_first_pagination_requests_one_extra_row(self):
        calls = []
        def runner(executable, args, timeout=30):
            calls.append(args)
            return json.dumps([
                {"id": 100 - i, "name": f"S{100-i}", "state": "draft",
                 "partner_id": [12, "Customer"], "date_order": "2026-10-01",
                 "amount_total": 100.0, "currency_id": [33, "MXN"]}
                for i in range(11)
            ])
        with patch.object(odoo, "_run", side_effect=runner):
            result = odoo.search({"page": 2, "limit": 10})
        self.assertEqual(result["page"], 2)
        self.assertEqual(result["limit"], 10)
        self.assertEqual(result["count"], 10)
        self.assertTrue(result["has_next"])
        self.assertEqual(len(result["quotations"]), 10)
        self.assertEqual(calls[0][-4:], ["--limit", "11", "--offset", "10"])
        self.assertEqual(json.loads(calls[0][3]), [["state", "in", ["draft", "sent"]]])
        self.assertEqual(calls[0][7], "date_order desc,id desc")

    def test_last_page_disables_next(self):
        with patch.object(odoo, "_run", return_value=json.dumps([
            {"id": 2, "name": "S2", "state": "sent",
             "partner_id": [12, "Customer"], "date_order": "2026-10-01",
             "amount_total": 100, "currency_id": [33, "MXN"]},
        ])):
            result = odoo.search({"page": 3, "limit": 10})
        self.assertEqual(result["count"], 1)
        self.assertFalse(result["has_next"])

    def test_download_rejects_bad_ids(self):
        for value in (0,-1,True,"857",10**11):
            with self.subTest(value=value), self.assertRaises(ValueError):
                odoo.download(value)

    def test_pdf_download_validates_bytes_and_cleans_files(self):
        output = b"%PDF-1.4\n" + b"a"*1500 + b"%%EOF"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/"odoo-quotation-pdf").touch()
            def fake_runner(executable, args, timeout=30):
                self.assertEqual(executable, "odoo-quotation-pdf")
                self.assertEqual(args[:2], ["--order-id", "857"])
                self.assertEqual(args[2:4], ["--credential-profile","quotation"])
                (Path(args[-1])/"S30958 Subestación 1.pdf").write_bytes(output)
                return "{}"
            with patch.object(odoo, "ROOT", root), patch.object(odoo, "_run", side_effect=fake_runner):
                filename,data=odoo.download(857)
        self.assertEqual(filename, "S30958 Subestación 1.pdf")
        self.assertEqual(data, output)

    def test_fails_closed_on_bad_pdf(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/"odoo-quotation-pdf").touch()
            def fake_runner(executable, args, timeout=30):
                (Path(args[-1])/"invoice.pdf").write_bytes(b"<html>" * 300)
                return "{}"
            with patch.object(odoo, "ROOT", root), patch.object(odoo, "_run", side_effect=fake_runner):
                with self.assertRaisesRegex(RuntimeError, "odoo_pdf_invalid"):
                    odoo.download(857)

    def test_headers_preserve_spanish_name(self):
        value=odoo.filename_headers("S30958 Subestación 1.pdf")
        self.assertIn("filename*=UTF-8''", value)
        self.assertIn("Subestaci%C3%B3n%201.pdf", value)
        self.assertNotIn("\r", value)
        self.assertNotIn("\n", value)
        with self.assertRaises(ValueError):
            odoo.filename_headers("bad\r\nname.pdf")

    def test_no_shell_invocation(self):
        class Done:
            returncode=0
            stdout="[]"
            stderr=""
        calls=[]
        def fake(command, **kwargs):
            calls.append((command,kwargs))
            return Done()
        with patch.object(odoo,"ROOT",Path("/mock/odoo/bin")), \
                patch.object(Path,"is_file",return_value=True), \
                patch.object(odoo.subprocess,"run",side_effect=fake):
            self.assertEqual(odoo._run("odoo-domain",["--model","sale.order"]),"[]")
        self.assertEqual(calls[0][0][0],"/mock/odoo/bin/odoo-domain")
        self.assertEqual(calls[0][1]["timeout"],30)
        self.assertNotIn("shell",calls[0][1])
