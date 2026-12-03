"""Tests for log rotation, export versioning and binding cooldown identity."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
for _entry in (str(REPO_ROOT), str(APP_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import chirp  # noqa: E402
import chirp_diag  # noqa: E402
import chirp_settings  # noqa: E402


class LogRotationTests(unittest.TestCase):
    def _file(self, lines: int) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="chirp-log-test-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "test.log"
        path.write_text("\n".join(f"line {i}" for i in range(lines)) + "\n", encoding="utf-8")
        return path

    def test_rotate_log_keeps_the_newest_lines(self) -> None:
        path = self._file(5000)
        chirp_settings.rotate_log(path, max_bytes=1024, keep_lines=100)
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 100)
        self.assertEqual(lines[-1], "line 4999")

    def test_rotate_log_is_a_noop_under_the_limit(self) -> None:
        path = self._file(10)
        before = path.read_bytes()
        chirp_settings.rotate_log(path, max_bytes=1_000_000)
        self.assertEqual(path.read_bytes(), before)

    def test_engine_trim_log_matches(self) -> None:
        path = self._file(800)
        chirp._trim_log(path, max_bytes=512, keep_lines=50)
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 50)
        self.assertEqual(lines[-1], "line 799")


class ExportVersionTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        payload = {"volume": 0.4, "profiles": {"night": {"volume": 0.2}}}
        wrapped = chirp_settings.wrap_export(payload)
        self.assertEqual(wrapped["chirp-export"], chirp_settings.EXPORT_VERSION)
        self.assertEqual(chirp_settings.unwrap_export(wrapped), payload)

    def test_legacy_flat_export_is_accepted(self) -> None:
        flat = {"volume": 0.6}
        self.assertEqual(chirp_settings.unwrap_export(flat), flat)

    def test_unknown_version_raises(self) -> None:
        with self.assertRaises(ValueError):
            chirp_settings.unwrap_export({"chirp-export": 99, "settings": {}})

    def test_missing_settings_raises(self) -> None:
        with self.assertRaises(ValueError):
            chirp_settings.unwrap_export({"chirp-export": 1})

    def test_non_object_raises(self) -> None:
        with self.assertRaises(ValueError):
            chirp_settings.unwrap_export(["not", "settings"])


class PerProfileAlertTests(unittest.TestCase):
    def test_snapshot_carries_alert_thresholds(self) -> None:
        settings = {"alerts": {"context_pct": 55, "stall_min": 2, "kinds": {"context": False}}}
        snapshot = chirp_settings.snapshot(settings)
        self.assertIn("alerts", snapshot)
        self.assertEqual(snapshot["alerts"]["context_pct"], 55)
        self.assertFalse(snapshot["alerts"]["kinds"]["context"])

    def test_build_profile_includes_default_alerts(self) -> None:
        profile = chirp_settings.build_profile("night")
        self.assertIn("alerts", profile)
        self.assertIn("context_pct", profile["alerts"])

    def test_snapshot_is_an_isolated_copy(self) -> None:
        """Every profile constructor goes through snapshot(); it must not alias live settings."""
        settings = {"alerts": {"context_pct": 55}, "surfaces": ["cli"]}
        snap = chirp_settings.snapshot(settings)
        snap["alerts"]["context_pct"] = 10
        snap["surfaces"].append("desktop")
        self.assertEqual(settings["alerts"]["context_pct"], 55)
        self.assertEqual(settings["surfaces"], ["cli"])
        self.assertEqual(set(snap), set(chirp_settings.PROFILE_KEYS))


class BindingKeyTests(unittest.TestCase):
    def test_key_is_content_based_not_index_based(self) -> None:
        first = {"hook": "post_tool_call", "field": "tool_name", "regex": "^terminal$",
                 "sound": "tool_term"}
        same = {"sound": "tool_term", "regex": "^terminal$", "field": "tool_name",
                "hook": "post_tool_call"}
        other = {**first, "regex": "^browser$"}
        self.assertEqual(chirp.Chirp._binding_key(first), chirp.Chirp._binding_key(same))
        self.assertNotEqual(chirp.Chirp._binding_key(first), chirp.Chirp._binding_key(other))

    def test_missing_fields_are_stable(self) -> None:
        self.assertEqual(chirp.Chirp._binding_key({"hook": "x", "sound": "y"}),
                         chirp.Chirp._binding_key({"hook": "x", "sound": "y", "field": ""}))


class PaletteContrastTests(unittest.TestCase):
    def test_contrast_ratio_endpoints(self) -> None:
        self.assertAlmostEqual(chirp_settings.contrast_ratio("#ffffff", "#000000"), 21.0, places=2)
        self.assertAlmostEqual(chirp_settings.contrast_ratio("#123456", "#123456"), 1.0, places=6)

    def test_every_text_pair_passes_aa(self) -> None:
        rows = chirp_settings.contrast_report()
        self.assertGreaterEqual(len(rows), 12)
        for label, ratio, floor, ok in rows:
            self.assertTrue(ok, f"{label} only {ratio:.2f}:1 (needs {floor}:1)")

    def test_palette_carries_every_key_the_panel_draws(self) -> None:
        for key in ("bg", "panel", "row", "accent", "dim", "text", "warn"):
            self.assertIn(key, chirp_settings.PALETTE)


class DottedConfigTests(unittest.TestCase):
    def test_get_path_walks_nested_dicts(self) -> None:
        data = {"alerts": {"context_pct": 55, "kinds": {"stall": False}}, "volume": 0.4}
        self.assertEqual(chirp_settings.get_path(data, "alerts.context_pct"), 55)
        self.assertFalse(chirp_settings.get_path(data, "alerts.kinds.stall"))
        self.assertEqual(chirp_settings.get_path(data, "volume"), 0.4)
        self.assertIsNone(chirp_settings.get_path(data, "alerts.missing"))

    def test_set_path_creates_intermediate_objects(self) -> None:
        data: dict = {}
        chirp_settings.set_path(data, "alerts.context_pct", 60)
        self.assertEqual(data, {"alerts": {"context_pct": 60}})
        chirp_settings.set_path(data, "alerts.kinds.stall", False)
        self.assertEqual(data["alerts"]["kinds"]["stall"], False)
        with self.assertRaises(ValueError):
            chirp_settings.set_path(data, "", 1)


class DiagnosticsBundleTests(unittest.TestCase):
    def test_redact_masks_credential_keys_recursively(self) -> None:
        payload = {"api_key": "abc", "nested": {"auth_token": "xyz", "volume": 0.6},
                   "items": [{"password": "p"}, {"ok": 1}]}
        scrubbed = chirp_diag.redact(payload)
        self.assertEqual(scrubbed["api_key"], "***")
        self.assertEqual(scrubbed["nested"]["auth_token"], "***")
        self.assertEqual(scrubbed["nested"]["volume"], 0.6)
        self.assertEqual(scrubbed["items"][0]["password"], "***")
        self.assertEqual(scrubbed["items"][1]["ok"], 1)

    def test_tail_reports_a_missing_file_instead_of_raising(self) -> None:
        text = chirp_diag.tail(Path(tempfile.gettempdir()) / "chirp-no-such-log.log", 5)
        self.assertIn("(no chirp-no-such-log.log", text)

    def test_redact_scrubs_credentials_inside_urls_and_text(self) -> None:
        token = "sk-" + "abcdefghijklmnop12345"
        payload = {
            "pack_index_url": "https://user:pass@example.com/packs.json?token=abc123&x=1",
            "note": "Authorization: Bearer " + token,
        }
        scrubbed = chirp_diag.redact(payload)
        self.assertIn("example.com", scrubbed["pack_index_url"])
        for secret in ("user", "pass", "abc123"):
            self.assertNotIn(secret, scrubbed["pack_index_url"])
        self.assertNotIn(token, scrubbed["note"])
        self.assertIn("Bearer ***", scrubbed["note"])

    def test_tail_scrubs_credentials_in_log_lines(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="chirp-diag-tail-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "events.jsonl"
        line = '{"url": "https://u:p@host/x?token=zzz999", "note": "api_key=plain"}'
        path.write_text(line + "\n", encoding="utf-8")
        text = chirp_diag.tail(path, 5)
        self.assertIn("host/x", text)
        self.assertNotIn("zzz999", text)
        self.assertNotIn("u:p@", text)
        self.assertNotIn("plain", text)


class TailAndUnsetTests(unittest.TestCase):
    def test_tail_lines_returns_only_the_tail(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="chirp-tail-test-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "lines.log"
        path.write_text("\n".join(f"line {i}" for i in range(1000)) + "\n", encoding="utf-8")
        self.assertEqual(chirp_settings.tail_lines(path, 5),
                         [f"line {i}" for i in range(995, 1000)])

    def test_tail_lines_missing_file_is_empty(self) -> None:
        self.assertEqual(chirp_settings.tail_lines(Path(tempfile.gettempdir()) / "chirp-no.log", 5), [])

    def test_unset_path_removes_only_the_named_key(self) -> None:
        data = {"alerts": {"context_pct": 55, "kinds": {"stall": False}}}
        self.assertTrue(chirp_settings.unset_path(data, "alerts.kinds.stall"))
        self.assertEqual(data["alerts"]["kinds"], {})
        self.assertFalse(chirp_settings.unset_path(data, "alerts.kinds.stall"))
        self.assertFalse(chirp_settings.unset_path(data, "missing.path"))


if __name__ == "__main__":
    unittest.main()
