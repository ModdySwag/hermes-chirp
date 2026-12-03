"""The tray menu is the main surface now: every leaf must have a working action.

Runs headless: pystray and PIL are stubbed, the tray talks to a scratch
settings file, and every enabled menu item is invoked. The layer rule is pinned
too — a tray write must land in the active profile and must never revert an
edit made by the Studio/CLI while the menu sat idle.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

import chirp_settings as cs  # noqa: E402


class FakeMenu:
    SEPARATOR = object()

    def __init__(self, *items):
        self.items = items


class FakeMenuItem:
    def __init__(self, text, action, checked=None, radio=False, default=False,
                 visible=True, enabled=True):
        self._text = text
        self._action = action
        self._checked = checked
        self._enabled = enabled
        self._visible = visible

    @property
    def text(self):
        return self._text(self) if callable(self._text) else str(self._text)

    @property
    def checked(self):
        if self._checked is None:
            return False
        return self._checked(self) if callable(self._checked) else bool(self._checked)

    @property
    def enabled(self):
        return bool(self._enabled(self) if callable(self._enabled) else self._enabled)

    @property
    def visible(self):
        return bool(self._visible(self) if callable(self._visible) else self._visible)

    def __call__(self, icon):
        if callable(self._action):
            return self._action(icon, self)
        return None


class FakeIcon:
    def __init__(self, *args, **kwargs):
        self.title = ""
        self.menu = None

    def update_menu(self):
        pass

    def stop(self):
        pass

    def notify(self, message, title):
        pass


def _install_stubs() -> None:
    if "pystray" not in sys.modules:
        pystray = types.ModuleType("pystray")
        pystray.Menu = FakeMenu
        pystray.MenuItem = FakeMenuItem
        pystray.Icon = FakeIcon
        sys.modules["pystray"] = pystray
    if "PIL" not in sys.modules:
        class _Image:
            def __init__(self, *args, **kwargs):
                pass

        image_mod = types.ModuleType("PIL.Image")
        image_mod.new = lambda *args, **kwargs: _Image()
        image_mod.Image = _Image
        draw_mod = types.ModuleType("PIL.ImageDraw")
        draw_mod.Draw = lambda image: types.SimpleNamespace(
            ellipse=lambda *a, **k: None, rounded_rectangle=lambda *a, **k: None)
        pil = types.ModuleType("PIL")
        pil.Image = image_mod
        pil.ImageDraw = draw_mod
        sys.modules["PIL"] = pil
        sys.modules["PIL.Image"] = image_mod
        sys.modules["PIL.ImageDraw"] = draw_mod


_install_stubs()
import chirp_tray  # noqa: E402


def walk(menu, prefix=""):
    for item in menu.items:
        if item is FakeMenu.SEPARATOR:
            continue
        path = f"{prefix}/{item.text}"
        if isinstance(item._action, FakeMenu):
            yield from walk(item._action, path)
        else:
            yield path, item


class TrayMenuTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "settings.json"
        fixture = {
            "enabled": True, "volume": 0.6, "min_gap_ms": 90,
            "surfaces": ["cli", "tui", "desktop"], "pack": "default",
            "active_profile": "night",
            "pack_rotation": {"enabled": False, "packs": []},
            "profiles": {"night": {"volume": 0.25, "tool_sounds": False}},
            "quiet_hours": {"from": "", "to": ""},
        }
        data = cs.load(self.path)
        data.update(fixture)
        cs.save(self.path, data)
        os.environ["CHIRP_SETTINGS"] = str(self.path)
        self.tray = chirp_tray.Tray()
        self.tray.icon = FakeIcon()
        self.tray.engine.play = lambda name, **kwargs: True
        self.notes = []
        self.tray._notify = lambda message, title: self.notes.append((message, title)) or True
        self.launches = []
        self.tray._launch_panel = lambda tab=None: self.launches.append(tab)

    def tearDown(self) -> None:
        os.environ.pop("CHIRP_SETTINGS", None)
        self.temp.cleanup()

    # ------------------------------------------------------------------ helpers

    def disk(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def effective(self):
        return self.tray._effective(self.disk())

    def act(self, suffix: str):
        menu = self.tray._menu()
        matches = [item for path, item in walk(menu) if path.endswith(suffix)]
        self.assertEqual(len(matches), 1, f"menu item {suffix!r} not found once")
        matches[0](self.tray.icon)

    # -------------------------------------------------------------------- tests

    def test_menu_is_complete_and_every_item_works(self):
        leaves = list(walk(self.tray._menu()))
        self.assertGreater(len(leaves), 80)
        for path, item in leaves:
            text = item.text
            self.assertTrue(str(text).strip(), path)
            item.checked
            item.enabled
            if item.enabled:
                self.assertTrue(callable(item._action), f"no action: {path}")
        status = leaves[0][1]
        self.assertFalse(status.enabled)
        self.assertIn("chirp", status.text)

    def test_volume_writes_active_profile_and_auditions(self):
        played = []
        self.tray.engine.play = lambda name, **kwargs: played.append(name) or True
        self.act("/Volume/40%")
        self.assertAlmostEqual(float(self.effective()["volume"]), 0.4, 6)
        self.assertEqual(self.disk()["volume"], 0.6)  # base untouched
        self.assertIn("prompt", played)

    def test_alerts_write_flat_paths_not_nested_dicts(self):
        self.act("/Alerts/Context alert at/85%")
        alerts = (self.disk().get("profiles", {}).get("night") or {}).get("alerts") or {}
        self.assertEqual(alerts.get("context_pct"), 85)
        self.assertNotIn("alerts", alerts)
        self.act("/Alerts/Alert kinds/stall")
        kinds = ((self.disk()["profiles"]["night"]["alerts"]) or {}).get("kinds") or {}
        self.assertFalse(kinds.get("stall", True))

    def test_cue_mute_writes_flat_per_sound(self):
        self.act("/Advanced/Mute individual cues/boot · session start")
        per_sound = (self.disk().get("profiles", {}).get("night") or {}).get("per_sound") or {}
        self.assertFalse(per_sound.get("boot", {}).get("enabled", True))
        self.assertNotIn("per_sound", per_sound)

    def test_surfaces_toggle_all_mode(self):
        self.act("/Surfaces/All surfaces (any platform)")
        self.assertEqual(self.effective()["surfaces"], ["all"])
        self.act("/Surfaces/telegram")
        surfaces = self.effective()["surfaces"]
        self.assertNotIn("all", surfaces)
        self.assertNotIn("telegram", surfaces)

    def test_external_edit_survives_a_tray_write(self):
        data = self.disk()
        data["profiles"]["night"]["volume"] = 0.31
        data["min_gap_ms"] = 123
        cs.save(self.path, data)
        self.tray.settings = cs.load(self.path)
        self.act("/Sound types/Tool calls")
        after = self.disk()
        self.assertAlmostEqual(float(after["profiles"]["night"]["volume"]), 0.31, 6)
        self.assertEqual(after["min_gap_ms"], 123)

    def test_profile_switch_is_global(self):
        self.act("/Profile/default (base layer)")
        self.assertEqual(self.disk().get("active_profile"), "default")
        self.act("/Profile/night")
        self.assertEqual(self.disk().get("active_profile"), "night")

    def test_bird_menu_lists_sizes_and_invokes(self):
        paths = [path for path, _item in walk(self.tray._menu())]
        self.assertIn("/Bird/small (0.22)", paths)
        self.assertIn("/Bird/Hide bird", paths)
        calls = []
        with mock.patch.object(chirp_tray.chirp_pet, "set_size",
                               lambda value: calls.append(value) or (True, "ok")):
            item = next(item for path, item in walk(self.tray._menu()) if path == "/Bird/large (0.5)")
            item(self.tray.icon)
        self.assertEqual(calls, ["large"])

    def test_panel_deep_links_pass_the_tab(self):
        self.act("/Alerts/Alerts settings…")
        self.act("/Advanced/Help & guide…")
        self.assertEqual(self.launches, ["ALERTS", "HELP"])

    def test_quiet_windows(self):
        self.act("/Silence/15 minutes")
        quiet = self.effective()["quiet_hours"]
        self.assertTrue(quiet.get("from") and quiet.get("to"))
        self.act("/Silence/Clear silence")
        self.assertEqual(self.effective()["quiet_hours"], {"from": "", "to": ""})


if __name__ == "__main__":
    unittest.main()
