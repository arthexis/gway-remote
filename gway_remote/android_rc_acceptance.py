"""Candidate-bound physical evidence. No secrets, customer text or raw trees in receipts."""
import re
import time
from gway_remote.android_release_candidate import PACKAGE, SignedArtifact, require
from gway_remote.android_rc_health import MENU, CLOSE_MENU, _snapshot, _point, fresh_health

WORKFLOW = "android-release-candidate-accept.yml"
SMOKE_CHECKS = ("health", "home", "updates", "opportunities", "liturgia_today",
                "quotation_list", "deployment_controls_visible", "feed_view")
SCREEN_ROUTES = ("system", "csms", "agent-ops", "deployments", "odoo-opportunities",
                 "odoo-quotations", "liturgia", "settings")
FULL_CHECKS = frozenset(SMOKE_CHECKS + (
    "opportunity_refresh_and_stale", "opportunity_consent_and_copy_contract",
    "liturgia_reader_search_comparison", "liturgia_local_library_and_errors",
    "quotation_pdf_and_refresh", "feed_read_and_failure", "navigation_and_scope", "deployment_confirmation",
    "exact_source_ci_and_compose",
))


def tagged_rows(rows, tag):
    return [row for row in rows if row.get("resource_id") == tag]


def tagged_control_ready(rows, tag):
    matches = tagged_rows(rows, tag)
    return len(matches) == 1 and matches[0].get("enabled") is True


ASSIGNMENT_LABELS = {
    "active": "Enviados y en curso", "finished": "Terminados", "available": "Disponibles",
}


def _bounds(row):
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", row.get("bounds", ""))
    return tuple(map(int, match.groups())) if match else None


ACTIVE_ASSIGNMENT_STATES = frozenset({
    "Requested", "Accepted", "Released", "Waiting for quota",
    "Waiting for external receipt", "Resume queued", "Resume outcome unconfirmed",
    "Waiting for continuation", "Report status unknown", "Not found",
})
FINISHED_ASSIGNMENT_STATES = frozenset({"Completed", "Failed", "Interrupted"})


def assignment_receipt_view(rows):
    texts = {r.get("text") or "" for r in rows}
    if ("Historial reciente del nodo conectado" not in texts
            or "No se pudo consultar el historial de este nodo." in texts):
        return None
    states = {m[1] for t in texts if (m := re.fullmatch(
        r"([A-Za-z ]+) · \d{4}-\d{2}-\d{2}T[0-9:.]+Z", t))}
    if states and states <= ACTIVE_ASSIGNMENT_STATES:
        return "active"
    if states and states <= FINISHED_ASSIGNMENT_STATES:
        return "finished"
    if not states and "Sin registros confirmados." in texts:
        return "empty"
    return None


def assignment_tab_row(rows):
    """Two or more unambiguous visible tabs on the same strip, below the opener."""
    opener = [r for r in rows if r.get("text") == "Ocultar asignaciones" and _bounds(r)]
    if len(opener) != 1:
        return ()
    tabs = [r for r in rows if r.get("text") in ASSIGNMENT_LABELS.values()
            and r.get("enabled") is True and _bounds(r)]
    if len(tabs) < 2 or len({r["text"] for r in tabs}) != len(tabs):
        return ()
    boxes = sorted(_bounds(r) for r in tabs)
    if not (max(b[1] for b in boxes) < min(b[3] for b in boxes)
            and all(a[2] <= b[0] for a, b in zip(boxes, boxes[1:]))
            and min(b[1] for b in boxes) > _bounds(opener[0])[3]):
        return ()
    return tabs


def assignment_target(rows, tag, label):
    # Prefer the exact resource ID. A duplicate or disabled exact ID must
    # never fall through to another control.
    tagged = tagged_rows(rows, tag)
    if tagged:
        return tagged[0] if len(tagged) == 1 and tagged[0].get("enabled") is True else None
    # Some versions of UiAutomator export only child text for Compose
    # controls. Select the unique clickable ancestor, not an equal header.
    indexed = {row["node_index"]: row for row in rows if type(row.get("node_index")) is int}
    matches = {}
    for leaf in rows:
        if leaf.get("text") != label or leaf.get("enabled") is not True:
            continue
        control = next((r for r in (leaf, *(indexed.get(n, {}) for n in leaf.get("ancestors", ())))
                        if r.get("clickable") is True), None)
        if not control or control.get("enabled") is not True or control.get("resource_id", "").startswith("rc-"):
            continue
        box, text_box = _bounds(control), _bounds(leaf)
        if not box or not text_box or not (box[0] <= text_box[0] < text_box[2] <= box[2]
                                          and box[1] <= text_box[1] < text_box[3] <= box[3]):
            continue
        matches[control["node_index"]] = control
    if matches:
        return next(iter(matches.values())) if len(matches) == 1 else None
    if tag in ("assignment-tab-active", "assignment-tab-finished", "assignment-tab-available"):
        titles = [r for r in assignment_tab_row(rows) if r.get("text") == label]
        return titles[0] if len(titles) == 1 else None
    return None


