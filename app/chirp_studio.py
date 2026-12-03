"""chirp studio — the local web surface.

Serves the Studio UI on 127.0.0.1 with a one-time token and exposes the small API
the page needs: read state, write settings, play a cue, manage profiles and the
pack library. No external deps.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import shutil
import threading
import time
import urllib.parse
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import chirp_settings as cs

GROUP = {
    "boot": "session", "prompt": "turn", "think": "turn", "done": "turn",
    "error": "turn", "stop": "turn", "model": "model", "approval": "approval",
    "subagent": "subagent", "compact": "compact",
}

VALID_SOUNDS = tuple(stem for stem, _label in cs.SOUNDS)
#: Alert kinds the engine can raise, with the sentence the page shows.
ALERT_KINDS = (
    ("model_dropout", "Model dropouts / API errors"),
    ("context", "Context window filling"),
    ("stall", "Stalled turns"),
    ("intervention", "Approvals / interventions"),
    ("turn_failed", "Failed turns"),
)
_HHMM = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")
_SURFACE = re.compile(r"^[a-z0-9_-]{1,24}$")
#: Cap for a replaced cue; the shipped cues are well under 2 s of 16-bit mono.
MAX_WAV_BYTES = 10 * 1024 * 1024
MAX_BODY = 14 * 1024 * 1024   # base64 of a 10 MB WAV plus JSON overhead
BODY_TIMEOUT = 20.0
#: How long /api/state memoises the pack listing and its rows. Short so a pack dropped in
#: (or removed) by the CLI or a folder copy shows up on the next poll; the Studio's own
#: install/delete paths invalidate outright instead of waiting it out.
PACK_CACHE_TTL = 2.0


def _default_packs() -> list[str]:
    """Fallback pack listing when the host did not pass one in (standalone runs)."""
    try:
        import chirp as engine_mod
        return engine_mod.list_packs()
    except Exception:
        return ["default"]


def _default_user_packs_dir():
    try:
        import chirp as engine_mod
        return engine_mod.user_packs_dir()
    except Exception:
        return None


def _default_packs_roots():
    try:
        import chirp as engine_mod
        return engine_mod.packs_roots()
    except Exception:
        return []


_DURATION_CACHE: dict[str, tuple[tuple[int, int], int]] = {}


def _duration(path: Path) -> int:
    """WAV length in ms, memoised by (mtime, size) so /api/state stops reopening 16 files."""
    key = str(path)
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = (0, 0)
    cached = _DURATION_CACHE.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        with wave.open(str(path), "rb") as reader:
            ms = int(round(1000 * reader.getnframes() / (reader.getframerate() or 44100)))
    except Exception:
        ms = 0
    _DURATION_CACHE[key] = (stamp, ms)
    return ms


def _preset_name(morph: dict) -> str:
    """Name the morph preset *morph* matches, or "custom" when it is hand-tuned."""
    for name, preset in cs.MORPH_PRESETS.items():
        if all(abs(float(morph.get(key, preset[key])) - float(value)) < 1e-6
               for key, value in preset.items()):
            return name
    return "custom"


def _active_profiles(raw: dict) -> tuple[str, str, str]:
    """Return (chosen, effective, auto) profile names for the first matching auto rule."""
    profiles = raw.get("profiles") or {}
    chosen = str(raw.get("active_profile") or "default")
    try:
        auto = cs.auto_profile_for(raw) or ""
    except Exception:
        auto = ""
    if auto == "default" or not isinstance(profiles.get(auto), dict):
        auto = ""
    return chosen, (auto or chosen), auto


def _invalidate_packs(ctx: "StudioContext") -> None:
    """Drop the memoised pack listing after an install or a delete this Studio performed."""
    with ctx.pack_cache_lock:
        ctx.pack_cache = None


def _pack_snapshot(ctx: "StudioContext") -> tuple[list[str], dict[str, dict]]:
    """Sorted pack names plus their (title, cue count) rows, memoised for PACK_CACHE_TTL.

    The active flag is not stored here: it follows the current pack setting, so _pack_rows
    applies it per call and a pack switch can never serve a stale flag. The lock is only
    held around the cache reads/writes, never across the pack.json reads and globs.
    """
    with ctx.pack_cache_lock:
        cached = ctx.pack_cache
        if cached is not None and time.monotonic() - cached["at"] < PACK_CACHE_TTL:
            return list(cached["names"]), dict(cached["rows"])
    names = sorted({str(name) for name in (ctx.list_packs() or [])})
    roots = []
    try:
        roots = [Path(root) for root in (ctx.packs_roots() or [])]
    except Exception:
        roots = []
    rows: dict[str, dict] = {}
    for name in names:
        folder = None
        for root in roots:
            candidate = root / name
            if candidate.is_dir():
                folder = candidate
                break
        meta = {}
        cues = 0
        if folder is not None:
            try:
                data = json.loads((folder / "pack.json").read_text(encoding="utf-8"))
                meta = data if isinstance(data, dict) else {}
            except Exception:
                meta = {}
            cues = len(list(folder.glob("*.wav")))
        wavs: list[str] = []
        custom: list[str] = []
        if folder is not None:
            try:
                wavs = sorted((path.name for path in folder.glob("*.wav")), key=str.lower)
                custom = [path.name for path in _custom_wavs(folder)]
            except OSError:
                wavs, custom = [], []
        rows[name] = {
            "title": str(meta.get("title") or name.replace("-", " ").title()),
            "cues": cues,
            "wavs": wavs,
            "custom": custom,
        }
    with ctx.pack_cache_lock:
        ctx.pack_cache = {"at": time.monotonic(), "names": names, "rows": rows}
    return list(names), dict(rows)


def _pack_row(name: str, meta: dict | None, active: str) -> dict:
    meta = meta or {}
    return {
        "name": name,
        "title": str(meta.get("title") or name.replace("-", " ").title()),
        "cues": int(meta.get("cues") or 0),
        "active": name == active,
    }


def _pack_rows(ctx: "StudioContext", state: dict) -> list[dict]:
    active = str(state.get("pack") or "default")
    names, rows = _pack_snapshot(ctx)
    return [_pack_row(name, rows.get(name), active) for name in names]


def _layer(raw: dict) -> dict:
    """The layer the active profile plays: the base for default, else its overlay."""
    name = str(raw.get("active_profile") or "default")
    profiles = raw.get("profiles") if isinstance(raw.get("profiles"), dict) else {}
    profile = profiles.get(name)
    return profile if name != "default" and isinstance(profile, dict) else raw


def _pack_folder(ctx: "StudioContext") -> Path:
    """The active pack folder (rotation-aware), or an empty path when it cannot resolve."""
    try:
        return Path(ctx.engine._pack_dir())
    except Exception:
        return Path()


def _custom_wavs(folder: Path) -> list[Path]:
    try:
        return sorted((folder / "custom").glob("*.wav"), key=lambda path: path.name.lower())
    except OSError:
        return []


def sound_library(ctx: "StudioContext", state: dict) -> dict:
    """The active pack's custom WAVs, its shipped WAVs, and what every cue resolves to.

    The page's My sounds view is built from this; resolving through the engine keeps
    it honest about assignments (custom/foo.wav, a bare pack name, or a fallback).
    """
    folder = _pack_folder(ctx)
    try:
        _names, rows = _pack_snapshot(ctx)
    except Exception:
        rows = {}
    meta = rows.get(folder.name) or {}
    if meta:
        pack_files = list(meta.get("wavs") or [])
        custom_names = list(meta.get("custom") or [])
    else:
        try:
            pack_files = sorted((path.name for path in folder.glob("*.wav")), key=str.lower)
        except OSError:
            pack_files = []
        custom_names = [path.name for path in _custom_wavs(folder)]
    files = []
    for name in custom_names:
        path = folder / "custom" / name
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        files.append({"name": name, "ms": _duration(path), "bytes": size})
    assign = state.get("assign") if isinstance(state.get("assign"), dict) else {}
    resolved: dict[str, str] = {}
    for stem, _label in cs.SOUNDS:
        try:
            resolved[stem] = ctx.engine._stem_path(stem).name
        except Exception:
            resolved[stem] = f"{stem}.wav"
    for row in files:
        row["assigned"] = sorted(stem for stem, name in resolved.items()
                                 if name == row["name"] and assign.get(stem))
    return {
        "pack": folder.name if folder.name else "default",
        "files": files,
        "pack_files": pack_files,
        "assign": {str(key): str(value) for key, value in assign.items() if key != "__audition__"},
        "resolved": resolved,
    }


def build_state(ctx: "StudioContext") -> dict:
    raw = cs.load(ctx.settings_path)
    profiles = raw.get("profiles") or {}
    chosen, effective, auto = _active_profiles(raw)
    state = dict(raw)
    if effective != "default" and isinstance(profiles.get(effective), dict):
        state.update(profiles[effective])

    sounds = []
    for stem, label in cs.SOUNDS:
        cfg = cs.sound_cfg(state, stem)
        path = ctx.engine._stem_path(stem)
        sounds.append({
            "id": stem,
            "label": label,
            "group": GROUP.get(stem, "tool" if stem.startswith("tool_") else "turn"),
            "ms": _duration(path),
            "enabled": cfg["enabled"],
            "level": cfg["volume"],
            "trim": cfg["trim_ms"],
            "gap": cfg["gap_ms"],
            "morph": _preset_name(cs.morph_cfg(state, stem)),
            "file": path.name,
        })

    def _layer(name: str) -> dict:
        snap = profiles.get(name) if name != "default" else {}
        snap = snap if isinstance(snap, dict) else {}
        return {
            "name": name,
            "volume": float(snap.get("volume", raw.get("volume", 0.6)) or 0.0),
            "pack": str(snap.get("pack") or raw.get("pack") or "default"),
            "active": name == effective,
        }

    alerts_in = state.get("alerts") if isinstance(state.get("alerts"), dict) else {}
    quiet_in = state.get("quiet_hours") if isinstance(state.get("quiet_hours"), dict) else {}

    rotation_cfg = {}
    rotation_next = ""
    rotation_count = 0
    rotation_packs = []
    try:
        rotation_cfg = ctx.engine.rotation_cfg(raw)
        rotation_next = ctx.engine.rotation_next_pack(raw) or ""
        rotation_count = len(ctx.engine._installed_rotation_packs(raw))
        rotation_packs = [str(name) for name in (rotation_cfg.get("packs") or [])]
    except Exception:
        pass

    pack_list = _pack_rows(ctx, state)

    return {
        "version": ctx.version,
        "enabled": bool(state.get("enabled", True)),
        "volume": float(state.get("volume", 0.6) or 0.0),
        "profile": effective,
        "active_profile": chosen,
        "auto": auto,
        "profiles": sorted(str(name) for name in profiles),
        "profile_list": [_layer("default")] + [_layer(str(name)) for name in sorted(profiles)],
        "pack": str(state.get("pack") or "default"),
        "packs": [row["name"] for row in pack_list],
        "pack_list": pack_list,
        "think": bool(state.get("think_sounds", False)),
        "surfaces": state.get("surfaces") or ["cli", "tui", "desktop"],
        "min_gap": int(state.get("min_gap_ms", 90) or 0),
        "quiet": {"from": str(quiet_in.get("from") or ""), "to": str(quiet_in.get("to") or "")},
        "alerts": {
            "enabled": bool(alerts_in.get("enabled", True)),
            "balloon": bool(alerts_in.get("balloon", True)),
            "context_pct": int(alerts_in.get("context_pct", 80) or 0),
            "stall_min": int(alerts_in.get("stall_min", 5) or 0),
            "repeat_min": int(alerts_in.get("repeat_min", 10) or 0),
        },
        "rotation": {
            "enabled": bool(rotation_cfg.get("enabled")),
            "next": rotation_next,
            "count": rotation_count,
            "packs": rotation_packs,
        },
        "auto_rules": [
            {"from": str(rule.get("from") or ""), "to": str(rule.get("to") or ""),
             "profile": str(rule.get("profile") or "")}
            for rule in (raw.get("auto_profiles") or []) if isinstance(rule, dict)
        ],
        "sounds": sounds,
        "morph": cs.morph_cfg(state),
        "per_sound_morph": {str(key): dict(value)
                            for key, value in (state.get("per_sound_morph") or {}).items()
                            if isinstance(value, dict)},
        "assign": {str(key): str(value)
                   for key, value in (state.get("assign") or {}).items() if key != "__audition__"},
        "library": sound_library(ctx, state),
    }


def _clamp(value, low: float, high: float) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return low



class SettingsUnreadable(cs.SettingsReadError):
    """settings.json exists but cannot be read; handlers must refuse, never write over it."""


def _save(ctx: "StudioContext", raw: dict) -> None:
    cs.save(ctx.settings_path, raw)
    try:
        ctx.engine._settings_at = -10.0
        ctx.engine._effective_at = -10.0
    except Exception:
        pass


def _raw_file(ctx: "StudioContext") -> dict:
    try:
        text = ctx.settings_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise SettingsUnreadable(f"settings.json could not be read: {exc}") from exc
    try:
        raw = json.loads(text or "{}")
    except json.JSONDecodeError as exc:
        raise SettingsUnreadable("settings.json is not valid JSON; refusing to overwrite it") from exc
    if not isinstance(raw, dict):
        raise SettingsUnreadable("settings.json is not a JSON object; refusing to overwrite it")
    # wrong-shaped keys must not crash a handler later (profile UI, alerts, morphs)
    for key in ("profiles", "alerts", "per_sound", "per_sound_morph", "morph", "surface_volume"):
        if key in raw and not isinstance(raw[key], dict):
            raw.pop(key)
    for key in ("auto_profiles", "events"):
        if key in raw and not isinstance(raw[key], list):
            raw.pop(key)
    return raw


def _locked(ctx: "StudioContext", fn, *args):
    """Run one mutating handler under the cross-process settings lock.

    Every handler reads settings.json, mutates one layer and rewrites it; a tray
    or panel write landing between those steps used to be lost.  The lock spans
    the whole read-modify-write, and a slow/locked file surfaces as the handler's
    own 500 instead of a silent overwrite.
    """
    with cs.locked(ctx.settings_path):
        return fn(*args)


def _apply_alerts(layer: dict, raw: dict, source: dict) -> None:
    """Merge one alerts patch into *layer*, keeping the kinds map complete.

    `alerts` is a PROFILE key: base, then the layer's overlay, then this patch.
    Stall/repeat 0 disables that alert, as in the panel.
    """
    current = dict(cs.DEFAULTS.get("alerts") or {})
    base_alerts = cs.with_defaults(raw).get("alerts")
    if isinstance(base_alerts, dict):
        current.update(base_alerts)
    if layer is not raw and isinstance(layer.get("alerts"), dict):
        current.update(layer["alerts"])
    kinds = current.get("kinds") if isinstance(current.get("kinds"), dict) else {}
    kinds = {name: bool(kinds.get(name, True)) for name, _label in ALERT_KINDS}
    if "enabled" in source:
        current["enabled"] = bool(source["enabled"])
    if "balloon" in source:
        current["balloon"] = bool(source["balloon"])
    if "context_pct" in source:
        current["context_pct"] = int(_clamp(source["context_pct"], 1, 100))
    if "stall_min" in source:
        current["stall_min"] = int(_clamp(source["stall_min"], 0, 1440))
    if "repeat_min" in source:
        current["repeat_min"] = int(_clamp(source["repeat_min"], 0, 1440))
    if isinstance(source.get("kinds"), dict):
        for name, value in source["kinds"].items():
            if name in kinds:
                kinds[name] = bool(value)
    current["kinds"] = kinds
    layer["alerts"] = current


def apply_settings(ctx: "StudioContext", body: dict) -> dict:
    """Apply the Phase-1/2 updates, profile-aware, and bump the engine."""
    raw = _raw_file(ctx)
    target = _layer(raw)

    if "volume" in body:
        target["volume"] = _clamp(body["volume"], 0.0, 1.0)
    if "enabled" in body:
        target["enabled"] = bool(body["enabled"])
    if "think" in body:
        target["think_sounds"] = bool(body["think"])
    if "min_gap" in body:
        target["min_gap_ms"] = int(_clamp(body["min_gap"], 0, 5000))
    if "surfaces" in body:
        parts = re.split(r"[;,]", body["surfaces"]) if isinstance(body["surfaces"], str) else body["surfaces"]
        clean: list[str] = []
        if isinstance(parts, (list, tuple)):
            for part in list(parts)[:12]:
                text = str(part).strip().lower()
                if text and _SURFACE.match(text) and text not in clean:
                    clean.append(text)
        target["surfaces"] = clean or ["cli", "tui", "desktop"]
    if isinstance(body.get("quiet"), dict):
        quiet = body["quiet"]
        start = str(quiet.get("from") or "").strip()
        end = str(quiet.get("to") or "").strip()
        if (not start and not end) or (_HHMM.match(start) and _HHMM.match(end)):
            target["quiet_hours"] = {"from": start, "to": end}
    if isinstance(body.get("alerts"), dict):
        _apply_alerts(target, raw, body["alerts"])
    if "monitor" in body:
        raw["monitor"] = bool(body["monitor"])
    if "pack" in body:
        pack = str(body["pack"] or "")
        if pack in ctx.list_packs():
            target["pack"] = pack
    if isinstance(body.get("rotation"), dict):
        rotation = body["rotation"]
        cfg = raw.setdefault("pack_rotation", {})
        if not isinstance(cfg, dict):
            cfg = {}
            raw["pack_rotation"] = cfg
        if "enabled" in rotation:
            cfg["enabled"] = bool(rotation["enabled"])
        if isinstance(rotation.get("packs"), list):
            installed = ctx.list_packs()
            cfg["packs"] = [str(item) for item in rotation["packs"] if str(item) in installed]

    sound = str(body.get("sound") or "")
    if sound and sound in VALID_SOUNDS:
        per_sound = target.setdefault("per_sound", {})
        if body.get("sound_reset"):
            per_sound.pop(sound, None)
            (target.get("per_sound_morph") or {}).pop(sound, None)
        else:
            entry = per_sound.setdefault(sound, {})
            if "sound_enabled" in body:
                entry["enabled"] = bool(body["sound_enabled"])
            if "sound_level" in body:
                entry["volume"] = _clamp(body["sound_level"], 0.0, 1.0)
            if "sound_trim" in body:
                entry["trim_ms"] = int(_clamp(body["sound_trim"], 0, 60000))
            if "sound_gap" in body:
                entry["gap_ms"] = int(_clamp(body["sound_gap"], 0, 5000))
            morph_name = str(body.get("sound_morph") or "")
            if morph_name in cs.MORPH_PRESETS:
                morphs = target.setdefault("per_sound_morph", {})
                if morph_name == "clean":
                    morphs.pop(sound, None)
                else:
                    morphs[sound] = dict(cs.MORPH_PRESETS[morph_name])
            params = body.get("sound_morph_params")
            if isinstance(params, dict):
                cleaned = {}
                if "pitch" in params:
                    cleaned["pitch"] = round(_clamp(params["pitch"], -24, 24), 2)
                if "tape" in params:
                    cleaned["tape"] = round(_clamp(params["tape"], 0.25, 4.0), 3)
                if "crush" in params:
                    cleaned["crush"] = int(_clamp(params["crush"], 3, 16))
                if "echo" in params:
                    cleaned["echo"] = round(_clamp(params["echo"], 0.0, 1.0), 3)
                if "wobble" in params:
                    cleaned["wobble"] = round(_clamp(params["wobble"], 0.0, 1.0), 3)
                if "humanise" in params:
                    cleaned["humanise"] = round(_clamp(params["humanise"], 0.0, 1.0), 3)
                if "reverse" in params:
                    cleaned["reverse"] = bool(params["reverse"])
                if cleaned:
                    target.setdefault("per_sound_morph", {})[sound] = cleaned

    if isinstance(body.get("morph"), dict):
        source = body["morph"]
        morph = target.get("morph") if isinstance(target.get("morph"), dict) else {}
        morph = dict(morph)
        if "pitch" in source:
            morph["pitch"] = round(_clamp(source["pitch"], -24, 24), 2)
        if "tape" in source:
            morph["tape"] = round(_clamp(source["tape"], 0.25, 4.0), 3)
        if "crush" in source:
            morph["crush"] = int(_clamp(source["crush"], 3, 16))
        if "echo" in source:
            morph["echo"] = round(_clamp(source["echo"], 0.0, 1.0), 3)
        if "wobble" in source:
            morph["wobble"] = round(_clamp(source["wobble"], 0.0, 1.0), 3)
        if "humanise" in source:
            morph["humanise"] = round(_clamp(source["humanise"], 0.0, 1.0), 3)
        if "reverse" in source:
            morph["reverse"] = bool(source["reverse"])
        target["morph"] = morph

    _save(ctx, raw)
    return build_state(ctx)


def _clean_profile_name(value) -> str:
    return " ".join(str(value or "").split())[:40]


def apply_profile(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """use / new / duplicate / delete a profile, with the panel's layer rules."""
    raw = _raw_file(ctx)
    profiles = raw.setdefault("profiles", {})
    if not isinstance(profiles, dict):
        profiles = {}
        raw["profiles"] = profiles
    action = str(body.get("action") or "")
    name = _clean_profile_name(body.get("name"))
    if action != "delete" and name.lower() == "default":
        return 400, {"error": "'default' is the base layer and cannot be replaced"}

    if action == "use":
        target = name or "default"
        if target != "default" and target not in profiles:
            return 404, {"error": "no such profile"}
        raw["active_profile"] = target
    elif action in ("new", "duplicate"):
        if not name:
            return 400, {"error": "name required"}
        if name in profiles:
            return 409, {"error": "a profile with that name exists"}
        if action == "duplicate":
            source_name = _clean_profile_name(body.get("source")) or "default"
            if source_name != "default" and source_name not in profiles:
                return 404, {"error": "no such source profile"}
            source = profiles.get(source_name) if source_name != "default" else None
            if isinstance(source, dict):
                snapshot = json.loads(json.dumps(source))
            else:
                snapshot = _layer_snapshot(ctx)
        else:
            snapshot = _layer_snapshot(ctx)
        profiles[name] = snapshot
        if action == "new":
            raw["active_profile"] = name
    elif action == "delete":
        if not name:
            return 400, {"error": "name required"}
        if name not in profiles:
            return 404, {"error": "no such profile"}
        profiles.pop(name, None)
        if str(raw.get("active_profile") or "default") == name:
            raw["active_profile"] = "default"
        rules = [rule for rule in (raw.get("auto_profiles") or [])
                 if not (isinstance(rule, dict) and str(rule.get("profile") or "") == name)]
        raw["auto_profiles"] = rules
    else:
        return 400, {"error": "unknown action"}

    _save(ctx, raw)
    return 200, build_state(ctx)


