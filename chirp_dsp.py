"""chirp DSP — the sound morpher. Pure stdlib on mono 16-bit PCM so the plugin and the panel
can both run it without numpy or scipy.

Effects, applied in this order: reverse -> tape (speed/pitch together) -> pitch (resample + pad) ->
crush -> echo -> wobble.  Everything returns int16 LE bytes.
"""

from __future__ import annotations

import array
import math
import random

MAX_SAMPLES = 44100 * 10  # safety: never morph more than ten seconds


def _to_samples(frames: bytes) -> array.array:
    samples = array.array("h")
    samples.frombytes(frames[: len(frames) - (len(frames) % 2)])
    return samples


def _to_bytes(samples: array.array) -> bytes:
    return samples.tobytes()


def _resample(samples: array.array, factor: float) -> array.array:
    if factor <= 0 or abs(factor - 1.0) < 0.001 or not samples:
        return samples
    out_len = max(1, int(len(samples) / factor))
    out = array.array("h", bytes(out_len * 2))
    last = len(samples) - 1
    for i in range(out_len):
        pos = i * factor
        base = int(pos)
        if base >= last:
            out[i] = samples[last]
            continue
        frac = pos - base
        out[i] = int(samples[base] * (1.0 - frac) + samples[base + 1] * frac)
    return out


def _pad_or_trim(samples: array.array, length: int) -> array.array:
    if len(samples) == length:
        return samples
    if len(samples) > length:
        return samples[:length]
    out = array.array("h", samples)
    out.extend([0] * (length - len(samples)))
    return out


def _reverse(samples: array.array) -> array.array:
    out = array.array("h", samples)
    out.reverse()
    return out


def _crush(samples: array.array, bits: int) -> array.array:
    if bits >= 16 or bits <= 1:
        return samples
    step = 1 << (16 - bits)
    out = array.array("h", bytes(len(samples) * 2))
    for i, value in enumerate(samples):
        out[i] = int(value / step) * step
    return out


def _echo(samples: array.array, rate: int, mix: float, delay_ms: float = 90.0, feedback: float = 0.35) -> array.array:
    if mix <= 0.001 or not samples:
        return samples
    delay = max(1, int(rate * delay_ms / 1000.0))
    out = array.array("h", samples)
    n = len(out)
    for i in range(delay, n):
        echo_val = out[i - delay] * feedback
        out[i] = max(-32768, min(32767, int(out[i] * (1.0 - mix * 0.35) + echo_val * mix)))
    return out


def _wobble(samples: array.array, rate: int, depth: float, hz: float = 5.0) -> array.array:
    if depth <= 0.001 or not samples:
        return samples
    out = array.array("h", bytes(len(samples) * 2))
    step = 2.0 * math.pi * hz / rate
    for i, value in enumerate(samples):
        gain = 1.0 - depth * 0.5 * (1.0 + math.sin(i * step))
        out[i] = int(value * gain)
    return out


def _soft_limit(samples: array.array) -> array.array:
    peak = max((abs(v) for v in samples), default=0)
    if peak <= 32000:
        return samples
    scale = 32000.0 / peak
    out = array.array("h", bytes(len(samples) * 2))
    for i, value in enumerate(samples):
        out[i] = int(value * scale)
    return out


def morph(
    frames: bytes,
    rate: int,
    *,
    pitch: float = 0.0,
    tape: float = 1.0,
    reverse: bool = False,
    crush: int = 16,
    echo: float = 0.0,
    wobble: float = 0.0,
) -> bytes:
    """Morph one mono 16-bit WAV body. pitch in semitones, tape is a speed multiplier,
    crush is bit depth 16..3, echo and wobble are 0..1 mixes."""
    samples = _to_samples(frames)
    if not samples:
        return frames
    if len(samples) > MAX_SAMPLES:
        samples = samples[:MAX_SAMPLES]
    original_len = len(samples)

    if reverse:
        samples = _reverse(samples)
    if abs(tape - 1.0) > 0.001:
        samples = _resample(samples, max(0.25, min(4.0, tape)))
    if abs(pitch) > 0.01:
        factor = 2.0 ** (max(-24.0, min(24.0, pitch)) / 12.0)
        samples = _pad_or_trim(_resample(samples, factor), original_len)
    if crush < 16:
        samples = _crush(samples, int(crush))
    if echo > 0.001:
        samples = _echo(samples, rate, min(1.0, echo))
    if wobble > 0.001:
        samples = _wobble(samples, rate, min(1.0, wobble))

    return _to_bytes(_soft_limit(samples))


def humanise_offsets(cents: float, variants: int = 5) -> list[float]:
    """Pre-computed pitch offsets (in semitones) for a humanised sound."""
    if cents <= 0:
        return [0.0]
    span = cents / 100.0
    if variants <= 1:
        return [0.0]
    return [round(-span + (2.0 * span * i / (variants - 1)), 3) for i in range(variants)]


def random_offset(cents: float) -> float:
    if cents <= 0:
        return 0.0
    return random.uniform(-cents / 100.0, cents / 100.0)
