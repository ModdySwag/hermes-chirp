"""Shared settings for chirp — plugin, panel and tray all read the same JSON file."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.append(str(_PLUGIN_ROOT))

import chirp_time  # noqa: E402  (plug-in root module; one clock implementation)
import chirp_lock  # noqa: E402  (cross-process lock for settings/rotation writes)

#: Re-exported so every surface (panel, tray, Studio, CLI) takes the same lock.
locked = chirp_lock.locked

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "volume": 0.6,
    "min_gap_ms": 90,
    "surfaces": ["cli", "tui", "desktop"],
    "pack": "default",
    "pack_index_url": "",
    "pack_rotation": {"enabled": False, "packs": []},
    "session_sounds": True,
    "turn_sounds": True,
    "tool_sounds": True,
    "model_sounds": True,
    "ui_sounds": True,
    "think_sounds": False,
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
    "ui_mode": "simple",
    "window_geometry": "",
    "ui_sections": {},
    "hidden_tabs": [],
    "sound_sort": "",
}

EXPORT_VERSION = 1

PROFILE_KEYS = ("enabled", "volume", "min_gap_ms", "surfaces", "pack", "session_sounds",
                "turn_sounds", "tool_sounds", "model_sounds", "ui_sounds", "think_sounds",
                "per_sound", "morph", "per_sound_morph", "assign", "quiet_hours",
                "surface_volume", "alerts")

#: Keys that live at the top level only — never captured into a profile snapshot.
GLOBAL_KEYS = ("profiles", "active_profile", "auto_profiles", "events", "monitor",
               "ui_mode", "pack_index_url", "pack_rotation", "window_geometry",
               "ui_sections", "hidden_tabs", "sound_sort")

#: The one palette the panel draws with; the doctor contrast check reads this.
PALETTE = {
    "bg": "#0a0f12",
    "panel": "#101a1f",
    "row": "#0d1518",
    "accent": "#2fd4c8",
    "dim": "#6f8f95",
    "text": "#d7e6e8",
    "warn": "#ffb057",
    "border": "#1d333a",
    "check": "#1d3a3a",
    "select": "#1d4a4a",
    "tooltip": "#13252b",
    "trough": "#1b2b31",
    "tree_select": "#17434a",
    "hover": "#16282f",
}

SOUNDS = [
    ("boot", "session start"),
    ("prompt", "prompt sent"),
    ("think", "reply starts streaming"),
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

#: One-click morpher characters (panel PRESETS + /chirp morph).
MORPH_PRESETS = {
    "clean": {"pitch": 0.0, "tape": 1.0, "crush": 16, "echo": 0.0, "wobble": 0.0, "humanise": 0.0, "reverse": False},
    "chipmunk": {"pitch": 8.0, "tape": 1.25, "crush": 16, "echo": 0.0, "wobble": 0.0, "humanise": 15.0, "reverse": False},
    "demon": {"pitch": -8.0, "tape": 0.8, "crush": 10, "echo": 0.3, "wobble": 0.2, "humanise": 0.0, "reverse": False},
    "ghost": {"pitch": 3.0, "tape": 1.0, "crush": 16, "echo": 0.65, "wobble": 0.35, "humanise": 0.0, "reverse": True},
    "lofi": {"pitch": 0.0, "tape": 0.9, "crush": 6, "echo": 0.15, "wobble": 0.2, "humanise": 10.0, "reverse": False},
    "radio": {"pitch": 0.0, "tape": 1.0, "crush": 8, "echo": 0.25, "wobble": 0.0, "humanise": 0.0, "reverse": False},
    "robot": {"pitch": 0.0, "tape": 1.0, "crush": 5, "echo": 0.0, "wobble": 0.5, "humanise": 0.0, "reverse": False},
}

#: Ready-made profiles, installed into the profile list with one click.
PROFILE_PRESETS: dict[str, dict] = {
    "focus": {"volume": 0.45, "tool_sounds": True,
              "morph": {"pitch": 0, "tape": 1.0, "crush": 16, "echo": 0.0, "wobble": 0.0, "humanise": 0},
              "per_sound": {"tool_term": {"volume": 0.6}, "tool_write": {"volume": 0.6},
                            "tool_read": {"volume": 0.45}}},
    "morning": {"volume": 0.65, "morph": {"pitch": 2, "tape": 1.0, "crush": 16,
                                          "echo": 0.0, "wobble": 0.0, "humanise": 20}},
    "day": {"volume": 0.6, "morph": {"pitch": 0, "tape": 1.0, "crush": 16,
                                     "echo": 0.0, "wobble": 0.0, "humanise": 10}},
    "evening": {"volume": 0.4, "morph": {"pitch": -1, "tape": 1.0, "crush": 16,
                                         "echo": 0.3, "wobble": 0.15, "humanise": 0}},
    "night": {"volume": 0.25, "tool_sounds": False,
              "morph": {"pitch": -2, "tape": 1.0, "crush": 16, "echo": 0.25, "wobble": 0.15, "humanise": 0}},
    "late-night": {"volume": 0.15, "tool_sounds": False, "turn_sounds": False,
                   "morph": {"pitch": -3, "tape": 0.95, "crush": 16, "echo": 0.4, "wobble": 0.2, "humanise": 0}},
    "gaming": {"volume": 0.5, "morph": {"pitch": 0, "tape": 1.0, "crush": 16,
                                        "echo": 0.3, "wobble": 0.25, "humanise": 0}},
    "cinema": {"volume": 0.3, "tool_sounds": False,
               "morph": {"pitch": -1, "tape": 1.0, "crush": 16, "echo": 0.5, "wobble": 0.2, "humanise": 0}},
    "retro": {"volume": 0.6, "morph": {"pitch": 0, "tape": 1.0, "crush": 8, "echo": 0.1, "wobble": 0.1, "humanise": 0}},
    "lofi": {"volume": 0.5, "morph": {"pitch": 0, "tape": 0.92, "crush": 6, "echo": 0.15,
                                      "wobble": 0.2, "humanise": 15}},
    "robot": {"volume": 0.55, "morph": {"pitch": 0, "tape": 1.0, "crush": 5, "echo": 0.0, "wobble": 0.4, "humanise": 0}},
    "chipmunk": {"volume": 0.5, "morph": {"pitch": 8, "tape": 1.2, "crush": 16, "echo": 0.0,
                                          "wobble": 0.0, "humanise": 15}},
    "deep": {"volume": 0.45, "morph": {"pitch": -7, "tape": 0.85, "crush": 16, "echo": 0.3,
                                       "wobble": 0.1, "humanise": 0}},
    "presentation": {"volume": 0.35, "tool_sounds": False,
                     "morph": {"pitch": 0, "tape": 1.0, "crush": 16, "echo": 0.2, "wobble": 0.0, "humanise": 0}},
    "quiet-tools": {"volume": 0.55, "tool_sounds": False, "turn_sounds": True},
    "everything": {"volume": 0.7, "session_sounds": True, "turn_sounds": True,
                   "tool_sounds": True, "ui_sounds": True},
    "max-fun": {"volume": 0.8, "morph": {"pitch": 0, "tape": 1.0, "crush": 10, "echo": 0.25,
                                         "wobble": 0.2, "humanise": 35}},
}

#: The clock plan installed by "INSTALL DAY PLAN": (profile name, profile preset, from, to)
DAY_PLAN = (
    ("morning", "morning", "06:00", "12:00"),
    ("day", "day", "12:00", "18:00"),
    ("evening", "evening", "18:00", "23:00"),
    ("night", "night", "23:00", "06:00"),
)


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


class SettingsReadError(Exception):
    """settings.json exists but could not be read (locked, permissions, I/O).

    Callers must NOT treat this as "empty settings": writing the defaults back
    over an unreadable file destroys every profile the user has.
    """


def _as_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() not in ("", "0", "false", "no", "off")


def _as_float(value, default: float, lo: float | None = None,
               hi: float | None = None) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if out != out or out in (float("inf"), float("-inf")):  # NaN / inf
        return default
    if lo is not None:
        out = max(lo, out)
    if hi is not None:
        out = min(hi, out)
    return out


def _as_int(value, default: int, lo: int | None = None, hi: int | None = None) -> int:
    return int(_as_float(value, float(default), lo, hi))


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_surfaces(value, default: list[str]) -> list[str]:
    if isinstance(value, str):
        parts = [part for part in re.split(r"[,\s;]+", value) if part]
    elif isinstance(value, (list, tuple)):
        parts = [str(part) for part in value if part]
    else:
        return list(default)
    clean: list[str] = []
    for part in parts:
        token = re.sub(r"[^a-z0-9_-]", "", str(part).strip().lower())
        if token and token not in clean:
            clean.append(token)
    return clean or list(default)


def _clean_sound(value) -> dict:
    raw = _as_dict(value)
    out = dict(raw)
    if "enabled" in out:
        out["enabled"] = _as_bool(out["enabled"], True)
    if "volume" in out:
        out["volume"] = _as_float(out["volume"], 1.0, 0.0, 1.0)
    for key in ("trim_ms", "gap_ms"):
        if key in out:
            out[key] = _as_int(out[key], 0, 0, 600_000)
    return out


def _clean_morph(value) -> dict:
    raw = _as_dict(value)
    out = dict(raw)
    if "pitch" in out:
        out["pitch"] = _as_float(out["pitch"], 0.0, -24.0, 24.0)
    if "tape" in out:
        out["tape"] = _as_float(out["tape"], 1.0, 0.5, 2.0)
    if "reverse" in out:
        out["reverse"] = _as_bool(out["reverse"], False)
    if "crush" in out:
        out["crush"] = _as_int(out["crush"], 16, 1, 16)
    for key in ("echo", "wobble"):
        if key in out:
            out[key] = _as_float(out[key], 0.0, 0.0, 1.0)
    if "humanise" in out:  # percent: the panel offers 0/10/25/50
        out["humanise"] = _as_float(out["humanise"], 0.0, 0.0, 100.0)
    return out


def _clean_alerts(value) -> dict:
    raw = _as_dict(value)
    out = dict(raw)
    for key in ("enabled", "balloon"):
        if key in out:
            out[key] = _as_bool(out[key], True)
    if "context_pct" in out:
        out["context_pct"] = _as_int(out["context_pct"], 80, 0, 100)
    for key in ("stall_min", "repeat_min"):
        if key in out:
            out[key] = _as_int(out[key], 5 if key == "stall_min" else 10, 0, 1440)
    if "kinds" in out:
        out["kinds"] = {str(name): _as_bool(flag, True)
                        for name, flag in _as_dict(out["kinds"]).items()}
    return out


def _clean_layer(layer: dict) -> dict:
    """Coerce one settings layer (base or profile) to the shapes every surface expects.

    Only keys that are present are touched, so a partial profile stays partial.
    """
    out = dict(layer)
    if "enabled" in out:
        out["enabled"] = _as_bool(out["enabled"], True)
    for key in ("session_sounds", "turn_sounds", "tool_sounds", "model_sounds", "ui_sounds"):
        if key in out:
            out[key] = _as_bool(out[key], True)
    if "think_sounds" in out:
        out["think_sounds"] = _as_bool(out["think_sounds"], False)
    if "volume" in out:
        out["volume"] = _as_float(out["volume"], 0.6, 0.0, 1.0)
    if "min_gap_ms" in out:
        out["min_gap_ms"] = _as_int(out["min_gap_ms"], 90, 0, 60_000)
    if "surfaces" in out:
        out["surfaces"] = _as_surfaces(out["surfaces"], ["cli", "tui", "desktop"])
    if "pack" in out:
        out["pack"] = str(out.get("pack") or "default").strip() or "default"
    if "pack_index_url" in out:
        out["pack_index_url"] = str(out.get("pack_index_url") or "")
    if "per_sound" in out:
        out["per_sound"] = {str(stem): _clean_sound(cfg)
                            for stem, cfg in _as_dict(out["per_sound"]).items()}
    if "per_sound_morph" in out:
        out["per_sound_morph"] = {str(stem): _clean_morph(cfg)
                                  for stem, cfg in _as_dict(out["per_sound_morph"]).items()}
    if "morph" in out:
        out["morph"] = _clean_morph(out["morph"])
    if "assign" in out:
        out["assign"] = {str(stem): str(name) for stem, name in _as_dict(out["assign"]).items()
                         if name}
    if "quiet_hours" in out:
        quiet = _as_dict(out["quiet_hours"])
        out["quiet_hours"] = {"from": str(quiet.get("from") or ""),
                              "to": str(quiet.get("to") or "")}
    if "alerts" in out:
        out["alerts"] = _clean_alerts(out["alerts"])
    if "surface_volume" in out:
        out["surface_volume"] = {str(name): _as_float(level, 1.0, 0.0, 2.0)
                                 for name, level in _as_dict(out["surface_volume"]).items()}
    return out


def normalize(data) -> dict:
    """The one shape guard: every reader gets usable types, whatever the file says."""
    raw = _as_dict(data)
    out = _clean_layer(raw)
    out["monitor"] = _as_bool(raw.get("monitor"), True)
    out["active_profile"] = str(raw.get("active_profile") or "default").strip() or "default"
    profiles = _as_dict(raw.get("profiles"))
    out["profiles"] = {str(name): _clean_layer(cfg)
                       for name, cfg in profiles.items() if isinstance(cfg, dict)}
    rotation = _as_dict(raw.get("pack_rotation"))
    out["pack_rotation"] = {
        "enabled": _as_bool(rotation.get("enabled"), False),
        "packs": [str(name) for name in (rotation.get("packs") or [])
                  if str(name).strip()] if isinstance(rotation.get("packs"), list) else [],
    }
    rules = raw.get("auto_profiles")
    out["auto_profiles"] = [
        {"from": str(rule.get("from") or ""), "to": str(rule.get("to") or ""),
         "profile": str(rule.get("profile") or "")}
        for rule in (rules if isinstance(rules, list) else [])
        if isinstance(rule, dict)
    ]
    events = raw.get("events")
    out["events"] = [dict(item) for item in (events if isinstance(events, list) else [])
                     if isinstance(item, dict)]
    out["ui_mode"] = "advanced" if str(raw.get("ui_mode") or "").strip().lower() == "advanced" else "simple"
    out["window_geometry"] = str(raw.get("window_geometry") or "")
    out["sound_sort"] = str(raw.get("sound_sort") or "")
    out["ui_sections"] = _as_dict(raw.get("ui_sections"))
    hidden = raw.get("hidden_tabs")
    out["hidden_tabs"] = [str(name) for name in hidden] if isinstance(hidden, list) else []
    return out


def with_defaults(data: dict) -> dict:
    """A read view of sparse settings with the code defaults filled in."""
    return normalize(_merge(DEFAULTS, data if isinstance(data, dict) else {}))


def _quarantine(path: Path) -> None:
    """Keep a genuinely broken file aside for recovery; never overwrite it in place."""
    try:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path.replace(path.with_suffix(path.suffix + f".corrupt-{stamp}"))
    except OSError:
        pass


_LAST_GOOD: dict[str, dict] = {}


def load(path: Path | str | None = None) -> dict:
    path = Path(path) if path else default_settings_path()
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        text = "{}"
    except UnicodeDecodeError:
        _quarantine(path)
        text = "{}"
    except OSError as exc:
        # A locked/permission-denied file is NOT corruption: callers must retry
        # or refuse to write, never replace the user's profiles with defaults.
        # If this process has read the file before, serve that good copy so a
        # momentary lock cannot crash a menu build or a panel paint.
        cached = _LAST_GOOD.get(str(path))
        if cached is not None:
            return copy.deepcopy(cached)
        raise SettingsReadError(f"could not read {path}: {exc}") from exc
    try:
        data = json.loads(text or "{}")
        if not isinstance(data, dict):
            raise ValueError("settings.json is not a JSON object")
    except (json.JSONDecodeError, ValueError):
        _quarantine(path)
        data = {}
    result = normalize(_merge(DEFAULTS, data))
    _LAST_GOOD[str(path)] = copy.deepcopy(result)
    return result



def save(path: Path | str | None, settings: dict) -> Path:
    path = Path(path) if path else default_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(settings, indent=2, sort_keys=True) + "\n"
    if path.is_file():
        try:
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
        except OSError:
            pass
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
    try:
        _LAST_GOOD[str(path)] = copy.deepcopy(settings)
    except Exception:
        pass
    return path


def rotate_log(path: Path | str, max_bytes: int = 512_000, keep_lines: int = 400) -> None:
    """Trim an append-only log once it grows past max_bytes, keeping the newest lines."""
    path = Path(path)
    try:
        if not path.is_file() or path.stat().st_size <= max_bytes:
            return
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-keep_lines:]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def wrap_export(settings: dict) -> dict:
    """Tag a settings export so future versions can migrate it."""
    return {"chirp-export": EXPORT_VERSION, "settings": settings}


# ------------------------------------------------------------------- contrast

def _channel_luminance(value: int) -> float:
    channel = value / 255.0
    return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4


def relative_luminance(color: str) -> float:
    """WCAG relative luminance for a #rrggbb colour."""
    text = str(color).lstrip("#")
    if len(text) != 6:
        raise ValueError(f"not a #rrggbb colour: {color!r}")
    red, green, blue = (int(text[index:index + 2], 16) for index in (0, 2, 4))
    return (0.2126 * _channel_luminance(red)
            + 0.7152 * _channel_luminance(green)
            + 0.0722 * _channel_luminance(blue))


