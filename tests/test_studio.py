"""Unit tests for the chirp Studio HTTP API (stdlib unittest only).

The Studio is the localhost web surface introduced in 0.25.0 and hydrated in
0.26.0. These tests pin the contract the page relies on: state shape, the
token gate, clamping, profile-aware writes and the reset path.

Every test gets a temp plugin dir (chirp.PLUGIN_DIR), a temp HERMES_HOME and a
temp settings file, so the real settings.json and git tree are never touched.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import wave
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
for _entry in (str(REPO_ROOT), str(APP_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import chirp  # noqa: E402
import chirp_settings as cs  # noqa: E402
import chirp_studio  # noqa: E402


class _Ctx:
    """Minimal stand-in for the Hermes plugin context."""

    def __init__(self, config: dict | None = None) -> None:
        self.config = dict(config or {})

    def get_config(self, key, default=None):
        return self.config.get(key, default)


def _write_wav(path: Path, ms: int = 100, rate: int = 22050) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = b"\x00\x01" * int(rate * ms / 1000)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(frames)


class StudioTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="chirp-studio-")
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.plugin = root / "plugin"
        self.pack = self.plugin / "sounds" / "default"
        self.pack.mkdir(parents=True)
        for stem, _label in cs.SOUNDS:
            _write_wav(self.pack / f"{stem}.wav")
        (self.plugin / "settings.json").write_text(json.dumps({"pack": "default"}), encoding="utf-8")
        self.home = root / "home"
        self.home.mkdir()

        for patcher in (
            mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home)}),
            mock.patch.object(chirp, "PLUGIN_DIR", self.plugin),
            mock.patch.object(chirp, "SOUNDS_DIR", self.plugin / "sounds"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.settings_path = root / "settings.json"
        self._seed({"volume": 0.6, "profiles": {"night": {"volume": 0.2, "pack": "default"}},
                    "active_profile": "default", "auto_profiles": []})

        self.engine = chirp.Chirp(_Ctx())
        self.ctx = chirp_studio.StudioContext(
            self.engine, self.settings_path, REPO_ROOT / "app" / "studio.html", "test")
        self.server = chirp_studio.make_server(self.ctx, 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    # ------------------------------------------------------------------ helpers
    def _seed(self, data: dict) -> None:
        self.settings_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _disk(self) -> dict:
        return json.loads(self.settings_path.read_text(encoding="utf-8"))

    def _get(self, path: str, token: str | None = None) -> dict:
        token = self.ctx.token if token is None else token
        with urllib.request.urlopen(f"{self.base}{path}?token={token}", timeout=10) as response:
            return json.loads(response.read())

    def _post(self, path: str, body: dict, token: str | None = None) -> tuple[int, dict]:
        payload = dict(body)
        payload["token"] = self.ctx.token if token is None else token
        request = urllib.request.Request(
            self.base + path, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    @staticmethod
    def _sound(state: dict, stem: str) -> dict:
        return next(item for item in state["sounds"] if item["id"] == stem)

    # -------------------------------------------------------------------- tests
    def test_state_shape_reads_pack_and_durations(self) -> None:
        state = self._get("/api/state")
        self.assertEqual(len(state["sounds"]), 16)
        self.assertEqual(state["profile"], "default")
        self.assertEqual(state["profiles"], ["night"])
        self.assertEqual([item["id"] for item in state["sounds"]], [stem for stem, _ in cs.SOUNDS])
        boot = self._sound(state, "boot")
        self.assertEqual(boot["ms"], 100)
        self.assertTrue(boot["enabled"])
        self.assertAlmostEqual(boot["level"], 1.0)
        self.assertEqual(boot["gap"], 220)
        self.assertEqual(boot["morph"], "clean")
        self.assertEqual(boot["file"], "boot.wav")
        self.assertEqual(state["rotation"], {"enabled": False, "next": "", "count": 0})
        self.assertEqual(state["auto_rules"], [])
        night = next(p for p in state["profile_list"] if p["name"] == "night")
        self.assertAlmostEqual(night["volume"], 0.2)
        self.assertFalse(night["active"])

    def test_token_gate(self) -> None:
        try:
            self._get("/api/state", token="wrong")
            self.fail("GET with a bad token should be refused")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 403)
        status, _body = self._post("/api/settings", {"volume": 0.1}, token="wrong")
        self.assertEqual(status, 403)
        self.assertAlmostEqual(self._disk()["volume"], 0.6)

    def test_master_volume_is_clamped_and_saved(self) -> None:
        status, state = self._post("/api/settings", {"volume": 0.3})
        self.assertEqual(status, 200)
        self.assertAlmostEqual(state["volume"], 0.3)
        self.assertAlmostEqual(self._disk()["volume"], 0.3)
        _status, state = self._post("/api/settings", {"volume": 9})
        self.assertAlmostEqual(state["volume"], 1.0)
        self.assertAlmostEqual(self._disk()["volume"], 1.0)

    def test_per_sound_block_and_reset(self) -> None:
        _status, state = self._post("/api/settings", {
            "sound": "done", "sound_enabled": False, "sound_level": 0.55,
            "sound_trim": 60, "sound_gap": 400, "sound_morph": "lofi"})
        done = self._sound(state, "done")
        self.assertFalse(done["enabled"])
        self.assertAlmostEqual(done["level"], 0.55)
        self.assertEqual(done["trim"], 60)
        self.assertEqual(done["gap"], 400)
        self.assertEqual(done["morph"], "lofi")
        saved = self._disk()["per_sound"]["done"]
        self.assertEqual(saved["trim_ms"], 60)
        self.assertAlmostEqual(saved["volume"], 0.55)
        self.assertEqual(saved["gap_ms"], 400)
        self.assertAlmostEqual(self._disk()["per_sound_morph"]["done"]["tape"], 0.9)

        _status, state = self._post("/api/settings", {"sound": "done", "sound_reset": True})
        done = self._sound(state, "done")
        self.assertTrue(done["enabled"])
        self.assertAlmostEqual(done["level"], 1.0)
        self.assertEqual(done["trim"], 0)
        self.assertEqual(done["gap"], 220)
        self.assertEqual(done["morph"], "clean")
        self.assertNotIn("done", self._disk().get("per_sound", {}))
        self.assertNotIn("done", self._disk().get("per_sound_morph", {}))

    def test_unknown_sound_is_ignored(self) -> None:
        status, _state = self._post("/api/settings", {"sound": "nope", "sound_level": 0.1})
        self.assertEqual(status, 200)
        self.assertNotIn("nope", self._disk().get("per_sound", {}))
        status, _body = self._post("/api/play", {"sound": "nope"})
        self.assertEqual(status, 400)

    def test_profile_writes_never_touch_the_base(self) -> None:
        self._seed({"volume": 0.6, "profiles": {"night": {"volume": 0.2, "pack": "default"}},
                    "active_profile": "night", "auto_profiles": []})
        _status, state = self._post("/api/settings", {"volume": 0.15, "think": True})
        self.assertAlmostEqual(state["volume"], 0.15)
        saved = self._disk()
        self.assertAlmostEqual(saved["profiles"]["night"]["volume"], 0.15)
        self.assertTrue(saved["profiles"]["night"]["think_sounds"])
        self.assertAlmostEqual(saved["volume"], 0.6)
        self.assertNotIn("think_sounds", saved)

    def test_auto_rule_wins_over_active_profile(self) -> None:
        self._seed({"volume": 0.6, "profiles": {"night": {"volume": 0.2, "pack": "default"}},
                    "active_profile": "default",
                    "auto_profiles": [{"from": "00:00", "to": "23:59", "profile": "night"}]})
        state = self._get("/api/state")
        self.assertEqual(state["profile"], "night")
        self.assertEqual(state["active_profile"], "default")
        self.assertEqual(state["auto"], "night")
        self.assertAlmostEqual(state["volume"], 0.2)
        self.assertEqual(state["auto_rules"][0]["profile"], "night")

    def test_page_is_served_with_the_hydration_hooks(self) -> None:
        with urllib.request.urlopen(self.base + "/", timeout=10) as response:
            page = response.read().decode("utf-8")
        self.assertIn("chirp studio", page)
        self.assertIn("/api/state", page)
        self.assertIn("/api/settings", page)
        self.assertIn("/api/play", page)


if __name__ == "__main__":
    unittest.main()
