"""Hook safety: the three ways a hook used to raise into Hermes."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(REPO_ROOT), str(REPO_ROOT / "app")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import chirp


class _Ctx:
    def __init__(self):
        self.hooks = {}

    def register_hook(self, name, fn):
        self.hooks[name] = fn


def _wav(path: Path, frames: int = 400) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(44100)
        writer.writeframes(b"\x00\x00" * frames)


class HookSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="chirp-hooks-")
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.plugin = root / "plugin"
        self.pack = self.plugin / "sounds" / "default"
        _wav(self.pack / "boot.wav")
        self.settings = root / "settings.json"
        self.settings.write_text(json.dumps({"enabled": True, "pack": "default",
                                             "surfaces": ["cli", "tui", "desktop"]}),
                                 encoding="utf-8")
        for patcher in (
            mock.patch.dict(os.environ, {"CHIRP_SETTINGS": str(self.settings)}),
            mock.patch.object(chirp, "PLUGIN_DIR", self.plugin),
            mock.patch.object(chirp, "SOUNDS_DIR", self.plugin / "sounds"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.engine = chirp.Chirp(_Ctx())

    def test_play_accepts_the_surface_keyword_the_hooks_pass(self):
        # hook_pre_command and hook_approval call play(..., surface=...)
        self.assertIsInstance(self.engine.play("boot", surface="cli"), bool)

    def test_a_raising_callback_is_swallowed_by_traced(self):
        def boom(**_kwargs):
            raise RuntimeError("hook failed")

        wrapped = self.engine.traced("post_tool_call", boom)
        self.assertIsNone(wrapped(platform="cli", tool_name="x"))

    def test_wrong_shaped_settings_do_not_raise_out_of_a_hook(self):
        self.settings.write_text(json.dumps({
            "enabled": True, "pack": "default", "surfaces": ["cli"],
            "profiles": ["night"], "auto_profiles": {"a": 1}, "alerts": ["x"],
        }), encoding="utf-8")
        self.engine._settings_at = -10.0
        self.engine._effective_at = -10.0
        self.assertIsInstance(self.engine._effective(), dict)
        # the hook's contract is silence, not a return value: it must simply not raise
        self.engine.hook_pre_command(command="model", platform="cli")


if __name__ == "__main__":
    unittest.main()
