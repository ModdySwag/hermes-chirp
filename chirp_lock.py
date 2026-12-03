"""Cross-process exclusive lock for chirp's small JSON state files.

``settings.json`` and ``rotation.json`` are read-modify-written by four
surfaces (panel, tray, Studio, CLI) that may run as separate processes at the
same time; without a lock the last writer wins and the other surface's edit is
lost.  This module gives them one byte-range lock beside the target file.

The lock is held by the OS, not by content: Windows releases an ``msvcrt``
byte-range lock and POSIX releases a ``flock`` when the holding process dies,
so a crashed panel can never leave a stale lock behind.  Re-entering the lock
from the same thread is a no-op, which lets a caller wrap a whole handler and
still call a helper that locks the same file.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
from pathlib import Path

if os.name == "nt":  # pragma: no cover - platform split
    import msvcrt

    def _try_lock(handle) -> bool:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(handle) -> None:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass

else:  # pragma: no cover - platform split
    import fcntl

    def _try_lock(handle) -> bool:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(handle) -> None:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass


#: (thread id, resolved lock path) -> re-entry depth.  Only the outermost entry
#: takes the OS lock.
_DEPTH: dict[tuple[int, str], int] = {}
#: The open handle holding the OS lock for each key (kept alive while held).
_HANDLES: dict[tuple[int, str], object] = {}


def _key(path: Path) -> tuple[int, str]:
    return (threading.get_ident(), str(path))


@contextlib.contextmanager
def locked(path: Path | str, timeout: float = 5.0):
    """Hold an exclusive lock on ``path`` (a ``<name>.lock`` file beside it).

    Raises ``TimeoutError`` when another process holds it for longer than
    ``timeout`` seconds, so a wedged surface surfaces as a refused write rather
    than a silent hang.
    """
    target = Path(path)
    key = _key(target)
    depth = _DEPTH.get(key, 0)
    if depth:
        _DEPTH[key] = depth + 1
        try:
            yield
        finally:
            _DEPTH[key] = max(0, _DEPTH.get(key, 1) - 1)
        return

    lock_path = target.with_name(target.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+b")
    try:
        if os.fstat(handle.fileno()).st_size == 0:
            # Windows byte-range locks need a byte to sit on.
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + max(0.05, float(timeout))
        while not _try_lock(handle):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"state file is locked by another process: {lock_path}")
            time.sleep(0.02)
        _DEPTH[key] = 1
        _HANDLES[key] = handle
        try:
            yield
        finally:
            _DEPTH.pop(key, None)
            _HANDLES.pop(key, None)
            _unlock(handle)
    finally:
        handle.close()
