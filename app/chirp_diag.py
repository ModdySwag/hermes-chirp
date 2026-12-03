"""Diagnostic bundle shared by `hermes chirp diagnostics` and the control panel.

One implementation, so the CLI and the panel produce the same zip: doctor checks,
a redacted settings dump and the tails of every log chirp writes.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import wave
import zipfile
from pathlib import Path

import chirp_settings as cs

SECRET = re.compile(r"key|token|secret|password", re.IGNORECASE)

#: Stems a complete pack should carry (the doctor reports the absent ones).
DOCTOR_STEMS = ("boot", "prompt", "think", "done", "error", "model", "approval",
                "subagent", "compact", "stop", "tool_term", "tool_write", "tool_read",
                "tool_net", "tool_browser", "tool_generic")


def redact(value):
    """Recursively mask values whose key looks like a credential."""
    if isinstance(value, dict):
        return {str(key): ("***" if SECRET.search(str(key)) else redact(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def load_settings(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def tail(path, lines: int) -> str:
    tail_lines = cs.tail_lines(path, lines, max_bytes=256 * 1024)
    if tail_lines:
        return "\n".join(tail_lines)
    return f"(no {Path(path).name}: empty or missing)"


def duration(path) -> float:
    try:
        with wave.open(str(path), "rb") as reader:
            rate = reader.getframerate() or 44100
            return reader.getnframes() / float(rate)
    except Exception:
        return 0.3


def doctor_lines(engine, contrast: bool = False) -> list[str]:
    """The doctor checks as lines — printed by the CLI and embedded in the zip."""
    import chirp_settings as cs

    lines: list[str] = []
    problems = 0
    backend = ""
    try:
        backend = engine._player.backend()
    except Exception:
        backend = ""
    if backend and backend != "none":
        lines.append(f"  [ok] audio backend: {backend}")
    elif os.name == "nt":
        problems += 1
        lines.append("  [!!] winsound unavailable")
    else:
        problems += 1
        lines.append("  [!!] no audio player: install pulseaudio-utils (paplay), "
                     "pipewire-bin (pw-play) or alsa-utils (aplay)")

    pack_dir = engine._pack_dir()
    if pack_dir.is_dir():
        lines.append(f"  [ok] pack dir: {pack_dir}")
    else:
        problems += 1
        lines.append(f"  [!!] pack dir missing: {pack_dir}")

    for stem in DOCTOR_STEMS:
        path = pack_dir / f"{stem}.wav"
        if path.is_file():
            lines.append(f"  [ok] {stem}.wav ({duration(path):.2f}s)")
        else:
            problems += 1
            lines.append(f"  [!!] missing {stem}.wav")

    rows = cs.contrast_report()
    failing = [row for row in rows if not row[3]]
    for label, ratio, floor, _ok in failing:
        problems += 1
        lines.append(f"  [!!] contrast {label}: {ratio:.2f}:1 (needs {floor:.1f}:1)")
    if contrast:
        lines.append("  palette contrast (WCAG AA):")
        for label, ratio, floor, ok in rows:
            lines.append(f"  [{'ok' if ok else '!!'}] {label}: {ratio:.2f}:1 (needs {floor:.1f}:1)")
    elif not failing:
        lines.append(f"  [ok] palette contrast: {len(rows)}/{len(rows)} text pairs pass AA")

    config = engine._cfg('surfaces', ['cli', 'tui', 'desktop'])
    lines.append(f"  config: enabled={engine._enabled()} volume={engine._volume():.2f} "
                 f"pack={engine._cfg('pack', 'default')!r} "
                 f"surfaces={config!r}")
    flat = [str(s).strip().lower() for s in (config if isinstance(config, (list, tuple, set)) else [config])]
    if "all" not in flat and "desktop" not in flat:
        lines.append("  [--] Hermes Desktop sessions are silent: add it once with "
                     "hermes chirp config set surfaces cli,tui,desktop")
    lines.append(f"  env kill switch: HERMES_CHIRP={os.environ.get('HERMES_CHIRP', '(unset)')}")
    lines.append("All good." if not problems else f"{problems} problem(s) found.")
    return lines


def build_text(engine, plugin_dir: Path, settings_path: Path, version: str,
               settings: dict | None = None) -> str:
    plugin_dir = Path(plugin_dir)
    settings_path = Path(settings_path)
    if settings is None:
        settings = load_settings(settings_path)
    parts = [
        f"chirp {version}  python {sys.version.split()[0]}",
        f"plugin:   {plugin_dir}",
        f"settings: {settings_path}",
        "",
        "== doctor ==",
        "\n".join(doctor_lines(engine)),
        "",
        "== last alerts (10) ==",
        tail(plugin_dir / "alerts.jsonl", 10),
        "",
        "== last events (10) ==",
        tail(plugin_dir / "events.jsonl", 10),
        "",
        "== panel.log (40) ==",
        tail(plugin_dir / "panel.log", 40),
        "",
        "== tray.log (40) ==",
        tail(plugin_dir / "tray.log", 40),
    ]
    return "\n".join(parts)


def write_zip(target, engine, plugin_dir: Path, settings_path: Path, version: str,
              settings: dict | None = None, text: str | None = None) -> Path:
    """Write the support bundle and return its path."""
    plugin_dir = Path(plugin_dir)
    settings_path = Path(settings_path)
    target = Path(target)
    if settings is None:
        settings = load_settings(settings_path)
    if text is None:
        text = build_text(engine, plugin_dir, settings_path, version, settings=settings)
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("diagnostics.txt", text + "\n")
        archive.writestr("settings-redacted.json", json.dumps(redact(settings), indent=2) + "\n")
        archive.writestr("alerts-tail.txt", tail(plugin_dir / "alerts.jsonl", 50) + "\n")
        archive.writestr("events-tail.txt", tail(plugin_dir / "events.jsonl", 50) + "\n")
        archive.writestr("panel-log.txt", tail(plugin_dir / "panel.log", 200) + "\n")
        archive.writestr("tray-log.txt", tail(plugin_dir / "tray.log", 200) + "\n")
    return target


def default_zip_name(plugin_dir: Path) -> Path:
    return Path(plugin_dir) / f"chirp-diagnostics-{time.strftime('%Y%m%d-%H%M%S')}.zip"
