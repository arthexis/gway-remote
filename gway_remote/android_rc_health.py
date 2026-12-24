"""Fixed read-only stable-app health navigation for the reviewed RC workflow.

No generic destination, shell, credential input, screenshots or UI logging.
The caller must hold the existing Android device session for the whole upgrade.
"""
import re
import time

from gway_remote.android_release_candidate import PACKAGE, health_is_authenticated, require

MENU = "Abrir menú de módulos"
CLOSE_MENU = "Cerrar el menú de navegación"
DRAWER_ROWS = ("Benchmark", "Notifications", "Assigned Issues", "Oportunidades",
               "Cotizaciones", "Deployments", "MCP Access", "GitHub Health",
               "Liturgia", "App update", "Configuración", "Asignaciones", "Despliegues",
               "Inicio", "System", "Nodos", "OCPP CSMS", "Notificaciones")


def _snapshot(device, serial, rotation, dimensions, *, include_app_controls=False):
    require(device.serial() == serial, "usb_identity_changed")
    state = device.screen_state(serial)
    require(state.get("screen_on") is True and state.get("locked") is False
            and state.get("rotation") == rotation and device.size(serial) == dimensions,
            "screen_changed")
    args = {"include_app_controls": True} if include_app_controls else {}
    tree = device.ui_tree(serial, navigation_details=True, **args)
    require(tree.get("truncated") is False, "health_tree_incomplete")
    elements = tree.get("elements", [])
    require(all(r.get("package") in (PACKAGE, "android", "com.android.systemui", "")
                for r in elements), "foreign_screen_visible")
    rows = [row for row in elements if row.get("package") == PACKAGE]
    require(bool(rows), "stable_app_not_visible")
    return {"elements": rows, "truncated": False}


def _unique(tree, field, value):
    rows = [r for r in tree["elements"] if r.get(field) == value and r.get("enabled") is True]
    require(len(rows) == 1, "health_target_ambiguous")
    return rows[0]


