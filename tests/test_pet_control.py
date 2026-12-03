"""The bird-pet size controls: presets, config reads, and the CLI write path."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

import chirp_pet  # noqa: E402


class PetControlTests(unittest.TestCase):
    def test_presets_and_numbers(self) -> None:
        self.assertEqual(chirp_pet.resolve_size("small"), (0.22, None))
        self.assertEqual(chirp_pet.resolve_size("XL"), (0.8, None))
        self.assertEqual(chirp_pet.resolve_size("0.4"), (0.4, None))
        self.assertEqual(chirp_pet.resolve_size("1.18"), (1.18, None))
        self.assertIsNotNone(chirp_pet.resolve_size("9")[1])
        self.assertIsNotNone(chirp_pet.resolve_size("huge")[1])

    def test_state_reads_display_pet_from_config(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="chirp-pet-")
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "config.yaml").write_text(
            "display:\n  pet:\n    enabled: true\n    slug: chirp\n    scale: 0.22\n"
            "    render_mode: auto\nmodel:\n  default: x\n", encoding="utf-8")
        with mock.patch.object(chirp_pet, "PROFILE_HOME", home):
            state = chirp_pet.state()
        self.assertAlmostEqual(state["scale"], 0.22)
        self.assertTrue(state["enabled"])
        self.assertEqual(state["preset"], "small")

    def test_set_size_calls_hermes_pets_scale(self) -> None:
        calls = []

        def fake_run(args, timeout=30):
            calls.append(args)
            return True, "ok"

        with mock.patch.object(chirp_pet, "_run", fake_run):
            ok, message = chirp_pet.set_size("large")
        self.assertTrue(ok)
        self.assertEqual(calls, [["pets", "scale", "0.5"]])
        self.assertEqual(message, "ok")

    def test_bad_size_reports_without_running(self) -> None:
        with mock.patch.object(chirp_pet, "_run", side_effect=AssertionError("must not run")):
            ok, message = chirp_pet.set_size("enormous")
        self.assertFalse(ok)
        self.assertIn("unknown size", message)


if __name__ == "__main__":
    unittest.main()
