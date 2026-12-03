"""Unit tests for the chirp plugin engine and DSP (stdlib unittest only).

Run from the repo root with the panel venv:

    app/.venv/Scripts/python.exe -m unittest discover -s tests -v

(or `python -m unittest discover -s tests -v` on a POSIX host).

Every engine test gets its own temp plugin dir (chirp.PLUGIN_DIR) and temp
HERMES_HOME, so the real settings.json, sounds and git tree are never touched.
"""

from __future__ import annotations

import copy
import io
import json
import os
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
for _entry in (str(REPO_ROOT), str(APP_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import chirp
import chirp_dsp
import chirp_settings

BOOT_WAV = Path(chirp.SOUNDS_DIR) / "default" / "boot.wav"


class _Ctx:
    """Minimal stand-in for the Hermes plugin context."""

    def __init__(self, config: dict | None = None) -> None:
        self.config = dict(config or {})

    def get_config(self, key, default=None):
        return self.config.get(key, default)


def _default_settings() -> dict:
    return copy.deepcopy(chirp_settings.DEFAULTS)


def _write_wav(path: Path, frames: bytes = b"\x00\x01" * 100, rate: int = 44100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(frames)


class EngineTests(unittest.TestCase):
    # ------------------------------------------------------------------ helpers

    def _make_engine(self, settings: dict) -> tuple[Path, Path, chirp.Chirp]:
        """A Chirp wired to an isolated temp plugin dir and temp HERMES_HOME."""
        tmp = tempfile.TemporaryDirectory(prefix="chirp-test-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        plugin_dir = root / "plugin"
        plugin_dir.mkdir()
        (plugin_dir / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        home = root / "home"
        home.mkdir()
        env = mock.patch.dict(os.environ, {"HERMES_HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        patcher = mock.patch.object(chirp, "PLUGIN_DIR", plugin_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        return plugin_dir, home, chirp.Chirp(_Ctx())

    # --------------------------------------------------- (1) WAV container format

    def test_wrap_wav_builds_a_complete_riff_image(self) -> None:
        frames = b"\x00\x01" * 512
        image = chirp._wrap_wav(frames, 44100)

        self.assertIsInstance(image, bytes)
        self.assertEqual(image[:4], b"RIFF")
        self.assertEqual(image[8:12], b"WAVE")
        self.assertEqual(len(image), 44 + len(frames))
        with wave.open(io.BytesIO(image), "rb") as reader:
            self.assertEqual(reader.getnchannels(), 1)
            self.assertEqual(reader.getsampwidth(), 2)
            self.assertEqual(reader.getframerate(), 44100)
            self.assertEqual(reader.getnframes(), len(frames) // 2)
            self.assertEqual(reader.readframes(reader.getnframes()), frames)

    def test_wrap_wav_keeps_the_sample_rate_it_is_given(self) -> None:
        image = chirp._wrap_wav(b"\x10\x20" * 64, 22050)

        self.assertEqual(image[:4], b"RIFF")
        self.assertEqual(image[8:12], b"WAVE")
        with wave.open(io.BytesIO(image), "rb") as reader:
            self.assertEqual(reader.getframerate(), 22050)
            self.assertEqual(reader.getnframes(), 64)

    # ------------------------------------------------------- (2) boot via _buffer

    def test_buffer_boot_returns_riff_from_the_real_pack(self) -> None:
        self.assertTrue(BOOT_WAV.is_file(), f"missing fixture: {BOOT_WAV}")
        _plugin_dir, _home, engine = self._make_engine(_default_settings())

        expected_path = Path(chirp.SOUNDS_DIR) / "default" / "boot.wav"
        self.assertEqual(engine._stem_path("boot"), expected_path)

        image = engine._buffer("boot", 0.6, 0, (0.0, 1.0, False, 16, 0.0, 0.0, 0.0), 0.0)

        self.assertIsNotNone(image)
        self.assertIsInstance(image, bytes)
        self.assertEqual(image[:4], b"RIFF")
        self.assertEqual(image[8:12], b"WAVE")
        raw_frames, rate = chirp._read_trimmed(expected_path, 0)
        with wave.open(io.BytesIO(image), "rb") as reader:
            self.assertEqual(reader.getnchannels(), 1)
            self.assertEqual(reader.getsampwidth(), 2)
            self.assertEqual(reader.getframerate(), rate)
            self.assertEqual(reader.getnframes(), len(raw_frames) // 2)
            self.assertGreater(reader.getnframes(), 0)

    def test_buffer_reuses_cache_until_the_pack_file_changes(self) -> None:
        _plugin_dir, home, engine = self._make_engine(
            {**_default_settings(), "pack": "testpack"})
        pack = home / "chirp-packs" / "testpack"
        boot = pack / "boot.wav"
        _write_wav(boot, b"\x00\x10" * 100)

        with mock.patch.object(chirp, "_read_trimmed", wraps=chirp._read_trimmed) as read:
            first = engine._buffer("boot", 0.6)
            second = engine._buffer("boot", 0.6)
        self.assertIsNotNone(first)
        self.assertEqual(read.call_count, 1)      # frames cached, not re-decoded
        self.assertEqual(first, second)           # same frames + volume -> same WAV
        self.assertEqual(len(engine._cache), 1)

        _write_wav(boot, b"\x00\x10" * 400)
        os.utime(boot, ns=(time.time_ns(), time.time_ns()))
        third = engine._buffer("boot", 0.6)

        self.assertIsNotNone(third)
        self.assertNotEqual(third, first)         # new stamp -> re-read
        self.assertGreater(len(third), len(first))

    def test_volume_sweep_reuses_one_frame_entry(self) -> None:
        _plugin_dir, _home, engine = self._make_engine(_default_settings())
        buffers = [engine._buffer("boot", volume) for volume in (0.2, 0.4, 0.6, 0.8, 1.0)]
        self.assertTrue(all(buffers))
        self.assertEqual(len(engine._cache), 1)   # volume is NOT part of the key
        self.assertEqual(len(set(buffers)), 5)    # every play scaled its own copy

        def peak(image: bytes) -> int:
            with wave.open(io.BytesIO(image), "rb") as reader:
                frames = reader.readframes(reader.getnframes())
            return max(abs(value) for value in
                       (int.from_bytes(frames[i:i + 2], "little", signed=True)
                        for i in range(0, len(frames), 2)))

        self.assertLess(peak(buffers[0]), peak(buffers[-1]))

    # --------------------------------------------------------------- (3) morph

    def test_morph_pitch_keeps_the_sample_count(self) -> None:
        frames, rate = chirp._read_trimmed(BOOT_WAV, 0)
        self.assertGreater(len(frames), 0)
        self.assertEqual(len(frames) % 2, 0)

        morphed = chirp_dsp.morph(frames, rate, pitch=7)

        self.assertIsInstance(morphed, bytes)
        self.assertEqual(len(morphed), len(frames))
        self.assertEqual(len(morphed) // 2, len(frames) // 2)
        self.assertNotEqual(morphed, frames)

    # ---------------------------------------------------- (4) profile overlay

    def test_night_profile_overlays_volume(self) -> None:
        settings = _default_settings()
        settings["profiles"] = {"night": {"volume": 0.25, "tool_sounds": False}}
        settings["active_profile"] = "night"
        _plugin_dir, _home, engine = self._make_engine(settings)

        self.assertAlmostEqual(engine._volume(), 0.25, places=6)
        self.assertFalse(engine.group_enabled("tool"))

    def test_default_profile_keeps_the_base_volume(self) -> None:
        settings = _default_settings()
        settings["profiles"] = {"night": {"volume": 0.25, "tool_sounds": False}}
        settings["active_profile"] = "default"
        _plugin_dir, _home, engine = self._make_engine(settings)

        self.assertAlmostEqual(engine._volume(), 0.6, places=6)
        self.assertTrue(engine.group_enabled("tool"))

    def test_night_preset_snapshot_matches_the_preset(self) -> None:
        night = chirp_settings.build_profile("night")

        self.assertEqual(set(night), set(chirp_settings.PROFILE_KEYS))
        self.assertEqual(night["volume"], 0.25)
        self.assertFalse(night["tool_sounds"])
        self.assertEqual(night["morph"]["pitch"], -2)

    # --------------------------------------------------------- (5) quiet hours

    def test_profile_overlays_alert_thresholds(self) -> None:
        settings = _default_settings()
        settings["alerts"] = {**settings["alerts"], "context_pct": 80}
        settings["profiles"] = {"quiet": {"alerts": {"context_pct": 50, "stall_min": 2}}}
        settings["active_profile"] = "quiet"
        _plugin_dir, _home, engine = self._make_engine(settings)

        cfg = engine._alert_cfg()
        self.assertEqual(cfg["context_pct"], 50)
        self.assertEqual(cfg["stall_min"], 2)

    def test_quiet_hours_block_play_unless_forced(self) -> None:
        now = time.localtime()
        minutes = now.tm_hour * 60 + now.tm_min
        start = (minutes - 120) % 1440
        end = (minutes + 120) % 1440
        settings = _default_settings()
        settings["quiet_hours"] = {
            "from": f"{start // 60:02d}:{start % 60:02d}",
            "to": f"{end // 60:02d}:{end % 60:02d}",
        }
        _plugin_dir, _home, engine = self._make_engine(settings)

        self.assertTrue(engine._quiet_now())
        # The block below must come from quiet hours, not from another gate.
        self.assertTrue(engine._enabled())
        self.assertTrue(engine._allow(None))
        self.assertTrue(engine._sound_cfg("boot")["enabled"])

        submitted: list[tuple[str, bytes]] = []
        engine._player.submit = lambda label, buf: submitted.append((label, buf))

        self.assertFalse(engine.play("boot"))
        self.assertEqual(submitted, [])

        self.assertTrue(engine.play("boot", force=True))
        self.assertEqual(len(submitted), 1)
        self.assertEqual(submitted[0][0], "boot")
        self.assertIsInstance(submitted[0][1], bytes)
        self.assertEqual(submitted[0][1][:4], b"RIFF")

    # ------------------------------------------------------ (6) event bindings

    def test_event_binding_dispatches_only_for_matching_tool(self) -> None:
        settings = _default_settings()
        settings["events"] = [{
            "hook": "post_tool_call",
            "field": "tool_name",
            "regex": "^terminal$",
            "sound": "tool_net",
        }]
        plugin_dir, _home, engine = self._make_engine(settings)
        engine._sessions["s1"] = "cli"

        calls: list[tuple[tuple, dict]] = []
        engine.play = lambda *args, **kwargs: calls.append((args, kwargs)) or True
        handler = engine.custom_hook("post_tool_call")

        handler(tool_name="terminal", session_id="s1")
        self.assertEqual(len(calls), 1)
        args, kwargs = calls[0]
        self.assertEqual(args, ("tool_net",))
        self.assertEqual(kwargs["platform"], "cli")
        self.assertEqual(kwargs["event"], "event:post_tool_call")
        self.assertEqual(kwargs["detail"], "terminal")

        handler(tool_name="read_file", session_id="s1")
        handler(tool_name="terminal_extra", session_id="s1")
        handler(tool_name="Terminal ", session_id="s1")
        self.assertEqual(len(calls), 1)

        chirp.flush_logs()  # the monitor batches: drain before reading
        events = (plugin_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(events), 1)
        first = json.loads(events[0])
        self.assertEqual(first["hook"], "post_tool_call")
        self.assertEqual(first["fields"]["tool_name"], "terminal")

    # ------------------------------------------------- (8) pack rotation
    def _make_rotating_engine(self, installed: list[str], chosen: list[str]) -> tuple[Path, Path, chirp.Chirp]:
        settings = _default_settings()
        settings["pack_rotation"] = {"enabled": True, "packs": chosen}
        plugin_dir, home, engine = self._make_engine(settings)
        for name in installed:
            _write_wav(home / "chirp-packs" / name / "boot.wav")
        engine._player.submit = lambda *_args: None
        return plugin_dir, home, engine

    def test_rotation_cycles_the_chosen_packs_per_session(self) -> None:
        plugin_dir, _home, engine = self._make_rotating_engine(
            ["alpha", "beta", "gamma"], ["alpha", "beta", "gamma"])

        picks = []
        for _ in range(4):
            engine.hook_session_start(session_id="s", platform="cli")
            picks.append(engine._pack_dir().name)

        self.assertEqual(picks, ["alpha", "beta", "gamma", "alpha"])
        state = json.loads((plugin_dir / "rotation.json").read_text(encoding="utf-8"))
        self.assertEqual(state["next"], 4)
        self.assertEqual(engine.rotation_next_pack(), "beta")

    def test_rotation_skips_packs_that_are_not_installed(self) -> None:
        _plugin_dir, _home, engine = self._make_rotating_engine(
            ["beta"], ["missing", "beta"])

        engine.hook_session_start(platform="cli")

        self.assertEqual(engine._pack_dir().name, "beta")

    def test_rotation_does_not_advance_for_silent_surfaces(self) -> None:
        plugin_dir, _home, engine = self._make_rotating_engine(
            ["alpha", "beta"], ["alpha", "beta"])

        engine.hook_session_start(session_id="bot", platform="telegram")

        self.assertFalse((plugin_dir / "rotation.json").exists())
        self.assertEqual(engine._pack_dir().name, "default")

    def test_rotation_off_keeps_the_selected_pack(self) -> None:
        settings = _default_settings()
        settings["pack"] = "beta"
        settings["pack_rotation"] = {"enabled": False, "packs": ["alpha", "beta"]}
        plugin_dir, home, engine = self._make_engine(settings)
        _write_wav(home / "chirp-packs" / "beta" / "boot.wav")
        engine._player.submit = lambda *_args: None

        engine.hook_session_start(platform="cli")

        self.assertEqual(engine._pack_dir().name, "beta")
        self.assertIsNone(engine.rotation_next_pack())
        self.assertFalse((plugin_dir / "rotation.json").exists())

    # --------------------------------------------------- (9) thinking tick

    def test_thinking_tick_is_opt_in(self) -> None:
        _plugin_dir, _home, engine = self._make_engine(_default_settings())
        self.assertFalse(engine.group_enabled("think"))

        settings = _default_settings()
        settings["think_sounds"] = True
        _plugin_dir, _home, engine = self._make_engine(settings)
        self.assertTrue(engine.group_enabled("think"))

    def test_stream_start_plays_think_only_when_enabled(self) -> None:
        settings = _default_settings()
        settings["think_sounds"] = True
        _plugin_dir, _home, engine = self._make_engine(settings)
        calls: list[tuple[tuple, dict]] = []
        engine.play = lambda *args, **kwargs: calls.append((args, kwargs)) or True

        engine.custom_hook("on_stream_start")(surface="cli", session_id="s1")

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], ("think",))
        self.assertEqual(calls[0][1]["platform"], "cli")
        self.assertEqual(calls[0][1]["event"], "stream_start")

        settings["think_sounds"] = False
        _plugin_dir, _home, engine = self._make_engine(settings)
        calls = []
        engine.play = lambda *args, **kwargs: calls.append((args, kwargs)) or True
        engine.custom_hook("on_stream_start")(surface="cli")
        self.assertEqual(calls, [])

    # ------------------------------------------------ (10) bounded memory

    def test_buffer_cache_is_bounded(self) -> None:
        _plugin_dir, _home, engine = self._make_engine(_default_settings())
        with mock.patch.object(chirp, "MAX_BUFFER_CACHE", 3):
            for trim in (0, 10, 20, 30, 40):
                engine._buffer("boot", 0.5, trim_ms=trim)
        self.assertLessEqual(len(engine._cache), 3)

    def test_event_log_batches_until_flush_or_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            batch = chirp._LogBatch(interval=3600, max_lines=4)
            for index in range(3):
                batch.append(path, {"i": index})
            self.assertFalse(path.exists())      # held in memory, no write per hook
            batch.flush()
            self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 3)
            for index in range(4):
                batch.append(path, {"i": index})
            self.assertEqual(batch.pending(), 0)  # cap reached -> written inline
            self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 7)

    def test_session_maps_are_bounded(self) -> None:
        _plugin_dir, _home, engine = self._make_engine(_default_settings())
        engine._player.submit = lambda *_args: None
        with mock.patch.object(chirp, "MAX_SESSION_MEMORY", 3):
            for index in range(6):
                engine.hook_session_start(session_id=f"s{index}", model="m", platform="cli")
        self.assertLessEqual(len(engine._sessions), 3)
        self.assertLessEqual(len(engine._models), 3)
        self.assertIn("s5", engine._sessions)

    def test_numpy_scaling_matches_the_stdlib_path_when_available(self) -> None:
        if chirp._np is None:
            self.skipTest("numpy not installed")
        import array

        frames = array.array("h", range(-2000, 2000)).tobytes()
        self.assertEqual(chirp._scale_frames(frames, 0.37),
                         chirp._scale_frames_python(frames, 0.37))

    # ------------------------------------------------- (7) corrupt settings file

    def test_corrupt_settings_are_preserved_and_defaults_returned(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="chirp-test-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "settings.json"
        path.write_text("{bad json", encoding="utf-8")

        settings = chirp_settings.load(path)

        self.assertEqual(settings, chirp_settings.DEFAULTS)
        self.assertEqual(settings["volume"], 0.6)
        self.assertEqual(settings["surfaces"], ["cli", "tui", "desktop"])
        self.assertFalse(path.exists())

        corrupt = sorted(Path(tmp.name).glob("settings.json.corrupt-*"))
        self.assertEqual(len(corrupt), 1)
        self.assertEqual(corrupt[0].read_text(encoding="utf-8"), "{bad json")

    def test_missing_settings_file_returns_defaults_without_renames(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="chirp-test-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "settings.json"

        settings = chirp_settings.load(path)

        self.assertEqual(settings, chirp_settings.DEFAULTS)
        self.assertFalse(path.exists())
        self.assertEqual(sorted(Path(tmp.name).glob("*")), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