def contrast_ratio(foreground: str, background: str) -> float:
    """WCAG 2.x contrast ratio between two #rrggbb colours (1.0 - 21.0)."""
    high, low = sorted((relative_luminance(foreground), relative_luminance(background)), reverse=True)
    return (high + 0.05) / (low + 0.05)


#: Panel colour pairs that carry text, with their WCAG AA floor.
CONTRAST_PAIRS = (
    ("text on bg", "text", "bg", 4.5),
    ("text on panel", "text", "panel", 4.5),
    ("text on row", "text", "row", 4.5),
    ("dim on bg", "dim", "bg", 4.5),
    ("dim on panel", "dim", "panel", 4.5),
    ("dim on row", "dim", "row", 4.5),
    ("accent on bg", "accent", "bg", 4.5),
    ("accent on panel", "accent", "panel", 4.5),
    ("accent on row", "accent", "row", 4.5),
    ("warn on bg", "warn", "bg", 4.5),
    ("warn on panel", "warn", "panel", 4.5),
    ("warn on row", "warn", "row", 4.5),
)


def contrast_report() -> list[tuple[str, float, float, bool]]:
    """(label, ratio, floor, passes) for every text pair in the panel palette."""
    rows = []
    for label, fg_key, bg_key, floor in CONTRAST_PAIRS:
        ratio = contrast_ratio(PALETTE[fg_key], PALETTE[bg_key])
        rows.append((label, ratio, floor, ratio >= floor))
    return rows