def _layer_snapshot(ctx: "StudioContext") -> dict:
    """Every profile key from the layer that is playing, defaults filled."""
    raw = cs.load(ctx.settings_path)
    merged = dict(raw)
    name = cs.auto_profile_for(raw) or str(raw.get("active_profile") or "default")
    profile = (raw.get("profiles") or {}).get(name)
    if name != "default" and isinstance(profile, dict):
        merged.update(profile)
    return cs.snapshot(merged)


def apply_auto_rules(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    raw = _raw_file(ctx)
    rules_in = body.get("rules")
    if not isinstance(rules_in, list):
        return 400, {"error": "rules must be a list"}
    profiles = raw.get("profiles") if isinstance(raw.get("profiles"), dict) else {}
    clean = []
    for rule in rules_in[:24]:
        if not isinstance(rule, dict):
            continue
        start = str(rule.get("from") or "").strip()
        end = str(rule.get("to") or "").strip()
        profile = _clean_profile_name(rule.get("profile"))
        if not (_HHMM.match(start) and _HHMM.match(end) and profile):
            continue
        if profile != "default" and profile not in profiles:
            continue
        clean.append({"from": start, "to": end, "profile": profile})
    raw["auto_profiles"] = clean
    _save(ctx, raw)
    return 200, build_state(ctx)


def alerts_payload(ctx: "StudioContext") -> dict:
    """Effective alert settings, the kind labels and the tail of alerts.jsonl."""
    raw = cs.load(ctx.settings_path)
    profiles = raw.get("profiles") or {}
    _chosen, effective, _auto = _active_profiles(raw)
    state = dict(raw)
    if effective != "default" and isinstance(profiles.get(effective), dict):
        state.update(profiles[effective])
    cfg = dict(cs.DEFAULTS.get("alerts") or {})
    if isinstance(state.get("alerts"), dict):
        cfg.update(state["alerts"])
    kinds = cfg.get("kinds") if isinstance(cfg.get("kinds"), dict) else {}
    cfg["kinds"] = {name: bool(kinds.get(name, True)) for name, _label in ALERT_KINDS}
    recent = []
    try:
        import chirp as engine_mod
        lines = cs.tail_lines(Path(engine_mod.PLUGIN_DIR) / "alerts.jsonl", 120)
    except Exception:
        lines = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except Exception:
            continue
        if not isinstance(entry, dict):
            continue
        recent.append({
            "ts": str(entry.get("ts") or ""),
            "kind": str(entry.get("kind") or ""),
            "severity": str(entry.get("severity") or "info"),
            "message": str(entry.get("message") or ""),
            "detail": str(entry.get("detail") or ""),
        })
        if len(recent) >= 120:
            break
    return {
        "config": cfg,
        "kinds": [{"id": kind, "label": label} for kind, label in ALERT_KINDS],
        "recent": recent,
        "profile": effective,
    }


def apply_alerts(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Patch the active layer's alert settings."""
    raw = _raw_file(ctx)
    _apply_alerts(_layer(raw), raw, body)
    _save(ctx, raw)
    return 200, alerts_payload(ctx)


def test_alert(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Raise one real alert so the sound, log line and balloon are provable."""
    kind = str(body.get("kind") or "stall")
    if kind not in dict(ALERT_KINDS):
        return 400, {"error": "unknown alert kind"}
    ok = bool(ctx.engine.alert(kind, f"test alert from the Studio ({kind})"))
    return 200, {"ok": ok, "kind": kind}


def clear_alerts(ctx: "StudioContext") -> tuple[int, dict]:
    try:
        import chirp as engine_mod
        (Path(engine_mod.PLUGIN_DIR) / "alerts.jsonl").write_text("", encoding="utf-8")
    except Exception:
        return 500, {"error": "could not clear the alert log"}
    return 200, {"ok": True}


def _plugin_dir() -> Path:
    import chirp as engine_mod
    return Path(engine_mod.PLUGIN_DIR)


def settings_export(ctx: "StudioContext") -> tuple[bytes, str]:
    """A tagged settings export, safe to hand back to Import."""
    raw = _raw_file(ctx)
    blob = json.dumps(cs.wrap_export(raw), indent=2, ensure_ascii=False).encode("utf-8")
    name = f"chirp-settings-{time.strftime('%Y%m%d-%H%M')}.json"
    return blob, name


def import_settings(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Replace the whole settings file with a validated export."""
    data = body.get("data")
    if not isinstance(data, dict):
        return 400, {"error": "expected a chirp export object"}
    try:
        payload = cs.unwrap_export(data)
        payload = cs.normalize(payload)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    if not isinstance(payload, dict):
        return 400, {"error": "export has no settings object"}
    _save(ctx, payload)
    state = build_state(ctx)
    state["imported"] = True
    return 200, state


def diagnostics(ctx: "StudioContext", as_zip: bool) -> tuple[bytes, str, str]:
    """The same support bundle the panel and CLI write, as a download."""
    import chirp_diag
    plugin = _plugin_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if as_zip:
        import tempfile
        with tempfile.TemporaryDirectory(prefix="chirp-diag-") as tmp:
            target = Path(tmp) / f"chirp-diagnostics-{stamp}.zip"
            chirp_diag.write_zip(target, ctx.engine, plugin, ctx.settings_path, ctx.version)
            return target.read_bytes(), target.name, "application/zip"
    text = chirp_diag.build_text(ctx.engine, plugin, ctx.settings_path, ctx.version)
    return (text + "\n").encode("utf-8"), f"chirp-diagnostics-{stamp}.txt", "text/plain; charset=utf-8"


def _save_download(ctx: "StudioContext", blob: bytes, name: str) -> tuple[int, dict]:
    """Write a generated file where the user will find it, without a browser download.

    pywebview's WebView2 cancels downloads unless a handler is set, so the Studio
    saves beside Downloads (falling back to the settings folder) and reports the path.
    """
    for folder in (Path.home() / "Downloads", ctx.settings_path.parent):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / name
            target.write_bytes(blob)
            return 200, {"path": str(target)}
        except OSError:
            continue
    return 500, {"error": "could not save the file"}


def save_diagnostics(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    kind = str(body.get("kind") or "zip")
    blob, name, _content_type = diagnostics(ctx, kind == "zip")
    return _save_download(ctx, blob, name)


def save_settings_export(ctx: "StudioContext") -> tuple[int, dict]:
    blob, name = settings_export(ctx)
    return _save_download(ctx, blob, name)


def open_folder(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Reveal one of the known folders in the desktop file manager."""
    which = str(body.get("which") or "")
    targets = {
        "settings": ctx.settings_path.parent,
        "plugin": _plugin_dir(),
        "custom": _pack_folder(ctx) / "custom",
        "packs": Path(ctx.user_packs_dir()) if ctx.user_packs_dir() else Path(),
    }
    target = targets.get(which)
    if target is None:
        return 400, {"error": "unknown folder"}
    if which == "custom":
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    if not Path(target).exists():
        return 404, {"error": "that folder does not exist yet"}
    try:
        import subprocess
        import sys
        if sys.platform.startswith("win"):
            import os
            os.startfile(str(target))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
    except Exception:
        return 500, {"error": "could not open the folder"}
    return 200, {"opened": str(target)}


def _custom_names(ctx: "StudioContext") -> list[str]:
    folder = _pack_folder(ctx)
    try:
        _names, rows = _pack_snapshot(ctx)
    except Exception:
        rows = {}
    meta = rows.get(folder.name) or {}
    if meta:
        return list(meta.get("custom") or [])
    return [path.name for path in _custom_wavs(folder)]


def _clean_event(binding: dict, custom: set[str], engine_mod) -> dict | None:
    """One validated event binding, or None when it could never fire correctly."""
    hook = str(binding.get("hook") or "")
    if hook not in engine_mod.CUSTOM_HOOKS:
        return None
    field = str(binding.get("field") or "")
    if field and field not in engine_mod.EVENT_FIELDS:
        field = ""
    regex = str(binding.get("regex") or "").strip()[:200]
    if regex:
        try:
            re.compile(regex)
        except re.error:
            return None
    sound = str(binding.get("sound") or "tool_generic")
    if sound not in VALID_SOUNDS and sound not in custom:
        sound = "tool_generic"
    out = {
        "hook": hook,
        "field": field,
        "regex": regex,
        "sound": sound,
        "cooldown_ms": int(_clamp(binding.get("cooldown_ms", 0), 0, 60000)),
        "enabled": bool(binding.get("enabled", True)),
    }
    label = " ".join(str(binding.get("label") or "").split())[:40]
    detail = " ".join(str(binding.get("detail") or "").split())[:60]
    if label:
        out["label"] = label
    if detail:
        out["detail"] = detail
    return out


def events_payload(ctx: "StudioContext") -> dict:
    """The bindings, the WHEN presets, and the tail of the live monitor."""
    import chirp as engine_mod
    raw = _raw_file(ctx)
    custom = set(_custom_names(ctx))
    bindings = []
    for row in (raw.get("events") or [])[:64]:
        if isinstance(row, dict):
            clean = _clean_event(row, custom, engine_mod)
            if clean:
                bindings.append(clean)
    monitor = []
    try:
        log = Path(engine_mod.PLUGIN_DIR) / "events.jsonl"
        lines = cs.tail_lines(log, 120)
    except Exception:
        lines = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except Exception:
            continue
        if not isinstance(entry, dict):
            continue
        fields = entry.get("fields") if isinstance(entry.get("fields"), dict) else {}
        monitor.append({
            "ts": str(entry.get("ts") or ""),
            "hook": str(entry.get("hook") or ""),
            "fields": {str(key): str(value) for key, value in fields.items()},
        })
        if len(monitor) >= 120:
            break
    return {
        "bindings": bindings,
        "presets": [{"label": label, "hook": hook, "field": field,
                     "hint": hint, "default": default}
                    for label, hook, field, hint, default in engine_mod.EVENT_PRESETS],
        "hooks": list(engine_mod.CUSTOM_HOOKS),
        "fields": list(engine_mod.EVENT_FIELDS),
        "labels": {hook: label for label, hook, *_rest in engine_mod.EVENT_PRESETS},
        "sounds": list(VALID_SOUNDS),
        "custom": sorted(custom, key=str.lower),
        "monitor": bool(raw.get("monitor", True)),
        "recent": monitor,
    }


def apply_events(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Replace the binding list with a validated one (the page sends the whole list)."""
    import chirp as engine_mod
    bindings_in = body.get("bindings")
    if not isinstance(bindings_in, list):
        return 400, {"error": "bindings must be a list"}
    custom = set(_custom_names(ctx))
    raw = _raw_file(ctx)
    clean = []
    for row in bindings_in[:64]:
        if isinstance(row, dict):
            binding = _clean_event(row, custom, engine_mod)
            if binding:
                clean.append(binding)
    raw["events"] = clean
    _save(ctx, raw)
    return 200, events_payload(ctx)


def clear_event_monitor(ctx: "StudioContext") -> tuple[int, dict]:
    """Empty events.jsonl so the monitor starts fresh."""
    try:
        import chirp as engine_mod
        log = Path(engine_mod.PLUGIN_DIR) / "events.jsonl"
        log.write_text("", encoding="utf-8")
    except Exception:
        return 500, {"error": "could not clear the monitor"}
    return 200, {"ok": True}


def apply_sound_file(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Store an uploaded WAV in the active pack's custom folder and, when a cue is named, assign it."""
    sound = str(body.get("sound") or "")
    if sound and sound not in VALID_SOUNDS:
        return 400, {"error": "unknown sound"}
    data = body.get("data")
    if not isinstance(data, str) or not data:
        return 400, {"error": "no file data"}
    try:
        blob = base64.b64decode(data.split(",", 1)[-1], validate=True)
    except Exception:
        return 400, {"error": "file data is not valid base64"}
    if len(blob) < 44 or len(blob) > MAX_WAV_BYTES:
        return 400, {"error": f"WAV must be under {MAX_WAV_BYTES // (1024 * 1024)} MB"}
    if blob[:4] != b"RIFF" or blob[8:12] != b"WAVE":
        return 400, {"error": "not a RIFF/WAVE file"}
    try:
        import io
        import wave
        with wave.open(io.BytesIO(blob), "rb") as reader:
            if reader.getnframes() <= 0 or reader.getframerate() <= 0:
                raise ValueError("empty wav")
    except Exception:
        return 400, {"error": "the file is not a readable WAV"}
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(body.get("filename") or f"{sound}.wav")).strip(".-")
    if not name.lower().endswith(".wav"):
        name += ".wav"
    if len(name) > 80:
        name = name[-80:]
    folder = Path(ctx.engine._pack_dir()) / "custom"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(blob)
    except OSError as exc:
        import logging
        logging.getLogger("chirp.studio").warning("sound write failed: %s", exc)
        return 500, {"error": "could not write the file; see the Studio log"}
    _invalidate_packs(ctx)
    raw = _raw_file(ctx)
    if sound:
        _layer(raw).setdefault("assign", {})[sound] = name
        _save(ctx, raw)
    state = build_state(ctx)
    if sound:
        state["assigned"] = {sound: name}
    state["added"] = name
    return 200, state


def _sound_name(body: dict) -> str:
    """A bare WAV file name from a request body, or "" when it is not acceptable."""
    name = str(body.get("name") or "").strip().replace("\\", "/")
    if name.startswith("custom/"):
        name = name[7:]
    if not name or "/" in name or name in (".", "..") or len(name) > 120:
        return ""
    return name


def apply_sound_assign(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Point one cue at a custom or pack WAV; an empty file clears the assignment."""
    sound = str(body.get("sound") or "")
    if sound not in VALID_SOUNDS:
        return 400, {"error": "unknown sound"}
    file = str(body.get("file") or "").strip()
    stored = ""
    if file:
        name = _sound_name({"name": file})
        if not name:
            return 400, {"error": "bad file name"}
        folder = _pack_folder(ctx)
        if (folder / "custom" / name).is_file():
            stored = f"custom/{name}"
        elif (folder / name).is_file():
            stored = name
        else:
            return 404, {"error": "no such sound file"}
    raw = _raw_file(ctx)
    layer = _layer(raw)
    assign = layer.get("assign") if isinstance(layer.get("assign"), dict) else {}
    if stored:
        assign[sound] = stored
        layer["assign"] = assign
    else:
        assign.pop(sound, None)
        if assign:
            layer["assign"] = assign
        else:
            layer.pop("assign", None)
    _save(ctx, raw)
    return 200, build_state(ctx)


def apply_sound_delete(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Move one custom WAV to the plugin's trash and drop assignments that named it."""
    name = _sound_name(body)
    if not name:
        return 400, {"error": "bad file name"}
    folder = _pack_folder(ctx)
    source = folder / "custom" / name
    if not source.is_file():
        return 404, {"error": "no such custom sound"}
    try:
        import chirp as engine_mod
        trash = Path(engine_mod.PLUGIN_DIR) / "trash"
    except Exception:
        trash = folder / "custom" / ".trash"
    try:
        trash.mkdir(parents=True, exist_ok=True)
        target = trash / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"
        shutil.move(str(source), str(target))
        _invalidate_packs(ctx)
    except OSError as exc:
        import logging
        logging.getLogger("chirp.studio").warning("sound delete failed: %s", exc)
        return 500, {"error": "could not remove the file; see the Studio log"}
    raw = _raw_file(ctx)
    layer = _layer(raw)
    assign = layer.get("assign")
    if isinstance(assign, dict):
        for cue in [key for key, value in assign.items()
                    if str(value) in (name, f"custom/{name}")]:
            assign.pop(cue, None)
        if assign:
            layer["assign"] = assign
        else:
            layer.pop("assign", None)
        _save(ctx, raw)
    state = build_state(ctx)
    state["deleted"] = name
    return 200, state


def audition_sound(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Play one custom WAV through the engine without leaving a setting behind.

    The engine resolves an audition through the assign map, so the map is set,
    the cue played synchronously, then restored under the same settings lock.
    """
    name = _sound_name(body)
    if not name:
        return 400, {"error": "bad file name"}
    if not (_pack_folder(ctx) / "custom" / name).is_file():
        return 404, {"error": "no such custom sound"}
    with cs.locked(ctx.settings_path):
        raw = _raw_file(ctx)
        layer = _layer(raw)
        assign = layer.get("assign") if isinstance(layer.get("assign"), dict) else {}
        previous = assign.get("__audition__")
        assign["__audition__"] = f"custom/{name}"
        layer["assign"] = assign
        _save(ctx, raw)
        try:
            ok = bool(ctx.engine.play("__audition__", force=True, event="studio_audition"))
        finally:
            raw = _raw_file(ctx)
            layer = _layer(raw)
            assign = layer.get("assign") if isinstance(layer.get("assign"), dict) else {}
            if previous is None:
                assign.pop("__audition__", None)
            else:
                assign["__audition__"] = previous
            if assign:
                layer["assign"] = assign
            else:
                layer.pop("assign", None)
            _save(ctx, raw)
    return 200, {"ok": ok}


def delete_pack(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Remove one installed user pack; never the shipped default or the active set."""
    name = str(body.get("name") or "")
    if not name:
        return 400, {"error": "name required"}
    if name.casefold() == "default":
        return 400, {"error": "the default pack is the base library"}
    raw = _raw_file(ctx)
    if str(raw.get("pack") or "default") == name:
        return 409, {"error": "switch to another set before deleting this one"}
    for profile_name, profile in (raw.get("profiles") or {}).items():
        if isinstance(profile, dict) and str(profile.get("pack") or "") == name:
            return 409, {"error": f"profile '{profile_name}' uses this set; switch that profile first"}
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
        return 400, {"error": "bad pack name"}
    root = ctx.user_packs_dir()
    if not root:
        return 404, {"error": "no such installed pack"}
    base = Path(root).resolve()
    target = (base / name).resolve()
    # containment: a name with separators must never reach a sibling or an ancestor
    if target.parent != base:
        return 400, {"error": "bad pack name"}
    with ctx.pack_lock:
        if not target.is_dir():
            return 404, {"error": "no such installed pack"}
        try:
            shutil.rmtree(target)
        except OSError:
            _invalidate_packs(ctx)  # a half-removed folder must not linger in the listing
            return 500, {"error": "could not delete the pack; see the Studio log"}
    _invalidate_packs(ctx)
    rotation = raw.get("pack_rotation")
    if isinstance(rotation, dict) and name in (rotation.get("packs") or []):
        rotation["packs"] = [item for item in rotation["packs"] if item != name]
        _save(ctx, raw)
    return 200, build_state(ctx)


def load_index(ctx: "StudioContext", url: str = "") -> dict:
    """Fetch and cache the pack index; annotate which packs are installed."""
    import chirp_packs
    url = str(url or "").strip() or chirp_packs.DEFAULT_INDEX_URL
    if url.lower().startswith("file://"):
        # a UNC target (file:////host/share) would make Windows authenticate to a remote host;
        # a plain local file:// index is the documented way to use a library kept on disk
        path = urllib.parse.urlparse(url).path
        if path.startswith("//") or path.startswith("\\\\"):
            raise ValueError("file:// indexes cannot point at a network share")
    with ctx.lock:
        cached = ctx.index
    index = None
    if cached and cached.get("url") == url and time.monotonic() - cached.get("at", 0) < 300:
        index = cached.get("index")
    if not isinstance(index, dict):
        index = chirp_packs.fetch_index(url)
        with ctx.lock:
            ctx.index = {"url": url, "at": time.monotonic(), "index": index}
    installed = set(ctx.list_packs())
    packs = [dict(entry, installed=entry["id"] in installed) for entry in index["packs"]]
    return {"url": url, "base_url": index["base_url"], "packs": packs}


def start_install(ctx: "StudioContext", body: dict) -> tuple[int, dict]:
    """Kick off a background pack install and return its job record."""
    import chirp_packs
    pack_id = str(body.get("id") or "")
    if not pack_id:
        return 400, {"error": "id required"}
    try:
        index = load_index(ctx, body.get("url"))
    except Exception as exc:
        return 502, {"error": str(exc)}
    entry = next((item for item in index["packs"] if item["id"] == pack_id), None)
    if entry is None:
        return 404, {"error": "pack not in the index"}
    root = ctx.user_packs_dir()
    if not root:
        return 503, {"error": "no user pack folder configured"}
    replace = bool(body.get("replace"))

    job_id = secrets.token_hex(4)
    job = {"id": job_id, "pack": pack_id, "state": "running", "pct": 0, "message": "starting"}
    with ctx.lock:
        ctx.jobs[job_id] = job
        while len(ctx.jobs) > 20:
            ctx.jobs.pop(next(iter(ctx.jobs)))

    def report(done: int, total: int) -> None:
        job["pct"] = int(100 * done / total) if total else 0
        job["message"] = (f"{done // 1024} KB" + (f" / {total // 1024} KB" if total else ""))

    def run() -> None:
        try:
            with ctx.pack_lock:
                folder = chirp_packs.install(entry, index["base_url"], Path(root),
                                             progress=report, replace=replace)
        except Exception as exc:
            _invalidate_packs(ctx)  # a half-written folder must not linger in the listing
            job.update(state="failed", message=str(exc))
            return
        # invalidate before the job reads "done": anyone who polls the job to completion and
        # then asks for state must get the new listing, not the pre-install cache
        _invalidate_packs(ctx)
        job.update(state="done", pct=100, message="installed", folder=str(folder))

    threading.Thread(target=run, daemon=True, name=f"chirp-pack-{pack_id}").start()
    return 200, {"job": dict(job)}


class StudioContext:
    def __init__(self, engine, settings_path: Path, html_path: Path, version: str,
                 list_packs=None, user_packs_dir=None, packs_roots=None):
        self.engine = engine
        self.settings_path = Path(settings_path)
        self.html_path = Path(html_path)
        self.version = version
        self.list_packs = list_packs or _default_packs
        self.user_packs_dir = user_packs_dir or _default_user_packs_dir
        self.packs_roots = packs_roots or _default_packs_roots
        self.token = secrets.token_urlsafe(18)
        self.lock = threading.Lock()
        self.pack_lock = threading.RLock()
        self.pack_cache_lock = threading.Lock()
        self.pack_cache: dict | None = None
        self.jobs: dict[str, dict] = {}
        self.index: dict | None = None


class _Handler(BaseHTTPRequestHandler):
    ctx: StudioContext

    def log_message(self, *_args):  # keep the console quiet
        return

    def _send(self, code: int, payload, content_type="application/json", headers=None):
        data = payload if isinstance(payload, bytes) else json.dumps(
            payload, allow_nan=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        # The token travels in the query string, so no referrer may carry it,
        # and the page may never frame or be framed.
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'self' 'unsafe-inline'; "
                         "script-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         "connect-src 'self'; font-src 'self'; base-uri 'none'; "
                         "form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def _local_request(self) -> bool:
        """Refuse DNS-rebinding and cross-origin requests before any handler runs."""
        host = str(self.headers.get("Host") or "").strip().lower()
        if host:
            try:
                name = urllib.parse.urlsplit("//" + host).hostname or ""
            except ValueError:
                return False
            if name not in {"127.0.0.1", "localhost", "::1"}:
                return False
        origin = str(self.headers.get("Origin") or "").strip().lower()
        if origin:
            port = self.server.server_address[1]
            if origin not in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}:
                return False
        return True

    def _authorized(self, token: str) -> bool:
        # compare bytes: compare_digest raises TypeError on a non-ASCII str, which used to
        # drop the connection with no response instead of answering 403
        try:
            given = str(token or "").encode("utf-8")
        except Exception:
            return False
        return bool(given) and secrets.compare_digest(given, self.ctx.token.encode("utf-8"))

    def _run(self, fn, *args):
        """Run a settings handler; any failure is a JSON 500, never a dropped connection."""
        try:
            return fn(*args)
        except SettingsUnreadable as exc:
            return 500, {"error": str(exc)}
        except Exception as exc:  # a wrong-shaped key must not kill the page
            return 500, {"error": f"state could not be built: {type(exc).__name__}"}

    def do_GET(self):
        if not self._local_request():
            self._send(403, {"error": "cross-origin request refused"})
            return
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path in ("/", "/index.html"):
            try:
                html = self.ctx.html_path.read_text(encoding="utf-8")
            except OSError as exc:
                self._send(500, f"studio.html missing: {exc}".encode("utf-8"), "text/plain")
                return
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if parsed.path == "/api/state":
            if not self._authorized((query.get("token") or [""])[0]):
                self._send(403, {"error": "bad token"})
                return
            code, payload = self._run(lambda: (200, build_state(self.ctx)))
            self._send(code, payload)
            return
        if parsed.path == "/api/settings/export":
            if not self._authorized((query.get("token") or [""])[0]):
                self._send(403, {"error": "bad token"})
                return
            try:
                blob, name = settings_export(self.ctx)
            except Exception as exc:
                self._send(500, {"error": f"export failed: {type(exc).__name__}"})
                return
            self._send(200, blob, "application/json",
                       {"Content-Disposition": f'attachment; filename="{name}"'})
            return
        if parsed.path == "/api/diagnostics":
            if not self._authorized((query.get("token") or [""])[0]):
                self._send(403, {"error": "bad token"})
                return
            as_zip = (query.get("zip") or [""])[0] in ("1", "true", "yes")
            try:
                blob, name, kind = diagnostics(self.ctx, as_zip)
            except Exception as exc:
                self._send(500, {"error": f"diagnostics failed: {type(exc).__name__}"})
                return
            self._send(200, blob, kind,
                       {"Content-Disposition": f'attachment; filename="{name}"'})
            return
        if parsed.path == "/api/alerts":
            if not self._authorized((query.get("token") or [""])[0]):
                self._send(403, {"error": "bad token"})
                return
            code, payload = self._run(lambda: (200, alerts_payload(self.ctx)))
            self._send(code, payload)
            return
        if parsed.path == "/api/events":
            if not self._authorized((query.get("token") or [""])[0]):
                self._send(403, {"error": "bad token"})
                return
            code, payload = self._run(lambda: (200, events_payload(self.ctx)))
            self._send(code, payload)
            return
        if parsed.path == "/api/pack/index":
            if not self._authorized((query.get("token") or [""])[0]):
                self._send(403, {"error": "bad token"})
                return
            try:
                self._send(200, load_index(self.ctx, (query.get("url") or [""])[0]))
            except Exception as exc:
                self._send(502, {"error": str(exc)})
            return
        if parsed.path == "/api/pack/job":
            if not self._authorized((query.get("token") or [""])[0]):
                self._send(403, {"error": "bad token"})
                return
            job = self.ctx.jobs.get((query.get("id") or [""])[0])
            if job is None:
                self._send(404, {"error": "no such job"})
                return
            self._send(200, dict(job))
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._local_request():
            self._send(403, {"error": "cross-origin request refused"})
            return
        parsed = urllib.parse.urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self._send(400, {"error": "bad length"})
            return
        if length < 0 or length > MAX_BODY:
            self._send(413, {"error": f"body must be under {MAX_BODY // (1024 * 1024)} MB"})
            return
        # without a deadline one client pins a handler thread forever. A valid
        # header token is checked before the body is read, so the page never
        # waits on a body for an unauthenticated caller.
        header_token = str(self.headers.get("X-Chirp-Token") or "")
        if header_token and not self._authorized(header_token):
            self._send(403, {"error": "bad token"})
            return
        self.connection.settimeout(BODY_TIMEOUT)
        try:
            raw = self.rfile.read(length) if length else b"{}"
        except (TimeoutError, OSError):
            self._send(408, {"error": "body read timed out"})
            return
        try:
            body = json.loads(raw or b"{}")
        except Exception:
            self._send(400, {"error": "bad json"})
            return
        if not isinstance(body, dict):
            self._send(400, {"error": "body must be a JSON object"})
            return
        if not self._authorized(body.get("token", "") or header_token):
            self._send(403, {"error": "bad token"})
            return
        if parsed.path == "/api/settings":
            code, payload = self._run(_locked, self.ctx, lambda: (200, apply_settings(self.ctx, body)))
            self._send(code, payload)
            return
        if parsed.path == "/api/profile":
            code, payload = self._run(_locked, self.ctx, lambda: apply_profile(self.ctx, body))
            self._send(code, payload)
            return
        if parsed.path == "/api/auto_profile":
            code, payload = self._run(_locked, self.ctx, lambda: apply_auto_rules(self.ctx, body))
            self._send(code, payload)
            return
        if parsed.path == "/api/pack/install":
            code, payload = self._run(start_install, self.ctx, body)
            self._send(code, payload)
            return
        if parsed.path == "/api/pack/delete":
            code, payload = self._run(delete_pack, self.ctx, body)
            self._send(code, payload)
            return
        if parsed.path == "/api/settings/export/save":
            code, payload = self._run(save_settings_export, self.ctx)
            self._send(code, payload)
            return
        if parsed.path == "/api/diagnostics/save":
            code, payload = self._run(save_diagnostics, self.ctx, body)
            self._send(code, payload)
            return
        if parsed.path == "/api/settings/import":
            code, payload = self._run(_locked, self.ctx, lambda: import_settings(self.ctx, body))
            self._send(code, payload)
            return
        if parsed.path == "/api/open":
            code, payload = self._run(open_folder, self.ctx, body)
            self._send(code, payload)
            return
        if parsed.path == "/api/alerts":
            code, payload = self._run(_locked, self.ctx, lambda: apply_alerts(self.ctx, body))
            self._send(code, payload)
            return
        if parsed.path == "/api/alerts/test":
            code, payload = self._run(test_alert, self.ctx, body)
            self._send(code, payload)
            return
        if parsed.path == "/api/alerts/clear":
            code, payload = self._run(clear_alerts, self.ctx)
            self._send(code, payload)
            return
        if parsed.path == "/api/events":
            code, payload = self._run(_locked, self.ctx, lambda: apply_events(self.ctx, body))
            self._send(code, payload)
            return
        if parsed.path == "/api/events/clear":
            code, payload = self._run(clear_event_monitor, self.ctx)
            self._send(code, payload)
            return
        if parsed.path == "/api/sound/file":
            code, payload = self._run(_locked, self.ctx, lambda: apply_sound_file(self.ctx, body))
            self._send(code, payload)
            return
        if parsed.path == "/api/sound/assign":
            code, payload = self._run(_locked, self.ctx, lambda: apply_sound_assign(self.ctx, body))
            self._send(code, payload)
            return
        if parsed.path == "/api/sound/delete":
            code, payload = self._run(_locked, self.ctx, lambda: apply_sound_delete(self.ctx, body))
            self._send(code, payload)
            return
        if parsed.path == "/api/sound/audition":
            code, payload = self._run(audition_sound, self.ctx, body)
            self._send(code, payload)
            return
        if parsed.path == "/api/play":
            sound = str(body.get("sound") or "")
            if sound not in VALID_SOUNDS:
                self._send(400, {"error": "unknown sound"})
                return
            ok = bool(self.ctx.engine.play(sound, force=True, event="studio"))
            self._send(200, {"ok": ok})
            return
        self._send(404, {"error": "not found"})


def make_server(ctx: StudioContext, port: int = 0) -> ThreadingHTTPServer:
    handler = type("StudioHandler", (_Handler,), {"ctx": ctx})
    server = ThreadingHTTPServer(("127.0.0.1", int(port)), handler)
    server.daemon_threads = True
    return server


def serve(ctx: StudioContext, port: int = 0, open_browser: bool = True) -> None:
    server = make_server(ctx, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/?token={ctx.token}"
    print(f"chirp studio: {url}")
    if open_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
