"""The POSIX player path: backend choice, one temp WAV per cue, and a clear refusal.

These run on Windows too: the backend functions are pure decisions over shutil.which and
subprocess, so they are mocked rather than played.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(REPO_ROOT), str(REPO_ROOT / "app")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import chirp

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "


class PosixPlayerTests(unittest.TestCase):
    def test_prefers_pipewire_then_pulse_then_alsa(self):
        for present, expected in ((("pw-play", "paplay", "aplay"), "pw-play"),
                                  (("paplay", "aplay"), "paplay"),
                                  (("aplay",), "aplay")):
            with mock.patch("shutil.which", side_effect=lambda n, p=present: f"/usr/bin/{n}" if n in p else None):
                self.assertEqual(chirp._posix_players()[0][0], expected)

    def test_no_player_is_an_empty_list(self):
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(chirp._posix_players(), [])

    def test_play_writes_a_real_file_then_removes_it(self):
        seen = {}

        def fake_run(cmd, **kwargs):
            path = cmd[-1]
            seen["cmd"] = cmd[:-1]
            seen["path"] = path
            seen["exists"] = os.path.exists(path)
            seen["head"] = open(path, "rb").read(4)
            seen["kwargs"] = kwargs
            return mock.Mock(returncode=0)

        with mock.patch("shutil.which", side_effect=lambda n: "/usr/bin/paplay" if n == "paplay" else None), \
             mock.patch("subprocess.run", side_effect=fake_run):
            chirp._play_posix(WAV)

        self.assertEqual(seen["cmd"], ["paplay"])
        self.assertTrue(seen["exists"], "the wav must exist while the player reads it")
        self.assertEqual(seen["head"], b"RIFF")
        self.assertTrue(seen["kwargs"]["check"])
        self.assertEqual(seen["kwargs"]["timeout"], 15)
        self.assertFalse(os.path.exists(seen["path"]), "the temp wav must be cleaned up")

    def test_play_without_a_player_says_what_to_install(self):
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                chirp._play_posix(WAV)
        message = str(ctx.exception)
        self.assertIn("pulseaudio-utils", message)
        self.assertIn("alsa-utils", message)

    def test_backend_reports_none_without_a_player(self):
        player = chirp.Player()
        try:
            with mock.patch.object(chirp.os, "name", "posix"), \
                 mock.patch("shutil.which", return_value=None):
                self.assertEqual(player.backend(), "none")
        finally:
            player._alive = False
            player.submit("stop", None)


if __name__ == "__main__":
    unittest.main()