# ---------------------------------------------------------- dotted config keys

def get_path(mapping: dict, key: str, default=None):
    """Read a dotted key (`alerts.context_pct`) out of nested dicts."""
    node = mapping
    for part in str(key).split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def set_path(mapping: dict, key: str, value) -> None:
    """Write a dotted key into nested dicts, creating intermediate objects."""
    parts = [part for part in str(key).split(".") if part]
    if not parts:
        raise ValueError("empty config key")
    node = mapping
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def unset_path(mapping: dict, key: str) -> bool:
    """Remove a dotted key; returns True when it existed."""
    parts = [part for part in str(key).split(".") if part]
    if not parts:
        raise ValueError("empty config key")
    node = mapping
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            return False
        node = child
    if parts[-1] in node:
        del node[parts[-1]]
        return True
    return False


def tail_lines(path: Path | str, count: int = 200, max_bytes: int = 128 * 1024) -> list[str]:
    """Read only the tail of a growing log instead of loading the whole file."""
    path = Path(path)
    try:
        size = path.stat().st_size
        start = max(0, size - max(1, int(max_bytes)))
        with open(path, "rb") as handle:
            handle.seek(start)
            raw = handle.read()
    except OSError:
        return []
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]  # drop the partial first line
    return lines[-max(1, int(count)):]



