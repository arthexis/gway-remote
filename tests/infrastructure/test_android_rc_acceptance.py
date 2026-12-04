import unittest
from unittest.mock import call
from unittest.mock import Mock
from pathlib import Path
from gway_remote.android_release_candidate import Candidate, SignedArtifact
from gway_remote.android_rc_acceptance import (SMOKE_CHECKS, FULL_CHECKS, SCREEN_ROUTES, PhysicalSmoke,
    smoke_receipt, validate_smoke_receipt, verify_installed, validate_run, published_identity,
    verify_deployment_guard, tagged_control_ready)


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.c = Candidate("a"*40, "b"*40, 800, "0.2.800")
        self.a = SignedArtifact(self.c, "c"*64, "d"*64, 10, 20)
        self.r = smoke_receipt(self.a, 30, dict.fromkeys(SMOKE_CHECKS,"pass"))

    def test_scope_and_identity_fail_closed(self):
        self.assertEqual(validate_smoke_receipt(self.r,self.a,30), self.r)
        self.assertTrue(set(SMOKE_CHECKS) < FULL_CHECKS)
        for key, value in (("scope","authenticated_full_v1"),("status","passed"),
                           ("run_id",31),("artifact_id",11),("version_code",801),
                           ("apk_sha256","e"*64),("source_sha","e"*40),
                           ("publication_admission",True),("canary_unchanged",False),
                           ("screen_restored",False),("checks",{"health":"pass"})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_smoke_receipt(dict(self.r, **{key:value}), self.a, 30)

    def test_installed_identity_exact(self):
        data = dict(package=self.c.package, version_code=800, apk_sha256="c"*64,
                    certificate_sha256="d"*64)
        verify_installed(self.a,data)
        for key,value in (("package","other"),("version_code",799),
                          ("apk_sha256","e"*64),("certificate_sha256","e"*64)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify_installed(self.a,dict(data,**{key:value}))

    def test_published_identity_requires_exact_public_asset_and_ledger(self):
        tag = "android-v0.2.800"
        ledger = Mock()
        ledger.read.return_value = {
            "signed": {"apk_sha256": "c"*64, "certificate_sha256": "d"*64, "artifact_id": 10, "run_id": 20},
            "published": {"tag": tag, "source_sha": self.c.source_sha, "apk_sha256": "c"*64,
                          "certificate_sha256": "d"*64, "review_sign_run": 20, "release_id": 22},
        }
        release = {"id":22, "tag_name":tag, "target_commitish": self.c.source_sha,
                   "draft":False, "prerelease":False,
                   "body":"Android-Version-Code: 800\nSource-Commit: " + self.c.source_sha +
                          "\nAPK-SHA256: " + "c"*64 + "\nOwner-Review-Signing-Run: 20",
                   "assets":[{"name":"gway-remote.apk", "state":"uploaded", "digest":"sha256:" + "c"*64}]}
        gate = Mock()
        gate.api.side_effect = lambda path: release if path.startswith("releases/") else {"sha": self.c.source_sha}
        self.assertEqual(published_identity(ledger, self.c, gate), self.a)
        release["draft"] = True
        with self.assertRaisesRegex(ValueError, "existing_release_conflict"):
            published_identity(ledger, self.c, gate)
        ledger.read.return_value["published"]["review_sign_run"] = 21
        with self.assertRaisesRegex(ValueError, "published_candidate_unverified"):
            published_identity(ledger, self.c, gate)

    def test_stale_candidate_before_run_lookup(self):
        gate = Mock()
        gate.api.return_value = {"commit":{"sha":"e"*40}}
        with self.assertRaisesRegex(ValueError,"candidate_superseded"):
            validate_run(self.c,30,gate,completed=True)
        gate.api.assert_called_once_with("branches/main")
        gate.verify_run_identity.assert_not_called()

    def test_ambiguous_moved_target_never_dispatches(self):
        d = Mock()
        d.serial.return_value = "LAB"
        d.size.return_value = (1080,2220)
        d.screen_state.return_value = {"rotation":0}
        probe = PhysicalSmoke(d,"LAB",pause=lambda _:None)
        row = dict(text="Cerrar",enabled=True,bounds="[10,20][30,40]")
        probe.observe = Mock(return_value={"elements":[row,row]})
        with self.assertRaisesRegex(ValueError,"physical_target_ambiguous"):
            probe.tap("text","Cerrar")
        probe.observe = Mock(side_effect=[{"elements":[row]},
            {"elements":[dict(row,bounds="[20,30][40,50]")]}])
        with self.assertRaisesRegex(ValueError,"physical_target_moved"):
            probe.tap("text","Cerrar")
        d.adb.assert_not_called()

    def test_disabled_deployment_requires_actual_tagged_parent_semantics(self):
        text = {"text":"Deploy all", "enabled":True}
        label = {"text":"Confirm deployment of all repositories", "checked":False}
        confirm = {"resource_id":"rc-deploy-confirm","checkable":True,"checked":False}
        submit = {"resource_id":"rc-deploy-submit","enabled":False}
        verify_deployment_guard({"elements":[text,label,confirm,submit]})
        for rows in ([text,label], [confirm,dict(submit,enabled=True)],
                     [dict(confirm,checked=True),submit],
                     [dict(confirm,checkable=False),submit],[confirm,submit,submit]):
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError,"deployment_guard_unverified"):
                verify_deployment_guard({"elements":rows})

    def test_feed_ready_requires_unique_actual_enabled_control(self):
        label = {"text":"Actualizar actividad","enabled":True}
        tag = {"resource_id":"rc-feed-refresh","enabled":True}
        self.assertFalse(tagged_control_ready([label],"rc-feed-refresh"))
        self.assertTrue(tagged_control_ready([label,tag],"rc-feed-refresh"))
        self.assertFalse(tagged_control_ready([label,dict(tag,enabled=False)],"rc-feed-refresh"))
        self.assertFalse(tagged_control_ready([tag,tag],"rc-feed-refresh"))

    def test_current_smoke_visits_all_reviewed_routes_without_submitting(self):
        device = Mock()
        device.size.return_value = (1080, 2220)
        device.screen_state.return_value = {"rotation": 0}
        probe = PhysicalSmoke(device, "LAB", pause=lambda _:None)
        probe.navigate_current = Mock(return_value={"elements": [{"text": "Versión instalada: 0.2.800"}]})
        probe.home_feed = Mock()
        probe.check_current_assignments = Mock()
        probe.tap = Mock()
        probe.wait = Mock(return_value={"elements": [
            {"resource_id":"rc-deploy-submit", "enabled":False},
            {"resource_id":"rc-deploy-node-gway-001", "checkable":True, "checked":False},
        ]})
        self.assertEqual(probe.run_current(self.c), dict.fromkeys(SMOKE_CHECKS, "pass"))
        probe.check_current_assignments.assert_called_once_with()
        self.assertEqual(probe.navigate_current.call_args_list,
                         [call("home"), *map(call, SCREEN_ROUTES), call("home")])
        self.assertEqual(probe.tap.call_args_list, [
            call("description", "Actualizaciones"), call("text", "Volver a Inicio"),
            call("text", "Enviar notificación"), call("text", "Cancelar"),
            call("text", "Medir rendimiento"), call("text", "Volver a Configuración"),
        ])
        device.adb.assert_not_called()

    def test_liturgia_requires_visible_dhh_state_and_explains_unavailable_readings(self):
        probe = PhysicalSmoke(Mock(size=Mock(return_value=(1080, 2220)),
            screen_state=Mock(return_value={"rotation": 0})), "LAB")
        shell = [
            {"resource_id": "rc-screen-liturgia", "enabled": True},
            {"description": "Abrir menú de módulos"}, {"text": "Hoy"},
            {"description": "Día anterior", "enabled": True},
            {"description": "Volver a hoy", "enabled": True},
        ]
        complete = {"resource_id": "rc-liturgia-dhh-complete", "enabled": True, "text": "Leer en DHH"}
        partial = dict(complete, resource_id="rc-liturgia-dhh-partial")
        disabled = dict(complete, resource_id="rc-liturgia-dhh-disabled", enabled=False)
        omitted = {"resource_id": "rc-liturgia-dhh-omitted",
                   "text": "Se omiten lecturas sin referencias DHH verificadas: Salmo responsorial."}
        unavailable = {"resource_id": "rc-liturgia-dhh-unavailable",
                       "text": "No hay referencias DHH verificadas para abrir."}

        def ready(rows):
            return probe.liturgia_today_ready({"elements": rows})

        for evidence in ([complete], [partial, omitted], [disabled, unavailable]):
            with self.subTest(evidence=evidence):
                self.assertTrue(ready([*shell, *evidence]))
        for evidence in ([], [{"text": "Leer en DHH"}], [partial], [complete, omitted],
                         [disabled], [dict(disabled, enabled=True), unavailable],
                         [partial, dict(omitted, text="Aviso sin relación")],
                         [disabled, unavailable, {"text": "Lecturas no disponibles."}],
                         [complete, disabled]):
            with self.subTest(evidence=evidence):
                self.assertFalse(ready([*shell, *evidence]))
        self.assertFalse(ready([*shell[:-1], complete]))
        self.assertFalse(ready([*shell, shell[-1], complete]))
        self.assertFalse(ready([*shell, complete, {"description": "Cerrar el menú de navegación"}]))
        self.assertFalse(ready([dict(shell[0], resource_id="rc-screen-home"), *shell[1:], complete]))

    def test_liturgia_native_fallback_requires_real_button_and_matching_notice(self):
        probe = PhysicalSmoke(Mock(size=Mock(return_value=(1080, 2220)),
            screen_state=Mock(return_value={"rotation": 0})), "LAB")
        shell = [
            {"resource_id": "rc-screen-liturgia", "enabled": True},
            {"description": "Abrir menú de módulos"}, {"text": "Hoy"},
            {"description": "Día anterior", "enabled": True},
            {"description": "Volver a hoy", "enabled": True},
            {"text": "viernes 4 diciembre 2026 (hoy)"},
        ]
        label = {"text": "Leer en DHH", "enabled": True, "node_index": 11,
                 "ancestors": [10], "bounds": "[382,1374][620,1434]"}
        button = {"class": "android.widget.Button", "enabled": True, "clickable": True,
                  "node_index": 10, "bounds": "[48,1344][1032,1464]"}
        partial = {"text": "Se omiten lecturas sin referencias DHH verificadas: Salmo."}
        reason = {"text": "No hay referencias DHH verificadas para abrir."}
        disabled = dict(button, enabled=False, clickable=False)

        for evidence in ([button, label], [button, label, partial], [disabled, label, reason]):
            self.assertTrue(probe.liturgia_today_ready({"elements": [*shell, *evidence]}))
        for evidence in ([label], [button, label, label], [button, label, reason],
                         [disabled, label], [disabled, label, partial],
                         [button, label, partial, partial], [button, label, reason, partial],
                         [dict(button, resource_id="some-other-control"), label],
                         [dict(button, bounds="[1,2][3,4]"), label],
                         [dict(button, scrollable=True), label], [button, label, {"text": "Lecturas no disponibles."}]):
            self.assertFalse(probe.liturgia_today_ready({"elements": [*shell, *evidence]}))
        self.assertFalse(probe.liturgia_today_ready({"elements": [*shell[:-1], button, label]}))

    def test_current_route_not_allowed_to_pass_with_drawer_visible(self):
        probe = PhysicalSmoke(Mock(size=Mock(return_value=(1080, 2220)),
            screen_state=Mock(return_value={"rotation":0})), "LAB")
        title = {"resource_id": "rc-screen-home", "enabled": True}
        menu = {"description": "Abrir menú de módulos"}
        self.assertTrue(probe.on_screen({"elements":[title, menu]}, "home"))
        close = {"description": "Cerrar el menú de navegación"}
        self.assertFalse(probe.on_screen({"elements":[title, menu, close]}, "home"))

    def test_workflow_restricted_to_reviewed_main(self):
        root = Path(__file__).resolve().parents[2]
        workflow = (root/".github/workflows/android-release-candidate-accept.yml").read_text()
        self.assertIn("github.triggering_actor == 'arthexis'",workflow)
        self.assertIn("github.ref == 'refs/heads/main'",workflow)
        self.assertIn("group: gway-001-android-canary-install",workflow)
        self.assertNotIn("contents: write",workflow)
        self.assertNotIn("secrets.",workflow)
        self.assertNotIn("lab-install",workflow)

class AssignmentPhysicalTraversalTests(unittest.TestCase):
    def test_native_fallback_selects_the_button_not_either_heading(self):
        from gway_remote.android_rc_acceptance import assignment_target
        rows = [
            {"node_index": 1, "text": "Asignaciones", "enabled": True,
             "bounds": "[48,300][352,372]", "ancestors": []},
            {"node_index": 2, "text": "Asignaciones", "enabled": True,
             "resource_id": "rc-screen-agent-ops", "bounds": "[168,126][564,210]"},
            {"node_index": 10, "clickable": True, "enabled": True,
             "bounds": "[48,990][414,1128]"},
            {"node_index": 11, "text": "Asignaciones", "enabled": True,
             "bounds": "[120,1029][377,1089]", "ancestors": [10]},
            {"node_index": 13, "clickable": True, "enabled": True,
             "bounds": "[850,1300][985,1400]", "text": "Enviar"},
        ]
        self.assertIs(assignment_target(rows, "assignment-open", "Asignaciones"), rows[2])
        duplicate = {**rows[3], "node_index": 15, "ancestors": [14]}
        ambiguous = [*rows, {**rows[2], "node_index": 14}, duplicate]
        self.assertIsNone(assignment_target(ambiguous, "assignment-open", "Asignaciones"))
        self.assertIsNone(assignment_target([
            *rows, {"resource_id": "assignment-open", "enabled": False}
        ], "assignment-open", "Asignaciones"))

    def test_native_page_fallback_requires_real_data_or_resolved_empty_state(self):
        from gway_remote.android_rc_acceptance import assignment_page_ready
        def rows(*texts):
            return [{"text": t} for t in texts]
        self.assertFalse(assignment_page_ready(rows("Disponibles")))
        self.assertFalse(assignment_page_ready(rows("Enviar")))
        self.assertTrue(assignment_page_ready(rows("No hay issues disponibles.")))
        self.assertTrue(assignment_page_ready(rows("arthexis/gway-wire#48", "Enviar")))
        self.assertFalse(assignment_page_ready(rows(
            "arthexis/gway-wire#48", "Enviar", "No se pudieron cargar los issues disponibles.")))

    def test_native_receipt_contents_disambiguate_tabs_without_selected_flag(self):
        from gway_remote.android_rc_acceptance import assignment_receipt_view
        def rows(*extra):
            return [{"text": t} for t in ("Historial reciente del nodo conectado", *extra)]
        instant = "2026-12-04T15:11:45Z"
        active = "Released · " + instant
        finished = "Completed · " + instant
        self.assertEqual(assignment_receipt_view(rows(active)), "active")
        self.assertEqual(assignment_receipt_view(rows(finished)), "finished")
        self.assertEqual(assignment_receipt_view(rows("Sin registros confirmados.")), "empty")
        self.assertIsNone(assignment_receipt_view(rows(finished, active)))
        self.assertIsNone(assignment_receipt_view(rows("No se pudo consultar el historial de este nodo.", finished)))
        self.assertIsNone(assignment_receipt_view([{"text": finished}]))

    def test_visible_native_tab_row_is_only_accepted_inside_expanded_panel(self):
        from gway_remote.android_rc_acceptance import assignment_target
        rows = [
            {"text": "Ocultar asignaciones", "bounds": "[120,1029][519,1089]"},
            {"text": "Enviados y en curso", "bounds": "[252,1209][627,1269]", "enabled": True},
            {"text": "Terminados", "bounds": "[723,1209][950,1269]", "enabled": True},
        ]
        self.assertIs(assignment_target(rows, "assignment-tab-finished", "Terminados"), rows[2])
        self.assertIsNone(assignment_target(rows[1:], "assignment-tab-finished", "Terminados"))
        self.assertIsNone(assignment_target([*rows, rows[2]], "assignment-tab-finished", "Terminados"))
        rows[2]["bounds"] = "[723,1500][950,1560]"
        self.assertIsNone(assignment_target(rows, "assignment-tab-finished", "Terminados"))

    def test_only_read_controls_are_used_and_available_load_must_resolve(self):
        from unittest.mock import Mock
        from gway_remote.android_rc_acceptance import PhysicalSmoke

        def tree(tab=None, *, loaded=False, error=False):
            rows = [{"resource_id": "assignment-open", "enabled": True}]
            if tab:
                rows.extend({"resource_id": "assignment-tab-" + name, "enabled": True,
                             "selected": name == tab} for name in ("active", "finished", "available"))
            if loaded:
                rows.append({"resource_id": "assignment-available-loaded"})
            if error:
                rows.append({"resource_id": "assignment-available-error"})
            return {"elements": rows}

        for error in (False, True):
            with self.subTest(error=error):
                probe = PhysicalSmoke.__new__(PhysicalSmoke)
                probe.observe_assignments = Mock(return_value=tree())
                probe.on_screen = Mock(return_value=True)
                probe.tap_assignment = Mock()
                states = iter([tree("active"), tree("finished"),
                               tree("available", loaded=True, error=error)])

                def checked(predicate):
                    state = next(states)
                    if not predicate(state):
                        raise ValueError("physical_observation_unconfirmed")
                    return state

                probe.wait_assignments = checked
                if error:
                    with self.assertRaisesRegex(ValueError, "assignment_available_page_unconfirmed"):
                        probe.check_current_assignments()
                else:
                    probe.check_current_assignments()
                self.assertEqual([call.args for call in probe.tap_assignment.call_args_list], [
                    ("assignment-open", "Asignaciones"),
                    ("assignment-tab-finished", "Terminados"),
                    ("assignment-tab-available", "Disponibles"),
                ])