def assignment_page_ready(rows):
    if tagged_rows(rows, "assignment-available-error"):
        return False
    if len(tagged_rows(rows, "assignment-available-loaded")) == 1:
        return True
    texts = {r.get("text") or "" for r in rows}
    if any(t.startswith(("No se pudieron cargar", "No se pudo cargar")) for t in texts):
        return False
    # The visible empty state is emitted only after the page resolves.
    if "No hay issues disponibles." in texts:
        return True
    issue = any(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[0-9]+", t) for t in texts)
    return (issue and "Enviar" in texts) or "Cargar más" in texts


def verify_deployment_guard(tree):
    # UiAutomator's child text labels remain enabled even on a disabled
    # Compose button. Only the explicit parent semantics prove the guard.
    submits = tagged_rows(tree["elements"], "rc-deploy-submit")
    confirms = tagged_rows(tree["elements"], "rc-deploy-confirm")
    require(len(submits) == len(confirms) == 1
            and submits[0].get("enabled") is False
            and confirms[0].get("checkable") is True
            and confirms[0].get("checked") is False,
            "deployment_guard_unverified")


class PhysicalSmoke:
    """Fixed read-only actions inside the reviewed hardware workflow/device lease."""
    def __init__(self, device, serial, *, pause=time.sleep):
        self.device, self.serial, self.pause = device, serial, pause
        self.rotation = device.screen_state(serial).get("rotation")
        self.dimensions = device.size(serial)
        require(type(self.rotation) is int, "screen_rotation_unknown")

    def observe(self):
        return _snapshot(self.device, self.serial, self.rotation, self.dimensions)

    def wait(self, predicate, *, app_controls=False):
        for _ in range(8):
            tree = (_snapshot(self.device, self.serial, self.rotation, self.dimensions,
                              include_app_controls=True) if app_controls else self.observe())
            if predicate(tree):
                return tree
            self.pause(1)
        raise ValueError("physical_observation_unconfirmed")

    @staticmethod
    def has(tree, text):
        return any(r.get("text") == text for r in tree["elements"])

    def tap(self, field, value, *, first=False):
        def target(tree):
            rows = [r for r in tree["elements"] if r.get(field) == value and r.get("enabled") is True]
            require(bool(rows) and (first or len(rows) == 1), "physical_target_ambiguous")
            points = [_point(r, self.dimensions) for r in rows]
            require(len({(p["x"], p["y"]) for p in points}) == len(points), "physical_target_ambiguous")
            return min(points, key=lambda p: (p["y"], p["x"])) if first else points[0]
        point = target(self.observe())
        require(point == target(self.observe()), "physical_target_moved")
        require(self.device.serial() == self.serial, "usb_identity_changed")
        self.device.adb(self.serial, "shell", "input", "tap", point["x"], point["y"])
        self.pause(0.4)

    def drawer_scroll(self, down):
        tree = self.observe()
        rows = tree["elements"]
        known = ("System", "Nodos", "Cotizaciones", "Deployments", "Despliegues",
                 "MCP Access", "Liturgia", "GitHub Health", "Asignaciones", "OCPP CSMS")
        require(any(row.get("description") == CLOSE_MENU for row in rows)
                and sum(self.has(tree, n) for n in known) >= 2, "drawer_unconfirmed")
        w, h = self.dimensions
        x, top, bottom = w*2//5, h*3//10, h*8//10
        require(self.device.serial() == self.serial, "usb_identity_changed")
        self.device.adb(self.serial, "shell", "input", "swipe", x,
                        bottom if down else top, x, top if down else bottom, 450)
        self.pause(0.4)

    def navigate(self, label, header):
        self.tap("description", MENU)
        for direction in (None, False, True, True):
            if direction is not None:
                self.drawer_scroll(direction)
            tree = self.observe()
            if self.has(tree, label):
                self.tap("text", label)
                return self.wait(lambda t: self.has(t, header) and
                                 any(r.get("description") == MENU for r in t["elements"]))
        raise ValueError("physical_module_not_visible")

    def on_screen(self, tree, route):
        rows = tree["elements"]
        return (tagged_control_ready(rows, "rc-screen-" + route)
                and any(row.get("description") == MENU for row in rows)
                and not any(row.get("description") == CLOSE_MENU for row in rows))

    def liturgia_today_ready(self, tree):
        """Verify the resolved Today view and its DHH affordance without opening it."""
        if (not self.on_screen(tree, "liturgia") or not self.has(tree, "Hoy")
                or not self.has(tree, "Leer en DHH")):
            return False
        rows = tree["elements"]

        def unique_control(description):
            return sum(row.get("description") == description
                       and row.get("enabled") is True for row in rows) == 1

        if not (unique_control("Día anterior") and unique_control("Volver a hoy")):
            return False
        # A failed request isn't the same as a resolved day without usable references.
        if self.has(tree, "Lecturas no disponibles."):
            return False
        tags = ("rc-liturgia-dhh-complete", "rc-liturgia-dhh-partial", "rc-liturgia-dhh-disabled")
        buttons = [r for r in rows if r.get("resource_id") in tags]
        if len(buttons) > 1:
            return False
        omitted_prefix = "Se omiten lecturas sin referencias DHH verificadas: "
        reasons = {
            "Las referencias están desactualizadas. Actualiza para consultar.",
            "Las lecturas de este día no están disponibles.",
            "El formulario seleccionado no está disponible.",
            "No hay referencias DHH verificadas para abrir.",
        }
        omitted = [r for r in rows if r.get("resource_id") == "rc-liturgia-dhh-omitted"
                   or (r.get("text") or "").startswith(omitted_prefix)]
        unavailable = [r for r in rows if r.get("resource_id") == "rc-liturgia-dhh-unavailable"
                       or r.get("text") in reasons]
        if buttons:
            button = buttons[0]
            state = button["resource_id"]
        else:
            # On older UiAutomator, Compose may export only the label and a
            # separate native button. Never treat the label itself as enabled.
            labels = [r for r in rows if r.get("text") == "Leer en DHH"]
            if len(labels) != 1 or sum((r.get("text") or "").endswith(" (hoy)") for r in rows) != 1:
                return False
            label = labels[0]
            indexed = {r["node_index"]: r for r in rows if type(r.get("node_index")) is int}
            button = next((r for r in (label, *(indexed.get(i, {}) for i in label.get("ancestors", ())))
                           if r.get("clickable") is True or r.get("class") == "android.widget.Button"), None)
            if not button or button.get("resource_id") or button.get("scrollable") is True:
                return False
            box, label_box = _bounds(button), _bounds(label)
            if not box or not label_box or not (
                0 <= box[0] <= label_box[0] < label_box[2] <= box[2] <= self.dimensions[0]
                and 0 <= box[1] <= label_box[1] < label_box[3] <= box[3] <= self.dimensions[1]
            ):
                return False
            if button.get("enabled") is False and button.get("class") == "android.widget.Button":
                state = tags[2]
            elif button.get("enabled") is True and button.get("clickable") is True:
                state = tags[1] if omitted else tags[0]
            else:
                return False
        if state == tags[0]:
            return button.get("enabled") is True and not omitted and not unavailable
        if state == tags[1]:
            return (button.get("enabled") is True and not unavailable and len(omitted) == 1
                    and (omitted[0].get("text") or "").startswith(omitted_prefix))
        return (button.get("enabled") is False and not omitted and len(unavailable) == 1
                and unavailable[0].get("text") in reasons)

    def navigate_current(self, route):
        require(route in ("home", *SCREEN_ROUTES), "physical_route_unapproved")
        tag = "rc-nav-" + route
        self.tap("description", MENU)
        for direction in (None, False, True, True):
            if direction is not None:
                self.drawer_scroll(direction)
            tree = self.observe()
            if (any(row.get("description") == CLOSE_MENU for row in tree["elements"])
                    and tagged_control_ready(tree["elements"], tag)):
                self.tap("resource_id", tag)
                return self.wait(lambda t: self.on_screen(t, route))
        raise ValueError("physical_module_not_visible")

    def home_feed(self):
        def has_feed(tree):
            return any(self.has(tree, title) for title in ("Actividad reciente", "Activity Feed"))

        def ready(tree):
            rows = tree["elements"]
            unavailable = {"Acceso al feed no autorizado", "Activity Feed aún no habilitado",
                           "Historial offline", "Feed no disponible", "Actividad reciente no disponible",
                           "Actividad reciente aún no habilitada",
                           "Configura la API Key y el endpoint HTTPS desde el menú lateral."}
            if any(row.get("text") in unavailable for row in rows):
                return False  # transient offline cache is not a successful live observation
            return (has_feed(tree)
                    and (tagged_control_ready(rows, "rc-feed-ready")
                         or tagged_control_ready(rows, "rc-feed-refresh")))
        # This probe only views the Home feed; never mark a real item read.
        tree = self.observe()
        if not has_feed(tree):
            self.scroll_home(down=True)
            self.wait(ready)
            self.scroll_home(down=False)
        else:
            self.wait(ready)
        self.wait(lambda t: self.has(t, "Actualizaciones") or
                      any(r.get("description") == "Actualizaciones" for r in t["elements"]))

    def scroll_home(self, *, down):
        tree = self.observe()
        require(self.has(tree, "Inicio") and any(r.get("description") == MENU for r in tree["elements"]),
                "home_screen_unconfirmed")
        w, h = self.dimensions
        x, top, bottom = w*2//3, h*3//10, h*8//10
        require(self.device.serial() == self.serial, "usb_identity_changed")
        self.device.adb(self.serial, "shell", "input", "swipe", x,
                        bottom if down else top, x, top if down else bottom, 450)
        self.pause(0.4)

    def check_current_deployments(self):
        tag = "rc-deploy-node-gway-001"
        def ready(tree):
            return (len(tagged_rows(tree["elements"], "rc-deploy-submit")) == 1
                    and (len(tagged_rows(tree["elements"], tag)) == 1
                         or self.has(tree, "Sin destinos para este repositorio")))
        state = self.wait(ready)
        choices = tagged_rows(state["elements"], tag)
        if choices:
            choice = choices[0]
            require(choice.get("checkable") is True, "deployment_destination_unverified")
            if choice.get("checked") is True:
                self.tap("resource_id", tag)
                self.wait(lambda t: len(tagged_rows(t["elements"], tag)) == 1 and
                          tagged_rows(t["elements"], tag)[0].get("checked") is False and
                          not tagged_control_ready(t["elements"], "rc-deploy-submit"))
                self.tap("resource_id", tag)
                self.wait(lambda t: len(tagged_rows(t["elements"], tag)) == 1 and
                          tagged_rows(t["elements"], tag)[0].get("checked") is True)
                return
        require(tagged_rows(state["elements"], "rc-deploy-submit")[0].get("enabled") is False,
                "deployment_guard_unverified")

    def observe_assignments(self):
        return _snapshot(self.device, self.serial, self.rotation, self.dimensions,
                         include_app_controls=True)

    def assignment_control(self, tree, tag, label):
        if not self.on_screen(tree, "agent-ops"):
            return None
        return assignment_target(tree["elements"], tag, label)

    def tap_assignment(self, tag, label):
        first = self.assignment_control(self.observe_assignments(), tag, label)
        require(first is not None, "assignment_control_unconfirmed")
        point = _point(first, self.dimensions)
        again = self.assignment_control(self.observe_assignments(), tag, label)
        require(again is not None and _point(again, self.dimensions) == point,
                "physical_target_moved")
        require(self.device.serial() == self.serial, "usb_identity_changed")
        self.device.adb(self.serial, "shell", "input", "tap", point["x"], point["y"])
        self.pause(0.4)

    def wait_assignments(self, predicate):
        for _ in range(8):
            tree = self.observe_assignments()
            if predicate(tree):
                return tree
            self.pause(1)
        raise ValueError("physical_observation_unconfirmed")

    def reveal_assignment_tabs(self, tree):
        rows = tree["elements"]
        labels = assignment_tab_row(rows)
        by_index = {r.get("node_index"): r for r in rows if type(r.get("node_index")) is int}
        require(self.on_screen(tree, "agent-ops") and len(labels) >= 2, "assignment_tab_strip_unconfirmed")
        common = set(labels[0].get("ancestors", ()))
        for r in labels[1:]:
            common.intersection_update(r.get("ancestors", ()))
        containers = [by_index[i] for i in common if by_index.get(i, {}).get("scrollable") is True]
        # Nearest shared horizontal container, not the module's vertical list.
        box = next((_bounds(by_index[i]) for i in labels[0].get("ancestors", ())
                    if by_index.get(i) in containers), None)
        w, h = self.dimensions
        if not box or box[2]-box[0] <= 2*(box[3]-box[1]):
            # Some dumps do not expose the scroll container at all. The
            # validated visible label row still bounds a safe horizontal swipe.
            x1, y1 = min(_bounds(r)[0] for r in labels), max(_bounds(r)[1] for r in labels)
            x2, y2 = max(_bounds(r)[2] for r in labels), min(_bounds(r)[3] for r in labels)
        else:
            x1, y1, x2, y2 = box
        require(0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h and x2-x1 > 2*(y2-y1),
                "assignment_tab_strip_unconfirmed")
        require(self.device.serial() == self.serial, "usb_identity_changed")
        self.device.adb(self.serial, "shell", "input", "swipe", x1 + 4 * (x2-x1)//5, (y1+y2)//2,
                        x1 + (x2-x1)//5, (y1+y2)//2, 450)
        self.pause(0.4)

    def check_current_assignments(self):
        """Exercise only visible receipt tabs and data; never send a GitHub issue."""
        def selected(tree, tab):
            row = self.assignment_control(tree, "assignment-tab-" + tab, ASSIGNMENT_LABELS[tab])
            return row is not None and row.get("selected") is True

        opened = False
        for attempt in range(4):
            tree = self.observe_assignments()
            require(self.on_screen(tree, "agent-ops"), "assignment_screen_unconfirmed")
            active = self.assignment_control(tree, "assignment-tab-active", ASSIGNMENT_LABELS["active"])
            if active is not None:
                # Reopening the route may preserve an expanded section.
                if not selected(tree, "active") and assignment_receipt_view(tree["elements"]) != "active":
                    self.tap_assignment("assignment-tab-active", ASSIGNMENT_LABELS["active"])
                break
            if self.assignment_control(tree, "assignment-open", "Asignaciones") is not None:
                self.tap_assignment("assignment-open", "Asignaciones")
                opened = True
                break
            require(attempt < 3, "assignment_toggle_not_visible")
            w, h = self.dimensions
            require(self.device.serial() == self.serial, "usb_identity_changed")
            self.device.adb(self.serial, "shell", "input", "swipe", w * 3 // 4,
                            h * 3 // 4, w * 3 // 4, h * 2 // 5, 450)
            self.pause(0.4)

        def receipt_view(t):
            if self.on_screen(t, "agent-ops") and self.has(t, "Ocultar asignaciones"):
                return assignment_receipt_view(t["elements"])
            return None

        active = self.wait_assignments(lambda t: selected(t, "active") or receipt_view(t) == "active"
                                       or (opened and receipt_view(t) == "empty"))
        was_nonempty = receipt_view(active) == "active"
        self.tap_assignment("assignment-tab-finished", ASSIGNMENT_LABELS["finished"])
        tree = self.wait_assignments(lambda t: selected(t, "finished") or receipt_view(t) == "finished"
                                     or (was_nonempty and receipt_view(t) == "empty"))
        if self.assignment_control(tree, "assignment-tab-available", ASSIGNMENT_LABELS["available"]) is None:
            self.reveal_assignment_tabs(tree)
        self.tap_assignment("assignment-tab-available", ASSIGNMENT_LABELS["available"])
        try:
            self.wait_assignments(lambda t: self.on_screen(t, "agent-ops")
                                  and assignment_page_ready(t["elements"])
                                  and (selected(t, "available") or (self.has(t, "Ocultar asignaciones")
                                       and not self.has(t, "Historial reciente del nodo conectado"))))
        except ValueError as exc:
            if str(exc) != "physical_observation_unconfirmed":
                raise
            raise ValueError("assignment_available_page_unconfirmed") from exc

    def run_current(self, candidate):
        """V2 layout: visit every drawer route and the two moved subpages.
        The unchanged receipt shape retains legacy promotion compatibility;
        'home' now also requires the complete route walk for tagged builds."""
        checks = {"health": "pass"}
        home = self.navigate_current("home")
        require(self.has(home, "Versión instalada: " + candidate.version_name), "home_version_unverified")
        self.home_feed()
        checks["feed_view"] = "pass"
        self.tap("description", "Actualizaciones")
        self.wait(lambda t: self.on_screen(t, "app-update") and self.has(t, "Volver a Inicio"))
        self.tap("text", "Volver a Inicio")
        self.wait(lambda t: self.on_screen(t, "home"))
        checks["updates"] = "pass"

        for route in SCREEN_ROUTES:
            self.navigate_current(route)
            if route == "system":
                self.wait(lambda t: self.has(t, "Estado del nodo"))
                self.tap("text", "Enviar notificación")
                self.wait(lambda t: self.has(t, "LCD · Línea 1") and self.has(t, "Cancelar"))
                self.tap("text", "Cancelar")
                self.wait(lambda t: self.on_screen(t, "system"))
            elif route == "agent-ops":
                self.check_current_assignments()
            elif route == "deployments":
                self.check_current_deployments()
                checks["deployment_controls_visible"] = "pass"
            elif route == "odoo-opportunities":
                self.wait(lambda t: self.on_screen(t, "odoo-opportunities"))
                checks["opportunities"] = "pass"
            elif route == "odoo-quotations":
                self.wait(lambda t: self.has(t, "Folio o cliente"))
                checks["quotation_list"] = "pass"
            elif route == "liturgia":
                self.wait(self.liturgia_today_ready, app_controls=True)
                checks["liturgia_today"] = "pass"
            elif route == "settings":
                self.wait(lambda t: tagged_control_ready(t["elements"], "rc-api-health"))
                self.tap("text", "Medir rendimiento")
                self.wait(lambda t: self.on_screen(t, "benchmark") and self.has(t, "Volver a Configuración"))
                self.tap("text", "Volver a Configuración")
                self.wait(lambda t: self.on_screen(t, "settings"))
        self.navigate_current("home")
        checks["home"] = "pass"
        return checks

    def run(self, candidate, *, require_current=False):
        checks = {}
        require(fresh_health(self.device, self.serial, pause=self.pause), "health_unverified")
        if self.on_screen(self.observe(), "settings"):
            return self.run_current(candidate)
        require(not require_current, "published_screen_catalog_unverified")
        checks["health"] = "pass"
        home = self.navigate("Inicio", "Inicio")
        require(self.has(home, "Versión instalada: " + candidate.version_name), "home_version_unverified")
        checks["home"] = "pass"
        self.home_feed()
        checks["feed_view"] = "pass"
        tree = self.observe()
        field = "description" if any(r.get("description") == "Actualizaciones" for r in tree["elements"]) else "text"
        self.tap(field, "Actualizaciones")
        updates = self.wait(lambda t: self.has(t, "Actualizaciones de la aplicación"))
        require(not self.has(updates, "Comprobar actualizaciones"), "legacy_update_control")
        checks["updates"] = "pass"
        self.navigate("Oportunidades", "Oportunidades · Odoo")
        self.wait(lambda t: self.has(t, "Copiar datos"))
        self.tap("text", "Copiar datos", first=True)
        dialog = self.wait(lambda t: self.has(t, "Cerrar"))
        copies = [r.get("description") for r in dialog["elements"]
                  if (r.get("description") or "").startswith("Copiar línea ")]
        require(sorted(copies) == ["Copiar línea "+str(i) for i in range(1,6)], "copy_controls_unverified")
        self.tap("text", "Cerrar")
        self.wait(lambda t: not self.has(t, "Cerrar") and self.has(t, "Oportunidades · Odoo"))
        checks["opportunities"] = "pass"
        self.navigate("Cotizaciones", "Cotizaciones · Odoo")
        import re
        self.wait(lambda t: any(re.fullmatch(r"S[0-9]{4,}", r.get("text") or "") for r in t["elements"]))
        checks["quotation_list"] = "pass"
        self.navigate("Deployments", "Deployments")
        controls = self.wait(lambda t: self.has(t, "Confirm deployment of all repositories") and self.has(t, "Deploy all"))
        verify_deployment_guard(controls)
        checks["deployment_controls_visible"] = "pass"
        self.navigate("Liturgia", "Lecturas, Biblia y búsqueda")
        self.wait(lambda t: (self.has(t, "Esta edición solo tiene referencias disponibles para consulta remota.")
                  and any((r.get("text") or "").startswith("Cobertura: ") for r in t["elements"]))
                  or (self.has(t, "Hoy") and self.has(t, "Leer en DHH")))
        checks["liturgia_today"] = "pass"
        return checks


def identity(ledger, candidate):
    state = ledger.read(candidate.candidate_id)
    signed = state.get("signed", {})
    artifact = SignedArtifact(candidate, signed["apk_sha256"], signed["certificate_sha256"],
                              signed["artifact_id"], signed["run_id"])
    chain = ledger.consecutive_upgrade_health(candidate)
    require(chain is not None, "consecutive_upgrade_health_missing")
    return artifact


def published_identity(ledger, candidate, gate):
    """Post-publication smoke is not an upgrade-chain or promotion receipt."""
    from gway_remote.android_rc_promotion import verify_release_asset
    state = ledger.read(candidate.candidate_id)
    signed = state.get("signed", {})
    published = state.get("published", {})
    artifact = SignedArtifact(candidate, signed["apk_sha256"], signed["certificate_sha256"],
                              signed["artifact_id"], signed["run_id"])
    tag = f"android-v{candidate.version_name}"
    require(published.get("tag") == tag and published.get("source_sha") == candidate.source_sha
            and published.get("apk_sha256") == artifact.apk_sha256
            and published.get("certificate_sha256") == artifact.certificate_sha256
            and published.get("review_sign_run") == artifact.signing_run_id,
            "published_candidate_unverified")
    release = gate.api("releases/tags/" + tag)
    require(release.get("id") == published.get("release_id")
            and gate.api("commits/" + tag).get("sha") == candidate.source_sha,
            "published_release_identity_mismatch")
    verify_release_asset(artifact, release, draft=False, acceptance_run=None,
                         review_sign_run=artifact.signing_run_id,
                         **({"lab_install_run": published["lab_install_run"]} if "lab_install_run" in published else {}))
    return artifact


def validate_run(candidate, run_id, gate, *, completed, revision=None):
    require(type(run_id) is int and run_id > 0, "invalid_run_id")
    revision = revision or candidate.source_sha
    require(gate.api("branches/main")["commit"]["sha"] == revision, "candidate_superseded")
    require(gate.api(f"git/commits/{candidate.source_sha}")["tree"]["sha"] == candidate.source_tree,
            "source_tree_mismatch")
    run = gate.api(f"actions/runs/{run_id}")
    gate.verify_run_identity(run, WORKFLOW, run_id, "workflow_dispatch", revision)
    require(run.get("run_attempt") == 1 and (run.get("actor") or {}).get("login") == gate.OWNER
            and (run.get("triggering_actor") or {}).get("login") == gate.OWNER
            and run.get("status") == ("completed" if completed else "in_progress")
            and (not completed or run.get("conclusion") == "success"), "acceptance_run_unverified")


def verify_installed(artifact, evidence):
    require(evidence.get("package") == PACKAGE and evidence.get("version_code") == artifact.candidate.version_code
            and evidence.get("apk_sha256") == artifact.apk_sha256
            and evidence.get("certificate_sha256") == artifact.certificate_sha256, "installed_identity_mismatch")


def validate_smoke_receipt(receipt, artifact, run_id):
    expected = {"schema":1, "scope":"authenticated_smoke_v1", "status":"smoke_passed",
                "candidate_id":artifact.candidate.candidate_id, "source_sha":artifact.candidate.source_sha,
                "source_tree":artifact.candidate.source_tree, "version_code":artifact.candidate.version_code,
                "apk_sha256":artifact.apk_sha256, "certificate_sha256":artifact.certificate_sha256,
                "artifact_id":artifact.artifact_id, "run_id":run_id, "device":"gway-001",
                "checks":dict.fromkeys(SMOKE_CHECKS,"pass"), "installed_unchanged":True,
                "canary_unchanged":True, "screen_restored":True, "publication_admission":False}
    require(receipt == expected, "smoke_receipt_mismatch")
    return expected


def smoke_receipt(artifact, run_id, checks):
    return {"schema":1, "scope":"authenticated_smoke_v1", "status":"smoke_passed",
            "candidate_id":artifact.candidate.candidate_id, "source_sha":artifact.candidate.source_sha,
            "source_tree":artifact.candidate.source_tree, "version_code":artifact.candidate.version_code,
            "apk_sha256":artifact.apk_sha256, "certificate_sha256":artifact.certificate_sha256,
            "artifact_id":artifact.artifact_id, "run_id":run_id, "device":"gway-001",
            "checks":checks, "installed_unchanged":True, "canary_unchanged":True,
            "screen_restored":True, "publication_admission":False}


def execute_smoke(ledger, candidate, run_id, gate, *, revision=None, published=False,
                  published_installer=None):
    import socket
    from gway_remote.android_canary_certificate import installed_evidence
    from gway_remote.android_canary_install import CANARY
    from gway_remote.mcp_android import Device, _device_session
    from gway_remote.android_execution_contract import budget
    from gway_remote.android_rc_health import restore_sleep
    require(socket.gethostname().split(".")[0] == "gway-001", "wrong_device")
    validate_run(candidate, run_id, gate, completed=False, revision=revision)
    artifact = published_identity(ledger, candidate, gate) if published else identity(ledger, candidate)
    require(published_installer is None or published, "published_install_scope_required")
    with _device_session():
        device = Device()
        serial = device.serial()
        initial = device.screen_state(serial)
        require(initial.get("locked") is False and type(initial.get("screen_on")) is bool,
                "screen_not_safe")
        canary = installed_evidence(CANARY)
        operation = None
        try:
            if published_installer is not None:
                operation = published_installer(artifact, device, serial, run_id)
                require(installed_evidence(CANARY) == canary, "canary_identity_changed")
            before = installed_evidence(PACKAGE)
            verify_installed(artifact, before)
            with budget(seconds=570):
                device.wake_if_needed(serial=serial)
                checks = PhysicalSmoke(device, serial).run(candidate, require_current=published)
        finally:
            if initial["screen_on"] is False:
                require(restore_sleep(device, serial), "sleep_restore_unverified")
        require(device.serial() == serial and device.screen_state(serial).get("screen_on") == initial["screen_on"],
                "screen_restore_unverified")
        require(installed_evidence(PACKAGE) == before and installed_evidence(CANARY) == canary,
                "installed_identity_changed")
        validate_run(candidate, run_id, gate, completed=False, revision=revision)
        receipt = validate_smoke_receipt(smoke_receipt(artifact, run_id, checks), artifact, run_id)
        if published:
            return {**receipt, "scope": "published_navigation_v1", "status": "passed",
                    "release_tag": f"android-v{candidate.version_name}",
                    **({"installation": operation} if operation is not None else {}),
                    "screens": ["home", "app-update", "benchmark", *SCREEN_ROUTES, "node-notification-form"]}
        return receipt



def full_receipt(artifact, run_id, smoke, hosted):
    """Combine verified physical observations and exact-source synthetic contracts.

    The receipt identifies both scopes; fixture failures cannot be waived by a
    successful physical smoke test, and hosted tests do not imply live writes.
    """
    from gway_remote.android_rc_contracts import GROUPS
    validate_smoke_receipt(smoke, artifact, run_id)
    require(set(hosted) == {"ci_run", "compose_run", "build_run",
                           "contract_artifact_id", "hosted_groups"}
            and all(type(hosted[k]) is int and hosted[k] > 0 for k in
                    ("ci_run", "compose_run", "build_run", "contract_artifact_id"))
            and len({hosted["ci_run"], hosted["compose_run"], hosted["build_run"], run_id}) == 4
            and hosted["hosted_groups"] == dict.fromkeys(GROUPS, "pass"),
            "hosted_contract_evidence_mismatch")
    checks = {**smoke["checks"], **hosted["hosted_groups"], "exact_source_ci_and_compose": "pass"}
    require(checks == dict.fromkeys(FULL_CHECKS, "pass"), "full_acceptance_checks_missing")
    return {**smoke, "scope":"authenticated_full_v1", "status":"passed", "checks":checks,
            "physical_checks":smoke["checks"], "hosted_evidence":hosted}


def execute_full(ledger, candidate, run_id, gate, *, ci_run, compose_run,
                 revision=None, revision_ci_run=None, backend_run=None):
    from gway_remote.android_rc_contracts import reconcile
    from gway_remote.android_release_candidate import compatible_revision
    compatibility = None
    if revision_ci_run is not None or backend_run is not None:
        compatibility = compatible_revision(candidate, revision, gate,
            revision_ci_run=revision_ci_run, backend_run=backend_run)
    else:
        require(revision in (None, candidate.source_sha), "compatible_evidence_missing")
    validate_run(candidate, run_id, gate, completed=False, revision=revision)
    artifact = identity(ledger, candidate)
    build_run = ledger.read(candidate.candidate_id)["built"]["run_id"]
    hosted = reconcile(gate, candidate, ci_run=ci_run, compose_run=compose_run, build_run=build_run)
    smoke = execute_smoke(ledger, candidate, run_id, gate, revision=revision)
    validate_run(candidate, run_id, gate, completed=False, revision=revision)
    result = full_receipt(artifact, run_id, smoke, hosted)
    if compatibility is not None:
        require(compatible_revision(candidate, revision, gate, revision_ci_run=revision_ci_run,
                    backend_run=backend_run) == compatibility, "backend_revision_moved")
        result["compatibility"] = compatibility
    return result


def reconcile_smoke(ledger, candidate, run_id, gate):
    import json
    import tempfile
    from pathlib import Path
    validate_run(candidate, run_id, gate, completed=True)
    artifact = identity(ledger, candidate)
    name = f"android-rc-smoke-{run_id}"
    listing = gate.api(f"actions/runs/{run_id}/artifacts?per_page=100")
    rows = listing["artifacts"]
    require(listing.get("total_count") == len(rows), "incomplete_artifact_listing")
    matches = [a for a in rows if a.get("name") == name]
    require(len(matches) == 1 and matches[0].get("expired") is False, "receipt_artifact_unavailable")
    meta = gate.api(f"actions/artifacts/{matches[0]['id']}")
    require(meta.get("name") == name and meta.get("expired") is False
            and (meta.get("workflow_run") or {}).get("id") == run_id
            and (meta.get("workflow_run") or {}).get("head_sha") == candidate.source_sha,
            "receipt_artifact_identity_mismatch")
    with tempfile.TemporaryDirectory() as tmp:
        gate.download(run_id, name, tmp)
        path = Path(tmp)/"receipt.json"
        require(path.is_file() and not path.is_symlink() and path.stat().st_size < 16384,
                "invalid_receipt_file")
        receipt = validate_smoke_receipt(json.loads(path.read_text()), artifact, run_id)
    validate_run(candidate, run_id, gate, completed=True)
    return receipt


def main():
    import argparse
    import json
    import os
    from pathlib import Path
    from gway_remote.android_release_candidate import Candidate, CandidateLedger
    from gway_remote import android_release_gate as gate
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledger", type=Path, required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--tree", required=True)
    p.add_argument("--version", type=int, required=True)
    p.add_argument("--run-id", type=int, required=True)
    p.add_argument("--ci-run", type=int)
    p.add_argument("--compose-run", type=int)
    p.add_argument("--revision")
    p.add_argument("--revision-ci-run", type=int)
    p.add_argument("--backend-run", type=int)
    p.add_argument("mode", choices=("execute", "reconcile", "execute-full", "execute-published",
                                  "install-published"))
    a = p.parse_args()
    require(a.ledger.is_absolute() and a.ledger.is_file() and not a.ledger.is_symlink()
            and a.ledger.stat().st_uid == os.getuid() and a.ledger.stat().st_mode & 0o077 == 0,
            "insecure_ledger_path")
    candidate = Candidate(a.sha, a.tree, a.version, f"0.2.{a.version}")
    ledger = CandidateLedger(a.ledger, read_only=True)
    try:
        if a.mode == "execute-full":
            result = execute_full(ledger, candidate, a.run_id, gate, ci_run=a.ci_run, compose_run=a.compose_run,
                                  revision=a.revision, revision_ci_run=a.revision_ci_run, backend_run=a.backend_run)
        elif a.mode in ("execute-published", "install-published"):
            from gway_remote.android_rc_published_lab import validate_revision, installer
            require(all(v is None for v in (a.ci_run, a.compose_run, a.revision_ci_run, a.backend_run)),
                    "unexpected_hosted_evidence")
            revision = a.revision or candidate.source_sha
            validate_revision(candidate, revision, gate)
            upgrade = None
            if a.mode == "install-published":
                run = gate.api(f"actions/runs/{a.run_id}")
                require(run.get("display_title") ==
                        f"Android physical published-install {a.version} {a.sha}",
                        "published_install_authorization_mismatch")
                upgrade = installer(a.ledger.parent, revision, gate)
            result = execute_smoke(ledger, candidate, a.run_id, gate, revision=revision,
                                   published=True, published_installer=upgrade)
        else:
            require(all(v is None for v in (a.ci_run, a.compose_run, a.revision, a.revision_ci_run, a.backend_run)),
                    "unexpected_hosted_evidence")
            if a.mode == "execute":
                result = execute_smoke(ledger, candidate, a.run_id, gate)
            else:
                result = reconcile_smoke(ledger, candidate, a.run_id, gate)
        print(json.dumps(result, sort_keys=True))
    finally:
        ledger.close()


if __name__ == "__main__":
    main()
