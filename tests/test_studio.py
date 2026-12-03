"""Unit tests for the chirp Studio HTTP API (stdlib unittest only).

The Studio is the localhost web surface introduced in 0.25.0 and hydrated in
0.26.0. These tests pin the contract the page relies on: state shape, the
token gate, clamping, profile-aware writes and the reset path.

Every test gets a temp plugin dir (chirp.PLUGIN_DIR), a temp HERMES_HOME and a
temp settings file, so the real settings.json and git tree are never touched.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import wave
import zipfile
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

        self.settings_path = root / "settings.json"
        self._seed({"volume": 0.6, "profiles": {"night": {"volume": 0.2, "pack": "default"}},
                    "active_profile": "default", "auto_profiles": []})

        for patcher in (
            mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home),
                                         "CHIRP_SETTINGS": str(self.settings_path)}),
            mock.patch.object(chirp, "PLUGIN_DIR", self.plugin),
            mock.patch.object(chirp, "SOUNDS_DIR", self.plugin / "sounds"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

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
        sep = "&" if "?" in path else "?"
        with urllib.request.urlopen(f"{self.base}{path}{sep}token={token}", timeout=10) as response:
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
        self.assertEqual(state["rotation"], {"enabled": False, "next": "", "count": 0, "packs": []})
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

    def test_settings_phase2_fields(self) -> None:
        _status, state = self._post("/api/settings", {
            "min_gap": 200, "surfaces": "cli, tui, local",
            "quiet": {"from": "23:00", "to": "06:00"},
            "alerts": {"context_pct": 70}})
        self.assertEqual(state["min_gap"], 200)
        self.assertEqual(state["surfaces"], ["cli", "tui", "local"])
        self.assertEqual(state["quiet"], {"from": "23:00", "to": "06:00"})
        self.assertEqual(state["alerts"]["context_pct"], 70)
        saved = self._disk()
        self.assertEqual(saved["min_gap_ms"], 200)
        self.assertEqual(saved["surfaces"], ["cli", "tui", "local"])
        self.assertEqual(saved["quiet_hours"], {"from": "23:00", "to": "06:00"})
        self.assertEqual(saved["alerts"]["context_pct"], 70)
        self.assertIn("kinds", saved["alerts"])

        _status, state = self._post("/api/settings", {
            "quiet": {"from": "99:99", "to": "nope"}, "surfaces": ["BAD SURFACE!", "cli"],
            "pack": "does-not-exist"})
        self.assertEqual(state["quiet"], {"from": "23:00", "to": "06:00"})
        self.assertEqual(state["surfaces"], ["cli"])
        self.assertEqual(state["pack"], "default")

    def test_profile_lifecycle(self) -> None:
        status, state = self._post("/api/profile", {"action": "new", "name": "work"})
        self.assertEqual(status, 200)
        self.assertIn("work", state["profiles"])
        self.assertEqual(state["active_profile"], "work")
        self.assertAlmostEqual(self._disk()["profiles"]["work"]["volume"], 0.6)

        status, state = self._post("/api/profile", {
            "action": "duplicate", "name": "copy", "source": "night"})
        self.assertEqual(status, 200)
        self.assertAlmostEqual(self._disk()["profiles"]["copy"]["volume"], 0.2)
        self.assertEqual(state["active_profile"], "work")

        status, _body = self._post("/api/profile", {"action": "new", "name": "copy"})
        self.assertEqual(status, 409)
        status, _body = self._post("/api/profile", {"action": "new", "name": "default"})
        self.assertEqual(status, 400)

        _status, state = self._post("/api/profile", {"action": "use", "name": "night"})
        self.assertEqual(state["active_profile"], "night")
        self.assertEqual(state["profile"], "night")

        status, _body = self._post("/api/auto_profile", {
            "rules": [{"from": "23:00", "to": "06:00", "profile": "night"}]})
        self.assertEqual(status, 200)
        self.assertEqual(len(self._disk()["auto_profiles"]), 1)

        status, state = self._post("/api/profile", {"action": "delete", "name": "night"})
        self.assertEqual(status, 200)
        self.assertNotIn("night", state["profiles"])
        self.assertEqual(self._disk()["active_profile"], "default")
        self.assertEqual(self._disk()["auto_profiles"], [])
        status, _body = self._post("/api/profile", {"action": "delete", "name": "night"})
        self.assertEqual(status, 404)

    def test_auto_rules_are_validated(self) -> None:
        status, state = self._post("/api/auto_profile", {"rules": [
            {"from": "23:00", "to": "06:00", "profile": "night"},
            {"from": "99:99", "to": "06:00", "profile": "night"},
            {"from": "08:00", "to": "09:00", "profile": "missing"},
            "not a rule",
        ]})
        self.assertEqual(status, 200)
        self.assertEqual(state["auto_rules"], [{"from": "23:00", "to": "06:00", "profile": "night"}])
        status, _body = self._post("/api/auto_profile", {"rules": "nope"})
        self.assertEqual(status, 400)

    def _pack_library(self, pack_id: str = "tiny") -> Path:
        lib = Path(self._tmp.name) / "library"
        lib.mkdir(exist_ok=True)
        zip_path = lib / f"{pack_id}.zip"
        with zipfile.ZipFile(zip_path, "w") as archive:
            for stem, _label in cs.SOUNDS:
                archive.write(self.pack / f"{stem}.wav", f"{pack_id}/{stem}.wav")
        blob = zip_path.read_bytes()
        index = {"schema": 1, "base_url": lib.as_uri().rstrip("/") + "/",
                 "packs": [{"id": pack_id, "title": "Tiny", "zip": f"{pack_id}.zip",
                            "bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}]}
        index_path = lib / "packs.json"
        index_path.write_text(json.dumps(index), encoding="utf-8")
        return index_path

    def _wait_job(self, job_id: str) -> dict:
        state: dict = {}
        for _ in range(200):
            state = self._get(f"/api/pack/job?id={job_id}")
            if state.get("state") != "running":
                break
            time.sleep(0.05)
        return state

    def test_pack_index_install_use_and_rotation(self) -> None:
        state = self._get("/api/state")
        self.assertEqual([row["name"] for row in state["pack_list"]], ["default"])
        self.assertTrue(state["pack_list"][0]["active"])
        self.assertEqual(state["pack_list"][0]["cues"], 16)

        index_path = self._pack_library()
        index = self._get("/api/pack/index?url=" + urllib.parse.quote(index_path.as_uri(), safe=""))
        self.assertEqual(index["packs"][0]["id"], "tiny")
        self.assertFalse(index["packs"][0]["installed"])

        status, body = self._post("/api/pack/install", {
            "id": "tiny", "url": index_path.as_uri()})
        self.assertEqual(status, 200)
        job = self._wait_job(body["job"]["id"])
        self.assertEqual(job["state"], "done", job)
        self.assertTrue((self.home / "chirp-packs" / "tiny").is_dir())

        status, body = self._post("/api/pack/install", {
            "id": "tiny", "url": index_path.as_uri()})
        duplicate = self._wait_job(body["job"]["id"])
        self.assertEqual(duplicate["state"], "failed")

        state = self._get("/api/state")
        self.assertIn("tiny", state["packs"])
        tiny = next(row for row in state["pack_list"] if row["name"] == "tiny")
        self.assertEqual(tiny["cues"], 16)
        self.assertFalse(tiny["active"])

        _status, state = self._post("/api/settings", {"pack": "tiny"})
        self.assertEqual(state["pack"], "tiny")
        self.assertTrue(next(row for row in state["pack_list"] if row["name"] == "tiny")["active"])

        _status, state = self._post("/api/settings", {
            "rotation": {"enabled": True, "packs": ["tiny", "missing"]}})
        self.assertTrue(state["rotation"]["enabled"])
        self.assertEqual(state["rotation"]["packs"], ["tiny"])
        self.assertEqual(state["rotation"]["next"], "tiny")
        self.assertEqual(state["rotation"]["count"], 1)

    def test_wav_upload_assigns_the_cue(self) -> None:
        blob = (self.pack / "boot.wav").read_bytes()
        status, state = self._post("/api/sound/file", {
            "sound": "boot", "filename": "my boot.wav",
            "data": base64.b64encode(blob).decode("ascii")})
        self.assertEqual(status, 200, state)
        self.assertEqual(state["assigned"], {"boot": "my-boot.wav"})
        self.assertTrue((self.pack / "custom" / "my-boot.wav").is_file())
        self.assertEqual(self._disk()["assign"]["boot"], "my-boot.wav")
        self.assertEqual(state["sounds"][0]["file"], "my-boot.wav")

    def test_wav_upload_refuses_non_wav(self) -> None:
        status, _body = self._post("/api/sound/file", {
            "sound": "boot", "filename": "fake.wav",
            "data": base64.b64encode(b"not a wav at all").decode("ascii")})
        self.assertEqual(status, 400)
        self.assertFalse((self.pack / "custom" / "fake.wav").exists())

    def test_pack_delete_guards_and_removal(self) -> None:
        status, body = self._post("/api/pack/install", {
            "id": "tiny", "url": self._pack_library().as_uri()})
        self.assertEqual(status, 200)
        self.assertEqual(self._wait_job(body["job"]["id"])["state"], "done")

        status, _body = self._post("/api/pack/delete", {"name": "default"})
        self.assertEqual(status, 400)
        _status, state = self._post("/api/settings", {"pack": "tiny"})
        self.assertEqual(state["pack"], "tiny")
        status, _body = self._post("/api/pack/delete", {"name": "tiny"})
        self.assertEqual(status, 409)
        _status, state = self._post("/api/settings", {"pack": "default"})
        status, state = self._post("/api/pack/delete", {"name": "tiny"})
        self.assertEqual(status, 200)
        self.assertNotIn("tiny", state["packs"])
        self.assertFalse((self.home / "chirp-packs" / "tiny").exists())
        status, _body = self._post("/api/pack/delete", {"name": "tiny"})
        self.assertEqual(status, 404)

    def test_state_reuses_the_cached_pack_listing(self) -> None:
        """A second poll over an unchanged tree must not list the packs or glob them again."""
        calls: list[str] = []
        real_list = self.ctx.list_packs

        def counting_list() -> list[str]:
            calls.append("list_packs")
            return real_list()

        real_glob = Path.glob

        def counting_glob(path: Path, pattern: str, **kwargs):
            calls.append(f"glob:{pattern}")
            return real_glob(path, pattern, **kwargs)

        self.ctx.list_packs = counting_list
        with mock.patch.object(chirp_studio, "PACK_CACHE_TTL", 60.0):
            first = chirp_studio.build_state(self.ctx)
            calls.clear()
            with mock.patch.object(Path, "glob", counting_glob):
                second = chirp_studio.build_state(self.ctx)
        self.assertEqual(calls, [], "a cache hit must not call list_packs or glob *.wav")
        self.assertEqual(second["packs"], ["default"])
        self.assertEqual(second["pack_list"], first["pack_list"])
        self.assertIsNotNone(self.ctx.pack_cache)

    def test_external_pack_changes_appear_within_the_ttl(self) -> None:
        """A folder dropped in (or removed) outside the Studio shows up once the TTL lapses."""
        with mock.patch.object(chirp_studio, "PACK_CACHE_TTL", 0.0):
            self.assertEqual(chirp_studio.build_state(self.ctx)["packs"], ["default"])
            extra = self.home / "chirp-packs" / "extra"
            extra.mkdir(parents=True)
            _write_wav(extra / "boot.wav")
            (extra / "pack.json").write_text(json.dumps({"title": "Extra Set"}), encoding="utf-8")
            added = chirp_studio.build_state(self.ctx)
            self.assertIn("extra", added["packs"])
            row = next(item for item in added["pack_list"] if item["name"] == "extra")
            self.assertEqual(row["title"], "Extra Set")
            self.assertEqual(row["cues"], 1)
            self.assertFalse(row["active"])

            shutil.rmtree(extra)
            self.assertNotIn("extra", chirp_studio.build_state(self.ctx)["packs"])

    def test_pack_install_and_delete_invalidate_the_listing(self) -> None:
        """Our own install/delete must drop the cache outright, not wait for the TTL."""
        with mock.patch.object(chirp_studio, "PACK_CACHE_TTL", 300.0):
            self.assertEqual(chirp_studio.build_state(self.ctx)["packs"], ["default"])
            status, body = self._post("/api/pack/install", {
                "id": "tiny", "url": self._pack_library().as_uri()})
            self.assertEqual(status, 200)
            self.assertEqual(self._wait_job(body["job"]["id"])["state"], "done")
            self.assertIn("tiny", chirp_studio.build_state(self.ctx)["packs"])

            status, state = self._post("/api/pack/delete", {"name": "tiny"})
            self.assertEqual(status, 200)
            self.assertNotIn("tiny", state["packs"])
            self.assertNotIn("tiny", chirp_studio.build_state(self.ctx)["packs"])

    def test_pack_switch_never_serves_a_stale_active_flag(self) -> None:
        """The rows are cached, but `active` follows the setting on every call."""
        extra = self.home / "chirp-packs" / "extra"
        extra.mkdir(parents=True)
        _write_wav(extra / "boot.wav")
        with mock.patch.object(chirp_studio, "PACK_CACHE_TTL", 60.0):
            first = chirp_studio.build_state(self.ctx)
            self.assertIn("extra", first["packs"])
            _status, state = self._post("/api/settings", {"pack": "extra"})
            self.assertEqual(state["pack"], "extra")
            flags = {row["name"]: row["active"] for row in state["pack_list"]}
            self.assertEqual(flags, {"default": False, "extra": True})
            _status, state = self._post("/api/settings", {"pack": "default"})
            flags = {row["name"]: row["active"] for row in state["pack_list"]}
            self.assertEqual(flags, {"default": True, "extra": False})

    def test_page_is_served_with_the_hydration_hooks(self) -> None:
        with urllib.request.urlopen(self.base + "/", timeout=10) as response:
            page = response.read().decode("utf-8")
        self.assertIn("chirp studio", page)
        self.assertIn("/api/state", page)
        self.assertIn("/api/settings", page)
        self.assertIn("/api/play", page)


    def test_pack_delete_refuses_a_pack_used_by_a_profile(self) -> None:
        custom = self.home / "chirp-packs" / "custom"
        custom.mkdir(parents=True)
        self._seed({"pack": "default", "active_profile": "night",
                    "profiles": {"night": {"pack": "custom"}}})
        code, payload = self._post("/api/pack/delete", {"name": "custom"})
        self.assertEqual(code, 409)
        self.assertIn("profile 'night'", payload["error"])
        self.assertTrue(custom.is_dir())

    def test_new_profile_snapshot_keeps_every_profile_key(self) -> None:
        code, _state = self._post("/api/profile", {"action": "new", "name": "copy"})
        self.assertEqual(code, 200)
        snapshot = self._disk()["profiles"]["copy"]
        self.assertEqual(set(snapshot), set(cs.PROFILE_KEYS))

    def test_unreadable_settings_is_never_overwritten(self) -> None:
        broken = '{ not valid json'
        self.settings_path.write_text(broken, encoding="utf-8")
        code, payload = self._post("/api/settings", {"volume": 0.3})
        self.assertEqual(code, 500)
        self.assertIn("refusing to overwrite", payload["error"])
        self.assertEqual(self.settings_path.read_text(encoding="utf-8"), broken)
        code, _payload = self._post("/api/profile", {"action": "use", "name": "default"})
        self.assertEqual(code, 500)
        self.assertEqual(self.settings_path.read_text(encoding="utf-8"), broken)


    # ------------------------------------------------------------------ my sounds

    def _put_custom(self, name: str, ms: int = 120) -> Path:
        path = self.pack / "custom" / name
        _write_wav(path, ms)
        return path

    def test_sound_library_lists_custom_files_and_assignments(self) -> None:
        self._put_custom("airhorn.wav", 300)
        status, state = self._post("/api/sound/assign",
                                   {"sound": "done", "file": "custom/airhorn.wav"})
        self.assertEqual(status, 200, state)
        lib = state["library"]
        self.assertEqual(lib["pack"], "default")
        row = next(item for item in lib["files"] if item["name"] == "airhorn.wav")
        self.assertEqual(row["ms"], 300)
        self.assertEqual(row["assigned"], ["done"])
        self.assertEqual(lib["assign"], {"done": "custom/airhorn.wav"})
        self.assertIn("done.wav", lib["pack_files"])
        self.assertEqual(state["assign"], {"done": "custom/airhorn.wav"})
        self.assertEqual(self._sound(state, "done")["file"], "airhorn.wav")

    def test_sound_assign_clear_and_validation(self) -> None:
        self._put_custom("bell.wav")
        status, _state = self._post("/api/sound/assign", {"sound": "boot", "file": "bell.wav"})
        self.assertEqual(status, 200)
        self.assertEqual(self._disk()["assign"], {"boot": "custom/bell.wav"})
        status, _state = self._post("/api/sound/assign", {"sound": "boot", "file": "boot.wav"})
        self.assertEqual(status, 200)
        self.assertEqual(self._disk()["assign"], {"boot": "boot.wav"})
        status, _state = self._post("/api/sound/assign", {"sound": "boot", "file": ""})
        self.assertEqual(status, 200)
        self.assertNotIn("assign", self._disk())
        self.assertEqual(self._post("/api/sound/assign", {"sound": "nope", "file": "boot.wav"})[0], 400)
        self.assertEqual(self._post("/api/sound/assign", {"sound": "boot", "file": "../evil.wav"})[0], 400)
        self.assertEqual(self._post("/api/sound/assign", {"sound": "boot", "file": "missing.wav"})[0], 404)

    def test_sound_upload_without_a_cue_lands_in_the_library(self) -> None:
        blob = (self.pack / "boot.wav").read_bytes()
        status, state = self._post("/api/sound/file", {
            "filename": "library boot.wav",
            "data": base64.b64encode(blob).decode("ascii")})
        self.assertEqual(status, 200, state)
        self.assertEqual(state["added"], "library-boot.wav")
        self.assertTrue((self.pack / "custom" / "library-boot.wav").is_file())
        self.assertNotIn("assign", self._disk())
        self.assertEqual([row["name"] for row in state["library"]["files"]], ["library-boot.wav"])

    def test_sound_delete_moves_to_trash_and_prunes_assignments(self) -> None:
        path = self._put_custom("gone.wav")
        self._post("/api/sound/assign", {"sound": "done", "file": "gone.wav"})
        status, state = self._post("/api/sound/delete", {"name": "gone.wav"})
        self.assertEqual(status, 200, state)
        self.assertFalse(path.exists())
        trash = self.plugin / "trash"
        self.assertTrue(any(entry.name.endswith("gone.wav") for entry in trash.iterdir()))
        self.assertNotIn("assign", self._disk())
        self.assertEqual(state["library"]["files"], [])
        self.assertEqual(self._post("/api/sound/delete", {"name": "gone.wav"})[0], 404)
        self.assertEqual(self._post("/api/sound/delete", {"name": "../settings.json"})[0], 400)

    def test_audition_restores_the_assign_map(self) -> None:
        self._put_custom("peek.wav")
        self._post("/api/sound/assign", {"sound": "done", "file": "peek.wav"})
        played: list[tuple] = []
        with mock.patch.object(self.engine, "play",
                               side_effect=lambda *args, **kwargs: played.append(args) or True):
            status, body = self._post("/api/sound/audition", {"name": "peek.wav"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(played[0][0], "__audition__")
        self.assertEqual(self._disk().get("assign"), {"done": "custom/peek.wav"})
        self.assertNotIn("__audition__", json.dumps(self._disk()))

    def test_state_carries_the_effective_morph(self) -> None:
        status, state = self._post("/api/settings", {"morph": {"pitch": 5, "echo": 0.4}})
        self.assertEqual(status, 200)
        self.assertEqual(state["morph"]["pitch"], 5)
        self.assertEqual(state["morph"]["tape"], 1)
        fresh = self._get("/api/state")
        self.assertEqual(fresh["morph"]["echo"], 0.4)
        status, state = self._post("/api/settings",
                                   {"sound": "done", "sound_morph_params": {
                                       "pitch": -3, "humanise": 0.4, "reverse": True}})
        self.assertEqual(status, 200)
        self.assertEqual(state["per_sound_morph"]["done"]["pitch"], -3)
        self.assertEqual(state["per_sound_morph"]["done"]["humanise"], 0.4)
        self.assertTrue(state["per_sound_morph"]["done"]["reverse"])


    # -------------------------------------------------------------- custom events

    def test_events_payload_lists_presets_hooks_and_monitor(self) -> None:
        payload = self._get("/api/events")
        self.assertEqual(payload["bindings"], [])
        self.assertTrue(payload["presets"])
        labels = {preset["label"] for preset in payload["presets"]}
        self.assertIn("a specific tool finishes", labels)
        self.assertIn("post_tool_call", payload["hooks"])
        self.assertIn("tool_name", payload["fields"])
        self.assertEqual(payload["sounds"], [stem for stem, _ in cs.SOUNDS])
        self.assertEqual(payload["recent"], [])
        self.assertTrue(payload["monitor"])

    def test_events_add_validates_and_roundtrips(self) -> None:
        self._put_custom("airhorn.wav")
        bindings = [
            {"hook": "post_tool_call", "field": "tool_name", "regex": "^terminal$",
             "sound": "tool_term", "cooldown_ms": 250, "enabled": True,
             "label": "a specific tool finishes", "detail": "terminal"},
            {"hook": "not_a_hook", "sound": "done"},
            {"hook": "subagent_stop", "regex": "([", "sound": "done"},
            {"hook": "on_stream_start", "sound": "airhorn.wav"},
            {"hook": "on_session_open", "sound": "labelled", "enabled": False,
             "label": "a session opens"},
        ]
        status, payload = self._post("/api/events", {"bindings": bindings})
        self.assertEqual(status, 200, payload)
        kept = payload["bindings"]
        self.assertEqual(len(kept), 3)
        self.assertEqual(kept[0]["regex"], "^terminal$")
        self.assertEqual(kept[0]["cooldown_ms"], 250)
        self.assertEqual(kept[1]["sound"], "airhorn.wav")
        self.assertEqual(kept[1]["hook"], "on_stream_start")
        self.assertFalse(kept[2]["enabled"])
        self.assertTrue(kept[2]["label"])            # the label survives, the unknown sound becomes a cue
        self.assertEqual(self._disk()["events"], kept)
        status, _body = self._post("/api/events", {"bindings": "nope"})
        self.assertEqual(status, 400)

    def test_event_monitor_reads_and_clears(self) -> None:
        log = self.plugin / "events.jsonl"
        log.write_text("\n".join([
            json.dumps({"ts": "2026-12-03T10:00:00", "hook": "post_tool_call",
                        "fields": {"tool_name": "terminal"}}),
            "{ not json",
            json.dumps({"ts": "2026-12-03T10:00:09", "hook": "subagent_stop", "fields": {}}),
        ]) + "\n", encoding="utf-8")
        payload = self._get("/api/events")
        self.assertEqual([row["hook"] for row in payload["recent"]],
                         ["subagent_stop", "post_tool_call"])
        self.assertEqual(payload["recent"][1]["fields"], {"tool_name": "terminal"})
        status, body = self._post("/api/events/clear", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(log.read_text(encoding="utf-8"), "")

    def test_custom_wav_is_reachable_by_name(self) -> None:
        self._put_custom("airhorn.wav")
        self.assertEqual(self.engine._stem_path("airhorn.wav").name, "airhorn.wav")
        self.assertEqual(self.engine._stem_path("airhorn").parent.name, "custom")

    def test_monitor_toggle_is_a_global_key(self) -> None:
        status, _state = self._post("/api/settings", {"monitor": False})
        self.assertEqual(status, 200)
        self.assertFalse(self._disk()["monitor"])
        payload = self._get("/api/events")
        self.assertFalse(payload["monitor"])


    # --------------------------------------------------------------- alerts page

    def test_alerts_payload_defaults_and_kinds(self) -> None:
        payload = self._get("/api/alerts")
        cfg = payload["config"]
        self.assertTrue(cfg["enabled"])
        self.assertTrue(cfg["balloon"])
        self.assertEqual(cfg["context_pct"], 80)
        self.assertEqual(cfg["stall_min"], 5)
        self.assertEqual(cfg["repeat_min"], 10)
        self.assertEqual(set(cfg["kinds"]), {key for key, _label in chirp_studio.ALERT_KINDS})
        self.assertTrue(all(cfg["kinds"].values()))
        self.assertEqual([row["id"] for row in payload["kinds"]],
                         [key for key, _label in chirp_studio.ALERT_KINDS])
        self.assertEqual(payload["recent"], [])
        self.assertEqual(payload["profile"], "default")

    def test_alerts_patch_lands_in_the_active_profile_layer(self) -> None:
        self._seed({"pack": "default", "active_profile": "night",
                    "profiles": {"night": {"volume": 0.2}},
                    "alerts": {"context_pct": 60}})
        status, payload = self._post("/api/alerts", {
            "context_pct": 70, "stall_min": 0, "repeat_min": 30,
            "kinds": {"stall": False, "bogus": False}})
        self.assertEqual(status, 200, payload)
        cfg = payload["config"]
        self.assertEqual(cfg["context_pct"], 70)
        self.assertEqual(cfg["stall_min"], 0)
        self.assertEqual(cfg["repeat_min"], 30)
        self.assertFalse(cfg["kinds"]["stall"])
        self.assertTrue(cfg["kinds"]["context"])
        self.assertNotIn("bogus", cfg["kinds"])

        disk = self._disk()
        night = disk["profiles"]["night"]["alerts"]
        self.assertEqual(night["context_pct"], 70)
        self.assertEqual(night["stall_min"], 0)
        self.assertFalse(night["kinds"]["stall"])
        self.assertTrue(night["kinds"]["model_dropout"])
        self.assertEqual(disk["alerts"], {"context_pct": 60})   # the base layer is untouched

        status, payload = self._post("/api/alerts", {"context_pct": 500, "stall_min": -4})
        self.assertEqual(status, 200)
        self.assertEqual(payload["config"]["context_pct"], 100)
        self.assertEqual(payload["config"]["stall_min"], 0)

    def test_alert_test_and_clear(self) -> None:
        raised: list[tuple] = []
        with mock.patch.object(self.engine, "alert",
                               side_effect=lambda kind, message, **kw: raised.append((kind, message)) or True):
            status, body = self._post("/api/alerts/test", {"kind": "context"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(raised[0][0], "context")
        self.assertEqual(self._post("/api/alerts/test", {"kind": "nope"})[0], 400)

        log = self.plugin / "alerts.jsonl"
        log.write_text(json.dumps({"ts": "2026-12-03T09:00:00", "kind": "stall",
                                   "severity": "warning", "message": "turn slow"}) + "\n",
                       encoding="utf-8")
        payload = self._get("/api/alerts")
        self.assertEqual(payload["recent"][0]["kind"], "stall")
        self.assertEqual(payload["recent"][0]["message"], "turn slow")
        status, body = self._post("/api/alerts/clear", {})
        self.assertEqual(status, 200)
        self.assertEqual(log.read_text(encoding="utf-8"), "")


    # -------------------------------------------------------------- utilities

    def test_settings_export_and_import_roundtrip(self) -> None:
        self._put_custom("airhorn.wav")
        self._post("/api/sound/assign", {"sound": "done", "file": "airhorn.wav"})
        with urllib.request.urlopen(
                f"{self.base}/api/settings/export?token={self.ctx.token}", timeout=10) as response:
            self.assertIn("attachment", response.headers.get("Content-Disposition", ""))
            exported = json.loads(response.read())
        self.assertEqual(exported["chirp-export"], cs.EXPORT_VERSION)
        self.assertEqual(exported["settings"]["assign"], {"done": "custom/airhorn.wav"})

        status, _state = self._post("/api/settings", {"volume": 0.15})
        self.assertEqual(status, 200)
        self.assertAlmostEqual(self._disk()["volume"], 0.15)
        status, state = self._post("/api/settings/import", {"data": exported})
        self.assertEqual(status, 200, state)
        self.assertTrue(state["imported"])
        self.assertAlmostEqual(self._disk()["volume"], 0.6)
        self.assertEqual(self._disk()["assign"], {"done": "custom/airhorn.wav"})

        status, _body = self._post("/api/settings/import", {"data": {"chirp-export": 99, "settings": {}}})
        self.assertEqual(status, 400)
        status, _body = self._post("/api/settings/import", {"data": "nope"})
        self.assertEqual(status, 400)

    def test_diagnostics_text_and_zip(self) -> None:
        with urllib.request.urlopen(
                f"{self.base}/api/diagnostics?token={self.ctx.token}", timeout=20) as response:
            text = response.read().decode("utf-8")
        self.assertIn("chirp", text.lower())
        self.assertIn("test", text)          # the version the Studio was built with
        with urllib.request.urlopen(
                f"{self.base}/api/diagnostics?zip=1&token={self.ctx.token}", timeout=20) as response:
            archive = response.read()
            self.assertIn("attachment", response.headers.get("Content-Disposition", ""))
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            names = set(bundle.namelist())
            self.assertIn("diagnostics.txt", names)
            self.assertIn("settings-redacted.json", names)
            redacted = json.loads(bundle.read("settings-redacted.json"))
        self.assertAlmostEqual(redacted["volume"], 0.6)   # the bundle carries redacted settings

    def test_open_folder_only_known_targets(self) -> None:
        status, body = self._post("/api/open", {"which": "elsewhere"})
        self.assertEqual(status, 400)
        self.assertIn("error", body)
        status, _body = self._post("/api/open", {"which": ""})
        self.assertEqual(status, 400)


    def test_save_endpoints_write_real_files(self) -> None:
        with mock.patch.object(Path, "home", return_value=self.home):
            status, body = self._post("/api/diagnostics/save", {"kind": "zip"})
        self.assertEqual(status, 200, body)
        target = Path(body["path"])
        self.assertTrue(target.is_file())
        self.assertEqual(target.parent, self.home / "Downloads")
        with zipfile.ZipFile(target) as bundle:
            self.assertIn("diagnostics.txt", bundle.namelist())
        with mock.patch.object(Path, "home", return_value=self.home):
            status, body = self._post("/api/settings/export/save", {})
        self.assertEqual(status, 200, body)
        exported = json.loads(Path(body["path"]).read_text(encoding="utf-8"))
        self.assertIn("chirp-export", exported)


if __name__ == "__main__":
    unittest.main()
