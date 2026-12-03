"""Bring the 32 genre packs into one loudness band (and de-duplicate shared cues).

Measured 2026-12-03: pack medians spanned 14.5 dB (asmr-soft -29.87 LUFS vs
heavy-metal -15.39), 79 of 512 cues sat more than 3 dB from their own pack
median, and 13 files in 6 groups were byte-identical across packs.

Policy, in order:
  1. One gain per pack moves its median toward the library median, clipped to
     +-6 dB and by the pack's loudest peak (never above -1 dBFS).
  2. A cue more than 3 dB from its pack median is nudged to the 3 dB boundary,
     capped at 6 dB per cue and by its own peak headroom.
  3. Cues byte-identical across packs get a small per-pack pitch offset, so a
     listener switching genres does not hear the same click.
  4. sounds/default is the shipped reference pack and is left untouched.

The morpher (chirp_dsp) is stdlib; the loudness meter needs numpy + scipy,
which are dev-venv only (never imported by the plugin at runtime).

    app/.venv/Scripts/python.exe tools/normalize-pack-audio.py           # report
    app/.venv/Scripts/python.exe tools/normalize-pack-audio.py --apply   # rewrite
"""

from __future__ import annotations

import argparse
import hashlib
import io
import math
import sys
import wave
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy.signal import lfilter

ROOT = Path(__file__).resolve().parent.parent
PACKS = ROOT / "packs"
sys.path.insert(0, str(ROOT))

import chirp_dsp  # noqa: E402

BAND_DB = 3.0
PACK_GAIN_LIMIT = 6.0
CUE_GAIN_LIMIT = 6.0
PEAK_CEILING = -1.0


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        rate = handle.getframerate()
        width = handle.getsampwidth()
        frames = handle.getnframes()
        raw = handle.readframes(frames)
    if width != 2 or channels != 1:
        raise SystemExit(f"{path}: expected mono 16-bit, got {channels}ch/{width*8}bit")
    return np.frombuffer(raw, dtype="<i2").copy(), rate


