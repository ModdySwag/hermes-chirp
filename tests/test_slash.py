"""The /chirp surface behaviour: a silent surface says so, and can be fixed in one word.

Own temp settings file per test; the plugin package is imported the way Hermes loads it
(a package with __init__.py), then module._ENGINE is pointed at a throwaway engine.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "chirp_pkg_slash", os.path.join(REPO_ROOT, "__init__.py"),
        submodule_search_locations=[str(REPO_ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["chirp_pkg_slash"] = mod
    spec.loader.exec_module(mod)
    return mod


class SlashSurfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_plugin()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Path(self.tmp.name) / "settings.json"
        self.settings.write_text(json.dumps({
            "enabled": True, "volume": 0.2, "pack": "default",
            "surfaces": ["cli", "tui"],
        }), encoding="utf-8")
        self._old_env = os.environ.get("CHIRP_SETTINGS")
        os.environ["CHIRP_SETTINGS"] = str(self.settings)
        self.engine = self.mod.Chirp(None)
        self._old_engine = self.mod._ENGINE
        self.mod._ENGINE = self.engine

    def tearDown(self):
        self.mod._ENGINE = self._old_engine
        if self._old_env is None:
            os.environ.pop("CHIRP_SETTINGS", None)
        else:
            os.environ["CHIRP_SETTINGS"] = self._old_env
        self.tmp.cleanup()

    def _saved(self):
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def test_status_names_a_silent_surface_and_the_one_word_fix(self):
        out = self.mod._slash("status", platform="desktop")
        self.assertIn("this surface (desktop) is silent", out)
        self.assertIn("/chirp on desktop", out)

    def test_status_is_quiet_when_the_surface_is_audible(self):
        out = self.mod._slash("status", platform="cli")
        self.assertNotIn("is silent", out)

    def test_on_surface_adds_it_without_touching_the_master_switch(self):
        out = self.mod._slash("on desktop", platform="desktop")
        self.assertIn("desktop added to surfaces", out)
        saved = self._saved()
        self.assertEqual(saved["surfaces"], ["cli", "tui", "desktop"])
        self.assertTrue(saved["enabled"])
        self.assertTrue(self.engine._allow("desktop"))

    def test_off_surface_removes_only_that_surface(self):
        self.mod._slash("on desktop", platform="desktop")
        out = self.mod._slash("off desktop", platform="desktop")
        self.assertIn("desktop removed from surfaces", out)
        self.assertEqual(self._saved()["surfaces"], ["cli", "tui"])

    def test_bare_on_and_off_still_toggle_the_master_switch(self):
        self.assertIn("chirp off", self.mod._slash("off").lower())
        self.assertFalse(self._saved()["enabled"])
        self.assertIn("chirp on", self.mod._slash("on").lower())
        self.assertTrue(self._saved()["enabled"])

    def test_it_will_not_empty_the_surface_list(self):
        self.settings.write_text(json.dumps({**self._saved(), "surfaces": ["cli"]}), encoding="utf-8")
        self.engine._settings_at = -10.0
        out = self.mod._slash("off cli")
        self.assertIn("refusing", out)
        self.assertEqual(self._saved()["surfaces"], ["cli"])


if __name__ == "__main__":
    unittest.main()
