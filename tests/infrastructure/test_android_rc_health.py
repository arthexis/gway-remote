import unittest
from unittest.mock import Mock

from gway_remote.android_release_candidate import PACKAGE
from gway_remote.android_rc_health import fresh_health, MENU, CLOSE_MENU


def row(text="", desc="", bounds="[10,20][30,40]", package=PACKAGE):
    return dict(text=text, description=desc, bounds=bounds, enabled=True, package=package)


def tree(*rows):
    return {"elements": list(rows), "truncated": False}


class FreshHealthTests(unittest.TestCase):
    def device(self):
        d = Mock()
        d.serial.return_value = "LAB"
        d.size.return_value = (1080, 2220)
        d.screen_state.return_value = {"screen_on":True, "locked":False, "rotation":0}
        d.adb.return_value = b"Status: ok"
        return d

    def test_fresh_health_bounded_route(self):
        d = self.device()
        home = tree(row("Inicio"), row(desc=MENU))
        drawer = tree(row(desc=CLOSE_MENU, bounds="[1020,0][1080,2076]"), row("Inicio"), row("System", bounds="[30,40][50,60]"))
        system = tree(row("System"), row("Status"), row("API Health", bounds="[50,60][70,80]"))
        health = tree(row("API health"), row("status: ok"), row("api: gway-remote/v1"))
        d.ui_tree.side_effect = [home, home, drawer, drawer, home, home, drawer, drawer,
                                 system, system, health]
        self.assertTrue(fresh_health(d, "LAB", pause=lambda _:None))
        args = [c.args for c in d.adb.call_args_list]
        self.assertEqual(args[0], ("LAB","shell","am","start","-W","-n",PACKAGE+"/.MainActivity"))
        self.assertEqual([a[-2:] for a in args[1:]], [(20,30),(20,30),(20,30),(40,50),(60,70)])

    def test_new_app_checks_tagged_settings_receipt_without_save(self):
        d = self.device()
        close = row(desc=CLOSE_MENU, bounds="[1020,0][1080,2076]")
        home = tree(row("Inicio"), row(desc=MENU))
        drawer = tree(close, row("Inicio"), row("Nodos", bounds="[30,40][50,60]"),
                      row("Configuración", bounds="[50,60][70,80]"))
        health = tree(row("Configuración"), row(desc=MENU),
                      dict(row("✓ API disponible"), resource_id="rc-api-health"))
        d.ui_tree.side_effect = [home, home, drawer, drawer, home, home, drawer, drawer, health]
        self.assertTrue(fresh_health(d, "LAB", pause=lambda _:None))
        args = [c.args for c in d.adb.call_args_list]
        self.assertEqual([a[-2:] for a in args[1:]], [(20,30),(20,30),(20,30),(60,70)])

    def test_scrolled_open_drawer_recovers_before_health(self):
        d = self.device()
        close = row(desc=CLOSE_MENU, bounds="[1020,0][1080,2076]")
        lower = tree(close, row("Benchmark", bounds="[192,120][450,192]"),
                     row("Liturgia", bounds="[192,1560][370,1632]"),
                     row("Configuración", bounds="[192,1920][518,1992]"))
        top = tree(close, row("Inicio"), row("System", bounds="[30,40][50,60]"))
        home = tree(row("Inicio"), row(desc=MENU))
        system = tree(row("System"), row("Status"), row("API Health", bounds="[50,60][70,80]"))
        health = tree(row("API health"), row("status: ok"), row("api: gway-remote/v1"))
        d.ui_tree.side_effect = [lower, lower, top, top, home, home, top, top,
                                 system, system, health]
        self.assertTrue(fresh_health(d, "LAB", pause=lambda _:None))
        swipes = [c.args for c in d.adb.call_args_list if "swipe" in c.args]
        self.assertEqual(swipes, [("LAB","shell","input","swipe",321,156,321,1956,450)])

    def test_scrolled_drawer_must_move_and_be_recognized(self):
        close = row(desc=CLOSE_MENU, bounds="[1020,0][1080,2076]")
        lower = tree(close, row("Benchmark", bounds="[192,120][450,192]"),
                     row("Liturgia", bounds="[192,1560][370,1632]"),
                     row("Configuración", bounds="[192,1920][518,1992]"))
        for invalid, reason, actions in (
                (tree(close, row("Unknown")), "health_drawer_unrecognized", 1),
                (tree(close, row("System"), row("System")), "health_target_ambiguous", 1),
                (lower, "health_drawer_scroll_unconfirmed", 2)):
            d = self.device()
            d.ui_tree.return_value = invalid
            with self.assertRaisesRegex(ValueError, reason):
                fresh_health(d, "LAB", pause=lambda _:None)
            self.assertEqual(d.adb.call_count, actions)

    def test_ambiguous_or_foreign_screen_has_no_input(self):
        for invalid in (tree(row(desc=MENU), row(desc=MENU)),
                        tree(row(desc=MENU), row("other", package="other.app")),
                        dict(tree(row(desc=MENU)), truncated=True)):
            d = self.device()
            d.ui_tree.return_value = invalid
            with self.assertRaises(ValueError):
                fresh_health(d, "LAB", pause=lambda _:None)
            self.assertEqual(d.adb.call_count, 1)  # fixed app launch only

    def test_moved_target_has_no_input(self):
        d = self.device()
        d.ui_tree.side_effect = [tree(row(desc=MENU)),
                                 tree(row(desc=MENU, bounds="[20,30][40,50]"))]
        with self.assertRaisesRegex(ValueError, "health_target_moved"):
            fresh_health(d, "LAB", pause=lambda _:None)
        self.assertEqual(d.adb.call_count,1)

    def test_sleep_restoration_observes_delayed_display_transition(self):
        from gway_remote.android_rc_health import restore_sleep
        d = self.device()
        d.screen_state.side_effect = [
            {"screen_on": True, "locked": False},
            {"screen_on": True, "locked": False},
            {"screen_on": None},
            {"screen_on": False},
        ]
        self.assertTrue(restore_sleep(d, "LAB", pause=lambda _:None))
        d.adb.assert_called_once_with("LAB", "shell", "input", "keyevent", "KEYCODE_SLEEP")

    def test_sleep_unconfirmed_never_replays_input(self):
        from gway_remote.android_rc_health import restore_sleep
        d = self.device()
        self.assertFalse(restore_sleep(d, "LAB", pause=lambda _:None))
        self.assertEqual(d.adb.call_count, 1)
        self.assertEqual(d.screen_state.call_count, 7)

    def test_already_asleep_is_noop_and_locked_is_blocked(self):
        from gway_remote.android_rc_health import restore_sleep
        d = self.device()
        d.screen_state.return_value = {"screen_on": False}
        self.assertTrue(restore_sleep(d, "LAB", pause=lambda _:None))
        d.screen_state.return_value = {"screen_on": True, "locked": True}
        with self.assertRaisesRegex(ValueError, "sleep_restore_unsafe"):
            restore_sleep(d, "LAB", pause=lambda _:None)
        d.adb.assert_not_called()
