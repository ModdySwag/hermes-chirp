"""Shared settings for chirp — the plugin and the control panel read the same JSON file.

The plugin overlays this file on Hermes' plugin settings, so a change here applies to the next
sound without restarting anything. Keep it dependency-free: the panel and the tray both import it.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "volume": 0.6,
    "min_gap_ms": 90,
    "surfaces": ["cli", "tui"],
    "pack": "default",
    "session_sounds": True,
    "turn_sounds": True,
    "tool_sounds": True,
    "model_sounds": True,
    "ui_sounds": True,
    "per_sound": {},
}

SOUNDS = [
    ("boot", "session start"),
    ("prompt", "prompt sent"),
    ("think", "thinking (unused)"),
    ("done", "turn finished"),
    ("error", "turn failed"),
    ("model", "model change"),
    ("tool_term", "terminal"),
    ("tool_write", "write / patch"),
    ("tool_read", "read / search"),
    ("tool_net", "web search"),
    ("tool_browser", "browser"),
    ("tool_generic", "other tools"),
    ("approval", "approval asked"),
    ("subagent", "subagent"),
    ("compact", "compaction"),
    ("stop", "interrupted"),
]


def default_settings_path() -> Path:
    home = os.environ.get("HERMES_HOME") or str(
        Path(os.environ.get("LOCALAPPDATA", "")) / "hermes" / "profiles" / "deepseek"
    )
    return Path(home) / "plugins" / "chirp" / "settings.json"


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, value in (extra or {}).items():
        if key == "per_sound" and isinstance(value, dict):
            merged = dict(out.get("per_sound") or {})
            for sound, cfg in value.items():
                if isinstance(cfg, dict):
                    merged[sound] = {**(merged.get(sound) or {}), **cfg}
            out["per_sound"] = merged
        else:
            out[key] = value
    return out


def load(path: Path | str | None = None) -> dict:
    path = Path(path) if path else default_settings_path()
    data: dict = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    return _merge(DEFAULTS, data if isinstance(data, dict) else {})


def save(path: Path | str | None, settings: dict) -> Path:
    path = Path(path) if path else default_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(settings, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".chirp-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return path


def sound_cfg(settings: dict, name: str) -> dict:
    cfg = (settings.get("per_sound") or {}).get(name) or {}
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "volume": float(cfg.get("volume", 1.0) or 0.0),
        "trim_ms": int(cfg.get("trim_ms", 0) or 0),
        "gap_ms": int(cfg.get("gap_ms", 220) or 0),
    }
