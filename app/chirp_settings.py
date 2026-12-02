"""Shared settings for chirp — plugin, panel and tray all read the same JSON file."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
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
    "morph": {"pitch": 0.0, "tape": 1.0, "reverse": False, "crush": 16,
              "echo": 0.0, "wobble": 0.0, "humanise": 0.0},
    "per_sound_morph": {},
    "assign": {},
    "profiles": {},
    "active_profile": "default",
    "auto_profiles": [],
    "quiet_hours": {"from": "", "to": ""},
    "surface_volume": {},
    "alerts": {
        "enabled": True,
        "balloon": True,
        "context_pct": 80,
        "stall_min": 5,
        "repeat_min": 10,
        "kinds": {"model_dropout": True, "context": True, "stall": True,
                  "intervention": True, "turn_failed": True},
    },
    "events": [],
    "monitor": True,
}

PROFILE_KEYS = ("enabled", "volume", "min_gap_ms", "surfaces", "pack", "session_sounds",
                "turn_sounds", "tool_sounds", "model_sounds", "ui_sounds", "per_sound",
                "morph", "per_sound_morph", "assign", "quiet_hours", "surface_volume")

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

MORPH_SLIDERS = [
    ("pitch", "PITCH", -12.0, 12.0, "st"),
    ("tape", "TAPE", 0.5, 2.0, "x"),
    ("crush", "CRUSH", 3.0, 16.0, "bit"),
    ("echo", "ECHO", 0.0, 1.0, "mix"),
    ("wobble", "WOBBLE", 0.0, 1.0, "dep"),
    ("humanise", "HUMANISE", 0.0, 100.0, "ct"),
]


def default_settings_path() -> Path:
    home = os.environ.get("HERMES_HOME") or str(
        Path(os.environ.get("LOCALAPPDATA", "")) / "hermes" / "profiles" / "deepseek"
    )
    return Path(home) / "plugins" / "chirp" / "settings.json"


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = {**out[key], **value}
        else:
            out[key] = value
    return out


def load(path: Path | str | None = None) -> dict:
    path = Path(path) if path else default_settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    merged = _merge(DEFAULTS, data if isinstance(data, dict) else {})
    if not isinstance(merged.get("profiles"), dict):
        merged["profiles"] = {}
    return merged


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


def morph_cfg(settings: dict, name: str | None = None) -> dict:
    base = dict(DEFAULTS["morph"])
    base.update(settings.get("morph") or {})
    if name:
        base.update((settings.get("per_sound_morph") or {}).get(name) or {})
    return base


# --------------------------------------------------------------------------- profiles

def snapshot(settings: dict) -> dict:
    return {key: settings.get(key, DEFAULTS.get(key)) for key in PROFILE_KEYS}


def save_profile(settings: dict, name: str) -> dict:
    name = name.strip() or "profile"
    settings.setdefault("profiles", {})[name] = snapshot(settings)
    settings["active_profile"] = name
    return settings


def load_profile(settings: dict, name: str) -> dict:
    profiles = settings.get("profiles") or {}
    if name not in profiles:
        return settings
    settings.update(profiles[name])
    settings["active_profile"] = name
    return settings


def delete_profile(settings: dict, name: str) -> dict:
    (settings.get("profiles") or {}).pop(name, None)
    if settings.get("active_profile") == name:
        settings["active_profile"] = "default"
    return settings


def auto_profile_for(settings: dict, when: datetime | None = None) -> str | None:
    """Return the profile name whose window contains `when` (handles wrap past midnight)."""
    when = when or datetime.now()
    minutes = when.hour * 60 + when.minute
    for rule in settings.get("auto_profiles") or []:
        start = _hm(rule.get("from", ""))
        end = _hm(rule.get("to", ""))
        if start is None or end is None or not rule.get("profile"):
            continue
        if start <= end:
            if start <= minutes < end:
                return str(rule["profile"])
        elif minutes >= start or minutes < end:
            return str(rule["profile"])
    return None


def _hm(text: str) -> int | None:
    try:
        hour, minute = str(text).split(":")
        return int(hour) * 60 + int(minute)
    except Exception:
        return None


def in_quiet_hours(settings: dict, when: datetime | None = None) -> bool:
    quiet = settings.get("quiet_hours") or {}
    start = _hm(quiet.get("from", ""))
    end = _hm(quiet.get("to", ""))
    if start is None or end is None:
        return False
    when = when or datetime.now()
    minutes = when.hour * 60 + when.minute
    if start <= end:
        return start <= minutes < end
    return minutes >= start or minutes < end