def write_wav(path: Path, samples: np.ndarray, rate: int) -> None:
    clipped = np.clip(samples, -32768, 32767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(clipped.tobytes())
    path.write_bytes(buffer.getvalue())


def k_weight(x: np.ndarray, rate: int) -> np.ndarray:
    f0, gain, q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    k = math.tan(math.pi * f0 / rate)
    vh = 10 ** (gain / 20.0)
    vb = vh ** 0.4996667741545416
    a0 = 1 + k / q + k * k
    b1 = [(vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0]
    a1 = [1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0]
    f0, q = 38.13547087602444, 0.5003270373238773
    k = math.tan(math.pi * f0 / rate)
    a0 = 1 + k / q + k * k
    b2 = [1.0, -2.0, 1.0]
    a2 = [1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0]
    return lfilter(b2, a2, lfilter(b1, a1, x))


def lufs(samples: np.ndarray, rate: int) -> float:
    x = samples.astype(np.float64) / 32768.0
    y = k_weight(x, rate)
    block = max(1, min(int(0.4 * rate), len(y)))
    hop = max(1, int(0.1 * rate))
    if not len(y):
        return -70.0
    power = np.array([np.mean(y[i:i + block] ** 2) for i in range(0, len(y) - block + 1, hop)])
    with np.errstate(divide="ignore"):
        loud = -0.691 + 10 * np.log10(np.maximum(power, 1e-20))
    power = power[loud > -70.0]
    if not len(power):
        return -70.0
    relative = -0.691 + 10 * math.log10(float(np.mean(power))) - 10.0
    power = power[-0.691 + 10 * np.log10(np.maximum(power, 1e-20)) > relative]
    if not len(power):
        return -70.0
    return float(-0.691 + 10 * math.log10(float(np.mean(power))))


def peak_db(samples: np.ndarray) -> float:
    peak = float(np.max(np.abs(samples.astype(np.float64)))) / 32768.0 if len(samples) else 0.0
    return 20 * math.log10(peak) if peak > 0 else -120.0


def apply_gain(samples: np.ndarray, gain: float) -> np.ndarray:
    factor = 10 ** (gain / 20.0)
    return np.clip(np.rint(samples.astype(np.float64) * factor), -32768, 32767).astype(np.int16)


def collect() -> dict[str, dict[str, Path]]:
    packs: dict[str, dict[str, Path]] = {}
    for folder in sorted(p for p in PACKS.iterdir() if p.is_dir()):
        cues = {p.stem: p for p in folder.glob("*.wav")}
        if cues:
            packs[folder.name] = cues
    return packs


def duplicate_groups(files: dict[str, dict[str, Path]]) -> dict[str, list[tuple[str, str]]]:
    digests: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for pack, cues in files.items():
        for cue, path in cues.items():
            digests[hashlib.sha256(path.read_bytes()).hexdigest()].append((pack, cue))
    return {digest: where for digest, where in digests.items() if len(where) > 1}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="rewrite the WAVs")
    parser.add_argument("--band", type=float, default=BAND_DB)
    args = parser.parse_args()

    files = collect()
    if not files:
        print("no pack folders found")
        return 2

    dups = duplicate_groups(files)
    print(f"packs {len(files)}  cues {sum(len(v) for v in files.values())}  "
          f"duplicate groups {len(dups)} ({sum(len(v) for v in dups.values())} files)")
    for digest, where in dups.items():
        print("  dup: " + ", ".join(f"{p}/{c}" for p, c in where))

    # 1. Load everything; give every duplicate after the first a per-pack pitch offset.
    audio: dict[tuple[str, str], tuple[np.ndarray, int]] = {}
    for pack, cues in files.items():
        for cue, path in cues.items():
            samples, rate = read_wav(path)
            audio[(pack, cue)] = (samples, rate)
    variant_pack_index = {pack: i for i, pack in enumerate(sorted(files))}
    for where in dups.values():
        keep = where[0]
        for pack, cue in where[1:]:
            samples, rate = audio[(pack, cue)]
            semitones = 0.5 + 0.25 * (variant_pack_index[pack] % 4)
            morphed = chirp_dsp.morph(samples.tobytes(), rate, pitch=semitones)
            audio[(pack, cue)] = (np.frombuffer(morphed, dtype="<i2").copy(), rate)

    # 2. Measure, then derive gains.
    before_lufs = {key: lufs(samples, rate) for key, (samples, rate) in audio.items()}
    peaks = {key: peak_db(samples) for key, (samples, rate) in audio.items()}
    pack_median_before = {
        pack: float(np.median([before_lufs[(pack, cue)] for cue in files[pack]]))
        for pack in files
    }
    library_median = float(np.median(list(pack_median_before.values())))

    pack_gain: dict[str, float] = {}
    for pack, median in pack_median_before.items():
        loudest = max(peaks[(pack, cue)] for cue in files[pack])
        gain = max(-PACK_GAIN_LIMIT, min(PACK_GAIN_LIMIT, library_median - median))
        gain = min(gain, PEAK_CEILING - loudest)
        pack_gain[pack] = round(gain, 1)

    cue_gain: dict[tuple[str, str], float] = {}
    for pack, cues in files.items():
        median = pack_median_before[pack]
        for cue in cues:
            key = (pack, cue)
            target_lufs = before_lufs[key] + pack_gain[pack]
            dev = target_lufs - (median + pack_gain[pack])
            extra = 0.0
            if abs(dev) > args.band:
                extra = -(dev - math.copysign(args.band, dev))
                extra = max(-CUE_GAIN_LIMIT, min(CUE_GAIN_LIMIT, extra))
                headroom = PEAK_CEILING - peaks[key] - pack_gain[pack]
                if extra > headroom:
                    extra = headroom
            cue_gain[key] = round(extra, 1)

    # 3. Report the plan.
    print(f"\nlibrary median {library_median:.2f} LUFS")
    print(f"{'pack':22s} {'median':>8s} {'gain':>6s} {'new':>8s}")
    for pack in sorted(files, key=lambda p: pack_median_before[p]):
        print(f"{pack:22s} {pack_median_before[pack]:8.2f} {pack_gain[pack]:+6.1f} "
              f"{pack_median_before[pack] + pack_gain[pack]:8.2f}")

    if not args.apply:
        moved = sum(1 for g in cue_gain.values() if g)
        print(f"\ndry run: {moved} cue(s) would move; add --apply to rewrite")
        return 0

    # 4. Apply and write; measure the result from disk.
    for pack, cues in files.items():
        for cue, path in cues.items():
            samples, rate = audio[(pack, cue)]
            total = pack_gain[pack] + cue_gain[(pack, cue)]
            write_wav(path, apply_gain(samples, total), rate)
    after: dict[str, list[float]] = defaultdict(list)
    after_peaks: dict[tuple[str, str], float] = {}
    for pack, cues in files.items():
        for cue, path in cues.items():
            samples, rate = read_wav(path)
            after[pack].append(lufs(samples, rate))
            after_peaks[(pack, cue)] = peak_db(samples)

    print("\n== after ==")
    worst_pack = 0.0
    for pack in files:
        median = float(np.median(after[pack]))
        worst_pack = max(worst_pack, abs(median - library_median))
        print(f"{pack:22s} median {median:8.2f}  dev {median - library_median:+5.1f} dB  "
              f"peak {max(after_peaks[(pack, cue)] for cue in files[pack]):6.1f}")
    outliers = []
    for pack, cues in files.items():
        median = float(np.median(after[pack]))
        for cue in cues:
            dev = after[pack][list(cues).index(cue)] - median
            if abs(dev) > args.band + 0.6:
                outliers.append((pack, cue, round(dev, 2)))
    print(f"\npack medians within {worst_pack:.1f} dB of the library median")
    print(f"cues outside the {args.band:g} dB band: {len(outliers)}")
    for row in outliers[:20]:
        print("  ", row)
    remaining = duplicate_groups(files)
    print(f"byte-identical groups after: {len(remaining)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
