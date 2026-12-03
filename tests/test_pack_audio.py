"""The published pack library's audio stays consistent.

Pins the 0.28.1 fix: one loudness band per pack, no cue duplicated byte-for-byte
across genres, no clipped peaks, and the same 16 stems in every pack.  Loudness
itself (LUFS) is measured by tools/normalize-pack-audio.py, which needs scipy;
these checks use only the stdlib so they run in CI.
"""

from __future__ import annotations

import hashlib
import math
import struct
import unittest
import wave
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKS = ROOT / "packs"

STEMS = {"boot", "prompt", "think", "done", "error", "model", "tool_term", "tool_write",
         "tool_read", "tool_net", "tool_browser", "tool_generic", "approval", "subagent",
         "compact", "stop"}


def peak_dbfs(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        width = handle.getsampwidth()
        raw = handle.readframes(handle.getnframes())
    if width != 2:
        raise AssertionError(f"{path}: expected 16-bit, got {width * 8}")
    samples = struct.unpack("<%dh" % (len(raw) // 2), raw)
    peak = max((abs(v) for v in samples), default=0) / 32768.0
    return 20 * math.log10(peak) if peak else -120.0


class PackAudioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.packs = sorted(p for p in PACKS.iterdir() if p.is_dir() and any(p.glob("*.wav")))
        if not self.packs:
            self.skipTest("pack sources not fetched (tools/fetch-pack-sources.py)")

    def test_every_pack_has_the_full_stem_set(self) -> None:
        for pack in self.packs:
            present = {p.stem for p in pack.glob("*.wav")}
            self.assertEqual(present, STEMS, f"{pack.name} stem set drifted")

    def test_no_cue_is_byte_identical_across_packs(self) -> None:
        digests: dict[str, list[str]] = defaultdict(list)
        for pack in self.packs:
            for path in pack.glob("*.wav"):
                digests[hashlib.sha256(path.read_bytes()).hexdigest()].append(f"{pack.name}/{path.stem}")
        duplicates = {d: where for d, where in digests.items() if len(where) > 1}
        self.assertEqual(duplicates, {}, f"shared cues: {duplicates}")

    def test_no_cue_clips(self) -> None:
        loud = []
        for pack in self.packs:
            for path in pack.glob("*.wav"):
                level = peak_dbfs(path)
                if level > -0.9:
                    loud.append((f"{pack.name}/{path.stem}", level))
        self.assertEqual(loud, [], f"cues at or above the -0.9 dBFS ceiling: {loud}")

    def test_cues_are_short_ui_sounds(self) -> None:
        for pack in self.packs:
            for path in pack.glob("*.wav"):
                with wave.open(str(path), "rb") as handle:
                    seconds = handle.getnframes() / float(handle.getframerate())
                self.assertLess(seconds, 3.0, f"{pack.name}/{path.stem} is {seconds:.2f}s")
                self.assertGreater(seconds, 0.05, f"{pack.name}/{path.stem} is {seconds:.2f}s")


if __name__ == "__main__":
    unittest.main()
