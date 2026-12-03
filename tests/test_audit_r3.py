"""Regression tests for the 2026-12-03 external-audit findings.

Covers the data-integrity, hostile-input and shape-normalisation fixes:
a transient settings read error must never wipe profiles, every surface gets
normalised types, pack URLs cannot reach a network share, the index is bounded,
and 8/24-bit WAVs play instead of silently dying.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import urllib.request
import wave
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(REPO_ROOT), str(REPO_ROOT / "app")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import chirp  # noqa: E402
import chirp_packs  # noqa: E402
import chirp_settings as cs  # noqa: E402


def _write(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class SettingsSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "settings.json"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_transient_read_error_raises_instead_of_wiping(self) -> None:
        _write(self.path, {"volume": 0.2, "profiles": {"night": {"volume": 0.1}}})
        cs._LAST_GOOD.clear()
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("locked")):
            with self.assertRaises(cs.SettingsReadError):
                cs.load(self.path)
        self.assertTrue(self.path.is_file())  # never quarantined
        self.assertFalse(list(self.path.parent.glob("settings.json.corrupt-*")))

    def test_last_good_copy_is_served_after_a_successful_read(self) -> None:
        _write(self.path, {"volume": 0.2})
        cs._LAST_GOOD.clear()
        self.assertAlmostEqual(cs.load(self.path)["volume"], 0.2, 6)
        with mock.patch.object(Path, "read_text", side_effect=OSError("busy")):
            self.assertAlmostEqual(cs.load(self.path)["volume"], 0.2, 6)

    def test_normalize_coerces_a_hostile_file(self) -> None:
        data = {
            "volume": "loud", "min_gap_ms": "x", "surfaces": "cli,tui",
            "per_sound": [1, 2], "alerts": [1], "morph": "loud",
            "profiles": {"night": {"volume": "0.2", "surfaces": "CLI;desktop"}},
            "auto_profiles": ["bad", {"from": "22:00", "to": "07:00", "profile": "night"}],
            "pack_rotation": {"enabled": "yes", "packs": "a"},
        }
        out = cs.normalize(data)
        self.assertAlmostEqual(out["volume"], 0.6, 6)
        self.assertEqual(out["min_gap_ms"], 90)
        self.assertEqual(out["surfaces"], ["cli", "tui"])
        self.assertEqual(out["per_sound"], {})
        self.assertEqual(out["alerts"], {})
        self.assertEqual(out["morph"], {})
        self.assertEqual(out["profiles"]["night"]["surfaces"], ["cli", "desktop"])
        self.assertEqual(len(out["auto_profiles"]), 1)
        self.assertTrue(out["pack_rotation"]["enabled"])
        self.assertEqual(out["pack_rotation"]["packs"], [])

    def test_nan_and_infinity_fall_back_to_defaults(self) -> None:
        out = cs.normalize({"volume": float("nan"), "min_gap_ms": float("inf")})
        self.assertAlmostEqual(out["volume"], 0.6, 6)
        self.assertEqual(out["min_gap_ms"], 90)

    def test_utf8_bom_is_read_not_quarantined(self) -> None:
        self.path.write_bytes("\ufeff".encode("utf-8") + json.dumps({"volume": 0.4}).encode())
        self.assertAlmostEqual(cs.load(self.path)["volume"], 0.4, 6)
        self.assertFalse(list(self.path.parent.glob("*.corrupt-*")))


class PackSafetyTests(unittest.TestCase):
    def test_unc_file_urls_are_refused(self) -> None:
        for url in ("file:////127.0.0.1/share/packs.json",
                    "file://server/share/packs.json",
                    "FILE:////attacker/share/packs.json"):
            with self.assertRaises(chirp_packs.PackError):
                chirp_packs.fetch_index(url)
        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.validate_index({"schema": 1, "base_url": "file:////server/share",
                                        "packs": []})

    def test_local_file_index_is_still_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "packs.json"
            _write(index, {"schema": 1, "base_url": "file:///" + tmp.replace("\\", "/"),
                           "packs": [{"id": "demo", "zip": "demo.zip",
                                      "sha256": "0" * 64, "bytes": 10}]})
            self.assertEqual([p["id"] for p in chirp_packs.fetch_index(index.as_uri())["packs"]],
                             ["demo"])

    def test_index_body_is_capped(self) -> None:
        class FakeResponse:
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size=-1):
                return b"x" * (chirp_packs.MAX_INDEX_BYTES + 1)

        with mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse()):
            with self.assertRaises(chirp_packs.PackError):
                chirp_packs.fetch_index("https://example.test/packs.json")

    def test_install_refuses_a_case_variant_of_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            entry = {"id": "Default", "zip": "Default.zip", "sha256": "0" * 64, "bytes": 10}
            with self.assertRaises(chirp_packs.PackError):
                chirp_packs.install(entry, "https://example.test/", Path(tmp))


class WavFormatTests(unittest.TestCase):
    def _wav(self, width: int, frames: int, rate: int = 8000) -> Path:
        path = Path(self.temp.name) / f"w{width}.wav"
        with wave.open(str(path), "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(width)
            writer.setframerate(rate)
            if width == 1:
                writer.writeframes(bytes([128] * frames))
            elif width == 3:
                writer.writeframes(b"\x00\x00\x00" * frames)
            else:
                writer.writeframes(b"\x00\x00" * frames)
        return path

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_8bit_and_24bit_pcm_are_converted(self) -> None:
        for width in (1, 3):
            frames, rate = chirp._read_trimmed(self._wav(width, 800))
            self.assertEqual(rate, 8000)
            self.assertEqual(len(frames), 1600)  # 800 samples * 2 bytes

    def test_long_cues_are_truncated_to_the_cap(self) -> None:
        rate = 8000
        frames, _rate = chirp._read_trimmed(self._wav(2, rate * 12))
        self.assertLessEqual(len(frames), int(rate * chirp.MAX_CUE_SECONDS) * 2)


class LogBatchTests(unittest.TestCase):
    def test_pending_lines_are_capped_when_the_file_cannot_be_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "not-a-file"  # a directory: every write fails
            target.mkdir()
            batch = chirp._LogBatch(interval=3600, max_lines=8)
            for index in range(chirp.MAX_PENDING_LINES + 50):
                batch.append(target, {"i": index})
            self.assertLessEqual(batch.pending(), chirp.MAX_PENDING_LINES)


if __name__ == "__main__":
    unittest.main()