def unwrap_export(data) -> dict:
    """Return the settings object from a tagged or legacy flat export."""
    if not isinstance(data, dict):
        raise ValueError("export is not a JSON object")
    if "chirp-export" not in data:
        return data  # legacy: the settings object itself
    try:
        version = int(data.get("chirp-export") or 0)
    except (TypeError, ValueError):
        version = 0
    if version != EXPORT_VERSION:
        raise ValueError(f"unsupported chirp export version: {data.get('chirp-export')!r}")
    payload = data.get("settings")
    if not isinstance(payload, dict):
        raise ValueError("export has no settings object")
    return payload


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
    """A full, isolated copy of every profile key (nested dicts included).

    Every caller — panel duplicate, CLI save, Studio new/duplicate, presets —
    builds profiles through this one constructor, so a snapshot can never alias
    the live settings tree.
    """
    return {key: copy.deepcopy(settings.get(key, DEFAULTS.get(key))) for key in PROFILE_KEYS}


def build_profile(preset_name: str) -> dict:
    """A full profile snapshot from a ready-made preset (defaults + the preset's overrides)."""
    base = copy.deepcopy(DEFAULTS)
    preset = PROFILE_PRESETS.get(preset_name) or {}
    for key, value in preset.items():
        if key == "morph" and isinstance(value, dict):
            base["morph"] = {**base.get("morph", {}), **value}
        elif key == "per_sound" and isinstance(value, dict):
            base["per_sound"] = {**(base.get("per_sound") or {}), **value}
        else:
            base[key] = value
    return snapshot(base)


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


#: One clock implementation for the engine and every app surface (chirp_time.py at the
#: plugin root). Re-exported under the historical names so panel/tray/CLI imports hold.
auto_profile_for = chirp_time.auto_profile_for
in_quiet_hours = chirp_time.in_quiet_hours