def _point(row, dimensions):
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", row.get("bounds", ""))
    require(match is not None, "health_target_bounds_invalid")
    x1, y1, x2, y2 = map(int, match.groups())
    require(0 <= x1 < x2 <= dimensions[0] and 0 <= y1 < y2 <= dimensions[1],
            "health_target_bounds_invalid")
    return {"x": (x1+x2)//2, "y": (y1+y2)//2}


def fresh_health(device, serial, *, pause=time.sleep):
    """Enter Home then the reviewed health destination, forcing a fresh request."""
    device.wake_if_needed(serial=serial)
    state = device.screen_state(serial)
    rotation = state.get("rotation")
    require(type(rotation) is int, "screen_rotation_unknown")
    dimensions = device.size(serial)

    def observe():
        return _snapshot(device, serial, rotation, dimensions)

    def tap(tree, field, value):
        row = _unique(tree, field, value)
        # Resolve twice; do not reuse a coordinate after a change.
        target = _point(row, dimensions)
        require(_point(_unique(observe(), field, value), dimensions) == target,
                "health_target_moved")
        require(device.serial() == serial, "usb_identity_changed")
        # Use the provider's bound USB serial; do not reselect a device for input.
        device.adb(serial, "shell", "input", "tap", target["x"], target["y"])
        pause(0.35)

    def drawer_top(tree):
        # Opening the drawer does not reset its remembered scroll position.
        # Only scroll inside an observed drawer, never the underlying module.
        if not any(r.get("description") == CLOSE_MENU for r in tree["elements"]):
            tap(tree, "description", MENU)
            tree = observe()
        for attempt in range(3):
            close = _unique(tree, "description", CLOSE_MENU)
            counts = [sum(r.get("text") == value and r.get("enabled") is True
                          for r in tree["elements"]) for value in ("Inicio", "System", "Nodos")]
            require(all(n <= 1 for n in counts) and counts[1] + counts[2] <= 1, "health_target_ambiguous")
            if counts[0] == 1 and counts[1] + counts[2] == 1:
                return tree
            require(attempt < 2, "health_drawer_top_unconfirmed")
            rows = [r for r in tree["elements"] if r.get("text") in DRAWER_ROWS
                    and r.get("enabled") is True]
            require(len(rows) >= 3 and len({r["text"] for r in rows}) == len(rows),
                    "health_drawer_unrecognized")
            points = [_point(r, dimensions) for r in rows]
            points.sort(key=lambda p: p["y"])
            first, last = points[0], points[-1]
            edge = _point(close, dimensions)
            x = first["x"]
            require(0 < x < edge["x"] and last["y"] - first["y"] >= dimensions[1] // 4,
                    "health_drawer_scroll_bounds")
            # Resolve the full drawer again before using its observed geometry.
            require(observe() == tree, "health_drawer_moved")
            require(device.serial() == serial, "usb_identity_changed")
            device.adb(serial, "shell", "input", "swipe", x, first["y"],
                       x, last["y"], 450)
            pause(0.35)
            updated = observe()
            require(updated != tree, "health_drawer_scroll_unconfirmed")
            tree = updated
        raise ValueError("health_drawer_top_unconfirmed")

    require(device.serial() == serial, "usb_identity_changed")
    # Fixed manifest activity, only inside the authorized hardware workflow.
    result = device.adb(serial, "shell", "am", "start", "-W", "-n",
                        PACKAGE + "/.MainActivity", timeout=20)
    require(b"Status: ok" in result and b"Error:" not in result, "stable_launch_unconfirmed")
    tree = observe()
    drawer = drawer_top(tree)
    use_settings = any(r.get("text") == "Nodos" and r.get("enabled") is True for r in drawer["elements"])
    tap(drawer, "text", "Inicio")
    home = observe()
    _unique(home, "text", "Inicio")
    drawer = drawer_top(home)
    _unique(drawer, "text", "Inicio")
    if use_settings:
        for attempt in range(3):
            if any(r.get("text") == "Configuración" and r.get("enabled") is True
                   for r in drawer["elements"]):
                tap(drawer, "text", "Configuración")
                break
            require(attempt < 2, "health_settings_not_visible")
            edge = _point(_unique(drawer, "description", CLOSE_MENU), dimensions)
            rows = [r for r in drawer["elements"] if r.get("text") in DRAWER_ROWS and r.get("enabled") is True]
            require(len(rows) >= 3 and len({r["text"] for r in rows}) == len(rows),
                    "health_drawer_unrecognized")
            points = sorted((_point(r, dimensions) for r in rows), key=lambda p: p["y"])
            first, last = points[0], points[-1]
            require(0 < first["x"] < edge["x"] and last["y"] - first["y"] >= dimensions[1] // 4,
                    "health_drawer_scroll_bounds")
            require(observe() == drawer and device.serial() == serial, "health_drawer_moved")
            device.adb(serial, "shell", "input", "swipe", first["x"], last["y"],
                       first["x"], first["y"], 450)
            pause(0.35)
            new_drawer = observe()
            require(new_drawer != drawer, "health_drawer_scroll_unconfirmed")
            drawer = new_drawer
    else:
        tap(drawer, "text", "System")
        system = observe()
        _unique(system, "text", "Status")
        tap(system, "text", "API Health")
    settings_scrolled = False
    for _ in range(5):
        tree = observe()
        if health_is_authenticated(tree):
            return True
        texts = {r.get("text") for r in tree["elements"]}
        if texts & {"Token is required", "Unauthorized: check your token",
                    "Access denied", "Connection failed", "La API rechazó la credencial",
                    "No se pudo conectar con la API", "Respuesta de API inesperada"}:
            return False
        if (use_settings and not settings_scrolled
                and not any(r.get("resource_id") == "rc-api-health" for r in tree["elements"])):
            # The connectivity marker is below the saved connection fields.
            # Scroll only from the confirmed Settings surface, not in a drawer.
            _unique(tree, "text", "Configuración")
            _unique(tree, "description", MENU)
            require(not any(r.get("description") == CLOSE_MENU for r in tree["elements"]),
                    "health_settings_drawer_visible")
            require(observe() == tree and device.serial() == serial, "health_target_moved")
            x, height = dimensions[0] // 10, dimensions[1]
            device.adb(serial, "shell", "input", "swipe", x, height * 3 // 4, x, height * 2 // 5, 450)
            settings_scrolled = True
        pause(1)
    return False


def restore_sleep(device, serial, *, pause=time.sleep):
    """One sleep input, bounded observation; never repeat input on uncertainty."""
    require(device.serial() == serial, "usb_identity_changed")
    state = device.screen_state(serial)
    if state.get("screen_on") is False:
        return True
    require(state.get("screen_on") is True and state.get("locked") is False,
            "sleep_restore_unsafe")
    device.adb(serial, "shell", "input", "keyevent", "KEYCODE_SLEEP")
    for _ in range(6):
        require(device.serial() == serial, "usb_identity_changed")
        if device.screen_state(serial).get("screen_on") is False:
            return True
        pause(0.5)
    return False
