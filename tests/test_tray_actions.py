"""Tray behaviour beyond the menu wiring: notifications, rotation and alerts.

Uses the same headless pystray/PIL stubs as test_tray_menu. Toast registry reads
are mocked, the tray title timer runs inline, and the alert watcher is driven for
exactly one pass against a scratch plugin folder (never the repo's alerts.jsonl).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

import chirp_settings as cs  # noqa: E402

try:  # `python -m unittest tests.test_tray_actions`
    from test_tray_menu import _install_stubs, walk  # noqa: E402
except ImportError:  # pragma: no cover - discover imports tests as top-level modules
    from tests.test_tray_menu import _install_stubs, walk  # noqa: E402

_install_stubs()
import chirp_tray  # noqa: E402

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows
    winreg = None


class RecordingIcon:
    """A pystray icon double that records titles, balloons and menu refreshes."""

    def __init__(self) -> None:
        self._title = ""
        self.title_history: list[str] = []
        self.notices: list[tuple[str, str]] = []
        self.updates = 0
        self.menu = None

    @property
    def title(self) -> str:
        return self._title

    @title.setter
    def title(self, value: str) -> None:
        self._title = value
        self.title_history.append(value)

    def notify(self, message: str, title: str) -> None:
        self.notices.append((message, title))

    def update_menu(self) -> None:
        self.updates += 1

    def stop(self) -> None:
        pass


class FakeTimer:
    """threading.Timer that runs its callback on start(), in the test thread."""

    instances: list["FakeTimer"] = []

    def __init__(self, interval, function):
        self.interval = interval
        self.function = function
        self.daemon = False
        self.started = False
        self.cancelled = False
        FakeTimer.instances.append(self)

    def start(self) -> None:
        self.started = True
        self.function()

    def cancel(self) -> None:
        self.cancelled = True


class TrayActionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base_dir = Path(self.temp.name)
        self.home = self.base_dir / "home"
        self.home.mkdir()
        self.path = self.base_dir / "settings.json"
        fixture = {
            "enabled": True, "volume": 0.6, "min_gap_ms": 90,
            "surfaces": ["cli", "tui", "desktop"], "pack": "default",
            "active_profile": "night",
            "pack_rotation": {"enabled": False, "packs": []},
            "profiles": {"night": {"volume": 0.25, "tool_sounds": False}},
            "quiet_hours": {"from": "", "to": ""},
            "alerts": {"enabled": True, "balloon": True,
                       "kinds": {"context": True, "stall": False, "model_dropout": True}},
        }
        data = cs.load(self.path)
        data.update(fixture)
        cs.save(self.path, data)
        self._old_env = {key: os.environ.get(key) for key in ("CHIRP_SETTINGS", "HERMES_HOME")}
        os.environ["CHIRP_SETTINGS"] = str(self.path)
        os.environ["HERMES_HOME"] = str(self.home)
        self.tray = chirp_tray.Tray()
        self.tray.icon = RecordingIcon()
        self.tray.engine.play = lambda name, **kwargs: True
        self.notes: list[tuple[str, str]] = []
        self._real_notify = self.tray._notify
        self.tray._notify = lambda message, title: self.notes.append((message, title)) or True
        self.tray._launch_panel = lambda tab=None: None

    def tearDown(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    # ------------------------------------------------------------------ helpers

    def disk(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def set_alerts(self, **values) -> None:
        data = self.disk()
        data["alerts"] = values
        cs.save(self.path, data)
        self.tray._reload()

    def item(self, suffix: str):
        matches = [item for path, item in walk(self.tray._menu()) if path.endswith(suffix)]
        self.assertEqual(len(matches), 1, f"menu item {suffix!r} not found once")
        return matches[0]

    # -------------------------------------------------------------------- tests

    @unittest.skipUnless(os.name == "nt" and winreg is not None, "needs winreg")
    def test_toasts_allowed_reads_registry_and_fails_open(self):
        key = mock.MagicMock()
        for raw, expected in ((1, True), (0, False)):
            with mock.patch.object(winreg, "OpenKey", return_value=key), \
                 mock.patch.object(winreg, "QueryValueEx", return_value=(raw, 0)), \
                 mock.patch.object(winreg, "CloseKey"):
                self.assertIs(self.tray._toasts_allowed(), expected, raw)

        for error in (FileNotFoundError("missing"), OSError("denied")):
            with mock.patch.object(winreg, "OpenKey", side_effect=error):
                self.assertIs(self.tray._toasts_allowed(), True, repr(error))

    def test_notify_falls_back_to_a_flash_when_toasts_are_blocked(self):
        flashes = []
        self.tray._flash = lambda message: flashes.append(message)
        self.tray._toasts_allowed = lambda: False
        self.assertIs(self._real_notify("context at 85%", "chirp — context"), False)
        self.assertEqual(flashes, ["context at 85%"])

        self.tray._toasts_allowed = lambda: True
        self.assertIs(self._real_notify("context at 85%", "chirp — context"), True)
        self.assertEqual(self.tray.icon.notices, [("context at 85%", "chirp — context")])

    def test_flash_changes_the_title_and_the_timer_restores_it(self):
        FakeTimer.instances.clear()
        with mock.patch.object(chirp_tray.threading, "Timer", FakeTimer):
            self.tray._flash("saved")
            first = FakeTimer.instances[-1]
            self.tray._flash("saved again")

        self.assertEqual(self.tray.icon.title_history,
                         ["chirp — saved", chirp_tray.TITLE,
                          "chirp — saved again", chirp_tray.TITLE])
        self.assertIs(self.tray._title_timer, FakeTimer.instances[-1])
        self.assertTrue(first.cancelled)
        self.assertTrue(FakeTimer.instances[-1].started)
        self.assertTrue(FakeTimer.instances[-1].daemon)
        self.assertEqual(FakeTimer.instances[-1].interval, 8.0)

    def test_rotation_toggle_and_sets_write_the_base_layer(self):
        with mock.patch.object(chirp_tray.engine_mod, "list_packs",
                               return_value=["rot-a", "rot-b"]):
            self.tray._toggle_rotation()
        data = self.disk()
        self.assertTrue(data["pack_rotation"]["enabled"])
        self.assertEqual(data["pack_rotation"]["packs"], ["rot-a", "rot-b"])
        self.assertNotIn("pack_rotation", data["profiles"]["night"])
        self.assertTrue(self.tray.settings["pack_rotation"]["enabled"])

        with mock.patch.object(chirp_tray.engine_mod, "list_packs",
                               return_value=["rot-a", "rot-b"]):
            rotation = self.item("/Rotate sets each session")
            self.assertTrue(rotation.checked)
            self.assertTrue(self.item("/Rotation sets/rot-a").checked)

        updates = self.tray.icon.updates
        self.tray._rotation_pack_action("rot-a")(self.tray.icon, None)
        self.assertEqual(self.disk()["pack_rotation"]["packs"], ["rot-b"])
        self.assertNotIn("pack_rotation", self.disk()["profiles"]["night"])
        self.assertGreater(self.tray.icon.updates, updates)

        with mock.patch.object(chirp_tray.engine_mod, "list_packs",
                               return_value=["rot-a", "rot-b"]):
            self.assertFalse(self.item("/Rotation sets/rot-a").checked)
            self.assertTrue(self.item("/Rotation sets/rot-b").checked)

        self.tray._rotation_pack_action("rot-b")(self.tray.icon, None)
        self.assertEqual(self.disk()["pack_rotation"]["packs"], [])

        with mock.patch.object(chirp_tray.engine_mod, "list_packs",
                               return_value=["rot-a", "rot-b"]):
            self.tray._toggle_rotation()
        self.assertFalse(self.disk()["pack_rotation"]["enabled"])

    def test_toggle_enabled_writes_the_active_profile_only(self):
        updates = self.tray.icon.updates
        self.tray._toggle(self.tray.icon, None)
        data = self.disk()
        self.assertIs(data["profiles"]["night"]["enabled"], False)
        self.assertIs(data["enabled"], True)
        self.assertGreater(self.tray.icon.updates, updates)

        self.tray._toggle(self.tray.icon, None)
        self.assertIs(self.disk()["profiles"]["night"]["enabled"], True)

    @unittest.skipUnless(os.name == "nt", "clipboard path is Windows-specific")
    def test_clipboard_uses_the_win32_clipboard_api(self):
        import ctypes

        fake = mock.MagicMock()
        fake.user32.OpenClipboard.return_value = 1
        fake.kernel32.GlobalAlloc.return_value = 42
        fake.kernel32.GlobalLock.return_value = 1000
        fake.user32.SetClipboardData.return_value = 1
        with mock.patch.object(ctypes, "windll", fake, create=True), \
             mock.patch.object(ctypes, "memmove") as memmove:
            self.tray._clipboard("hello")

        fake.user32.OpenClipboard.assert_called_once_with(None)
        self.assertEqual(fake.kernel32.GlobalAlloc.call_args[0][0], 0x0002)
        self.assertEqual(fake.user32.SetClipboardData.call_args[0][0], 13)
        self.assertEqual(memmove.call_count, 1)
        fake.user32.CloseClipboard.assert_called_once()

        fake.user32.OpenClipboard.return_value = 0
        with mock.patch.object(ctypes, "windll", fake, create=True):
            with self.assertRaises(OSError):
                self.tray._clipboard("hello")

    # -------------------------------------------------------------- alert watcher

    def run_one_watch_pass(self, lines: list[str]):
        plugin = self.base_dir / "plugin"
        plugin.mkdir(exist_ok=True)
        alerts = plugin / "alerts.jsonl"
        alerts.write_text("", encoding="utf-8")
        state = {"sleeps": 0}

        class Done(Exception):
            pass

        def fake_sleep(_seconds):
            state["sleeps"] += 1
            if state["sleeps"] == 1:
                with open(alerts, "a", encoding="utf-8") as handle:
                    handle.write("\n".join(lines) + "\n")
                return None
            raise Done

        with mock.patch.object(chirp_tray, "PLUGIN_DIR", plugin), \
             mock.patch.object(chirp_tray, "LOG", plugin / "tray.log"), \
             mock.patch.object(chirp_tray.time, "sleep", fake_sleep):
            with self.assertRaises(Done):
                self.tray._watch_alerts()

    def test_watch_alerts_balloons_only_warning_or_error_entries_of_enabled_kinds(self):
        self.run_one_watch_pass([
            json.dumps({"severity": "warning", "kind": "context", "message": "context 85%"}),
            json.dumps({"severity": "info", "kind": "context", "message": "just info"}),
            json.dumps({"severity": "error", "kind": "stall", "message": "stalled"}),
            "not json at all",
            json.dumps({"severity": "error", "kind": "model_dropout", "message": "model gone"}),
        ])
        self.assertEqual(self.notes, [
            ("context 85%", "chirp — context"),
            ("model gone", "chirp — model_dropout"),
        ])

    def test_watch_alerts_respects_balloon_and_enabled_switches(self):
        self.set_alerts(enabled=True, balloon=False, kinds={
            "context": True, "stall": True, "model_dropout": True})
        self.run_one_watch_pass([
            json.dumps({"severity": "warning", "kind": "context", "message": "context 85%"}),
        ])
        self.assertEqual(self.notes, [])

        self.set_alerts(enabled=False, balloon=True, kinds={
            "context": True, "stall": True, "model_dropout": True})
        self.run_one_watch_pass([
            json.dumps({"severity": "warning", "kind": "context", "message": "context 85%"}),
        ])
        self.assertEqual(self.notes, [])


if __name__ == "__main__":
    unittest.main()
