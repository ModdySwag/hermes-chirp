"""The cross-process settings lock: no lost updates, no stale lock, no skipped set.

The race these tests pin was measured on the real product: the tray and the
Studio both read settings.json, each changed one key, and one of the two writes
vanished.  The fix is a byte-range lock beside the file (chirp_lock.locked);
these tests drive *separate processes* so the OS lock is what is being proven,
not a Python-only lock.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(REPO_ROOT), str(REPO_ROOT / "app")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import chirp
import chirp_settings as cs

_CHILD = r"""
import sys
repo, app, path, rounds = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
sys.path[:0] = [repo, app]
import chirp_settings as cs
for _ in range(rounds):
    with cs.locked(path, timeout=60):
        data = cs.load(path)
        data["test_counter"] = int(data.get("test_counter") or 0) + 1
        cs.save(path, data)
"""


class CrossProcessLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="chirp-lock-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.path = self.root / "settings.json"
        self.path.write_text(json.dumps({"test_counter": 0}), encoding="utf-8")

    def _spawn(self, code: str, *args: str) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-c", code,
                                 str(REPO_ROOT), str(REPO_ROOT / "app"),
                                 str(self.path), *args])

    def test_no_lost_updates_across_processes(self) -> None:
        workers, rounds = 6, 20
        procs = [self._spawn(_CHILD, str(rounds)) for _ in range(workers)]
        for proc in procs:
            self.assertEqual(proc.wait(timeout=120), 0)
        final = cs.load(self.path)
        self.assertEqual(final.get("test_counter"), workers * rounds,
                         "every locked read-modify-write must survive")

    def test_a_dead_holder_does_not_leave_a_stale_lock(self) -> None:
        code = r"""
import sys, os
repo, app, path = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path[:0] = [repo, app]
import chirp_lock
cm = chirp_lock.locked(path)
cm.__enter__()
os._exit(0)   # die without unlocking: the OS must release the byte-range lock
"""
        proc = self._spawn(code)
        self.assertEqual(proc.wait(timeout=60), 0)
        t0 = time.monotonic()
        with cs.locked(self.path, timeout=2.0):
            pass
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_nested_lock_in_one_thread_is_reentrant(self) -> None:
        with cs.locked(self.path, timeout=2.0):
            with cs.locked(self.path, timeout=2.0):
                pass
            with cs.locked(self.path, timeout=2.0):
                pass

    def test_rotation_pointer_never_skips_a_set(self) -> None:
        """Concurrent rotation_advance calls must step exactly once each."""
        settings = self.root / "settings.json"
        settings.write_text(json.dumps({"pack": "default",
                                        "pack_rotation": {"enabled": True,
                                                          "packs": ["a", "b", "c"]}}),
                            encoding="utf-8")
        with mock.patch.dict(os.environ, {"CHIRP_SETTINGS": str(settings)}), \
             mock.patch.object(chirp, "list_packs", return_value=["a", "b", "c"]):
            engine = chirp.Chirp(object())
            errors: list[BaseException] = []

            def worker() -> None:
                try:
                    for _ in range(10):
                        engine.rotation_advance()
                except BaseException as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            state = json.loads((self.root / "rotation.json").read_text(encoding="utf-8"))
            self.assertEqual(state.get("next"), 80,
                             "80 advances must write next=80; a skipped or lost step means the pointer raced")


if __name__ == "__main__":
    unittest.main()
