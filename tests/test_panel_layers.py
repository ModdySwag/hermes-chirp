"""Panel writes must merge onto a fresh read, never a stale startup snapshot.

The Studio, CLI and tray share settings.json with the panel. An open panel that
saves on close used to revert everything those surfaces wrote meanwhile
(CHIRP-06). These tests exercise the real Tk panel against a scratch file.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

import chirp_settings as cs  # noqa: E402

try:
    import tkinter as tk
except Exception:  # pragma: no cover - no tkinter
    tk = None


def _tcl_available() -> bool:
    if tk is None:
        return False
    try:
        root = tk.Tk()
        root.destroy()
        return True
    except Exception:
        return False


TCL = _tcl_available()


@unittest.skipUnless(TCL, "Tk display not available")
class PanelLayerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "settings.json"
        data = cs.load(self.path)
        data.update({
            "enabled": True, "volume": 0.6, "min_gap_ms": 90,
            "surfaces": ["cli", "tui", "desktop"], "pack": "default",
            "active_profile": "night",
            "quiet_hours": {"from": "", "to": ""},
            "profiles": {"night": {"volume": 0.25, "tool_sounds": False}},
        })
        cs.save(self.path, data)
        os.environ["CHIRP_SETTINGS"] = str(self.path)

    def tearDown(self) -> None:
        os.environ.pop("CHIRP_SETTINGS", None)
        self.temp.cleanup()

    def new_panel(self):
        import chirp_panel
        root = tk.Tk()
        root.withdraw()
        panel = chirp_panel.Panel(root)
        panel.engine.play = lambda *args, **kwargs: True
        return root, panel

    def disk(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def external(self, mutator):
        data = self.disk()
        mutator(data)
        cs.save(self.path, data)

    def test_close_keeps_external_edits(self):
        root, panel = self.new_panel()
        self.external(lambda d: (d["profiles"]["night"].__setitem__("volume", 0.31),
                                 d.__setitem__("min_gap_ms", 123)))
        panel._on_close()
        data = self.disk()
        self.assertAlmostEqual(data["profiles"]["night"]["volume"], 0.31, 6)
        self.assertEqual(data["min_gap_ms"], 123)
        self.assertTrue(data.get("window_geometry"))

    def test_panel_edit_and_external_edit_both_land(self):
        root, panel = self.new_panel()
        panel.settings["think_sounds"] = True
        panel._save()
        self.external(lambda d: d["profiles"]["night"].__setitem__("volume", 0.22))
        panel._flush_save()
        data = self.disk()
        self.assertTrue(data["profiles"]["night"].get("think_sounds"))
        self.assertAlmostEqual(data["profiles"]["night"]["volume"], 0.22, 6)
        panel._on_close()

    def test_profile_activation_keeps_external_profile(self):
        root, panel = self.new_panel()
        self.external(lambda d: d["profiles"].__setitem__("added", {"volume": 0.9}))
        panel._activate_profile("default")
        data = self.disk()
        self.assertIn("added", data["profiles"])
        self.assertEqual(data["active_profile"], "default")
        panel._on_close()

    def test_delete_profile_only_deletes_that_one(self):
        root, panel = self.new_panel()
        self.external(lambda d: (d["profiles"].__setitem__("added", {"volume": 0.9}),
                                 d["profiles"].__setitem__("keepme", {"volume": 0.4})))
        import chirp_panel
        chirp_panel.messagebox.askyesno = lambda *args, **kwargs: True
        panel.v_profile.set("added")
        panel._delete_profile()
        data = self.disk()
        self.assertNotIn("added", data["profiles"])
        self.assertIn("keepme", data["profiles"])
        self.assertIn("night", data["profiles"])
        panel._on_close()


if __name__ == "__main__":
    unittest.main()
