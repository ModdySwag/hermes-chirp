"""Security regressions: shadow `default` installs, and the Studio Host/Origin gate."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

import chirp_packs  # noqa: E402


class ShadowDefaultTests(unittest.TestCase):
    def test_install_refuses_a_default_pack_id(self) -> None:
        entry = {"id": "default", "zip": "default.zip", "sha256": "0" * 64, "bytes": 1}
        with tempfile.TemporaryDirectory(prefix="chirp-shadow-") as tmp:
            with self.assertRaises(chirp_packs.PackError):
                chirp_packs.install(entry, "http://127.0.0.1:9/", Path(tmp))


class StudioRequestGateTests(unittest.TestCase):
    def _server(self):
        import importlib
        test_studio = importlib.import_module("tests.test_studio")
        case = test_studio.StudioTests("test_state_shape_reads_pack_and_durations")
        case.setUp()
        self.addCleanup(case.tearDown)
        return case

    def test_foreign_host_is_refused(self) -> None:
        import http.client
        case = self._server()
        conn = http.client.HTTPConnection("127.0.0.1", case.server.server_address[1], timeout=5)
        try:
            conn.putrequest("GET", f"/api/state?token={case.ctx.token}", skip_host=True)
            conn.putheader("Host", "evil.example")
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.status, 403)
            self.assertIn("cross-origin", json.loads(response.read())["error"])
        finally:
            conn.close()

    def test_foreign_origin_is_refused(self) -> None:
        import http.client
        case = self._server()
        body = json.dumps({"token": case.ctx.token, "volume": 0.3})
        conn = http.client.HTTPConnection("127.0.0.1", case.server.server_address[1], timeout=5)
        try:
            conn.request("POST", "/api/settings", body,
                         {"Content-Type": "application/json", "Origin": "http://evil.example"})
            response = conn.getresponse()
            self.assertEqual(response.status, 403)
            response.read()
        finally:
            conn.close()
        # the refused write must not have touched disk
        self.assertEqual(case._disk().get("volume"), 0.6)


if __name__ == "__main__":
    unittest.main()
