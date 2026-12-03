"""The Studio's hardened edges: traversal, oversized bodies, odd tokens, fake WAVs.

Each test drives the real HTTP server on a throwaway home, so what is asserted is what a
caller would actually see.
"""

from __future__ import annotations

import http.client
import io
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
for _entry in (str(REPO_ROOT), str(REPO_ROOT / "app")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import chirp
import chirp_studio


def _wav_bytes(frames: int = 400) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(44100)
        writer.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


class _Ctx:
    def __init__(self):
        self.hooks = {}

    def register_hook(self, name, fn):
        self.hooks[name] = fn


class StudioHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="chirp-hard-")
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.plugin = root / "plugin"
        self.pack = self.plugin / "sounds" / "default"
        self.pack.mkdir(parents=True)
        for name in ("boot", "prompt", "done"):
            (self.pack / f"{name}.wav").write_bytes(_wav_bytes())
        (self.plugin / "settings.json").write_text(json.dumps({"pack": "default"}), encoding="utf-8")
        self.home = root / "home"
        self.home.mkdir()
        self.user_packs = self.home / "chirp-packs"
        self.user_packs.mkdir()
        self.sibling = self.home / "sibling"
        self.sibling.mkdir()

        self.settings = root / "settings.json"
        self.settings.write_text(json.dumps({"pack": "default", "active_profile": "default"}),
                                 encoding="utf-8")

        for patcher in (
            mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home),
                                         "CHIRP_SETTINGS": str(self.settings)}),
            mock.patch.object(chirp, "PLUGIN_DIR", self.plugin),
            mock.patch.object(chirp, "SOUNDS_DIR", self.plugin / "sounds"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.engine = chirp.Chirp(_Ctx())
        self.ctx = chirp_studio.StudioContext(
            self.engine, self.settings, REPO_ROOT / "app" / "studio.html", "test")
        self.server = chirp_studio.make_server(self.ctx, 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.host, self.port = "127.0.0.1", self.server.server_address[1]
        self.base = f"http://{self.host}:{self.port}"

    def _post(self, path: str, body: dict, token: str | None = None) -> tuple[int, dict]:
        payload = dict(body)
        payload.setdefault("token", self.ctx.token if token is None else token)
        req = urllib.request.Request(self.base + path, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_delete_refuses_a_traversal_name_and_leaves_the_sibling(self):
        code, body = self._post("/api/pack/delete", {"name": "../sibling"})
        self.assertEqual(code, 400, body)
        self.assertTrue(self.sibling.is_dir(), "the sibling directory must survive")

    def test_delete_refuses_two_levels_up(self):
        code, body = self._post("/api/pack/delete", {"name": "../.."})
        self.assertEqual(code, 400, body)
        self.assertTrue(self.user_packs.is_dir())

    def test_delete_refuses_backslashes(self):
        code, body = self._post("/api/pack/delete", {"name": "..\\sibling"})
        self.assertEqual(code, 400, body)
        self.assertTrue(self.sibling.is_dir())

    def test_oversized_content_length_is_rejected_before_reading(self):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.putrequest("POST", "/api/settings")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(chirp_studio.MAX_BODY + 1))
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.status, 413)
        finally:
            conn.close()

    def test_non_ascii_token_returns_403(self):
        try:
            urllib.request.urlopen(f"{self.base}/api/state?token=caf%C3%A9", timeout=10)
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 403)

    def test_non_dict_body_is_400(self):
        req = urllib.request.Request(self.base + "/api/settings", data=b"[1,2,3]",
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)

    def test_a_magic_only_riff_is_refused(self):
        junk = b"RIFF" + (36).to_bytes(4, "little") + b"WAVE" + b"JUNK" * 20
        import base64
        code, body = self._post("/api/sound/file",
                                {"sound": "boot", "filename": "bad.wav",
                                 "data": base64.b64encode(junk).decode()})
        self.assertEqual(code, 400, body)
        self.assertFalse((self.pack / "custom" / "bad.wav").exists())

    def test_a_real_wav_is_still_accepted(self):
        import base64
        code, body = self._post("/api/sound/file",
                                {"sound": "boot", "filename": "good.wav",
                                 "data": base64.b64encode(_wav_bytes()).decode()})
        self.assertEqual(code, 200, body)
        self.assertTrue((self.pack / "custom" / "good.wav").is_file())


if __name__ == "__main__":
    unittest.main()
