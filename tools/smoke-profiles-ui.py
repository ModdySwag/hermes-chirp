"""Smoke the panel's base/overlay profile model end to end (offscreen Tk).

Checks: clean base survives switching, edits while a profile is active land in that
profile, switching back restores the base, active-profile deletion falls back to
default, and a legacy `_base` file is migrated without the profile leaking into base.

    app/.venv/Scripts/python.exe tools/smoke-profiles-ui.py
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "app"
for entry in (str(REPO_ROOT), str(APP_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)


def write_settings(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def read_settings(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def make_panel(settings_path: Path):
    import tkinter as tk
    import chirp_panel

    root = tk.Tk()
    root.withdraw()
    panel = chirp_panel.Panel(root)
    return root, panel


def check(label: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise SystemExit(f"FAIL: {label} {detail}")
    print(f"  ok  {label}")


def main() -> int:
    tmp = tempfile.TemporaryDirectory(prefix="chirp-profiles-smoke-")
    base_dir = Path(tmp.name)
    home = base_dir / "home"
    home.mkdir()
    os.environ["HERMES_HOME"] = str(home)
    settings_path = base_dir / "settings.json"
    os.environ["CHIRP_SETTINGS"] = str(settings_path)

    night = {
        "volume": 0.25, "enabled": True, "tool_sounds": False,
        "morph": {"pitch": -2, "tape": 1.0, "crush": 16, "echo": 0.25, "wobble": 0.15, "humanise": 0},
        "per_sound": {}, "assign": {}, "quiet_hours": {"from": "", "to": ""},
        "surface_volume": {}, "surfaces": ["cli", "tui"], "pack": "default",
        "session_sounds": True, "turn_sounds": True, "model_sounds": True,
        "ui_sounds": True, "min_gap_ms": 90, "per_sound_morph": {},
    }
    write_settings(settings_path, {
        "volume": 0.6, "active_profile": "default", "profiles": {"night": night},
        "ui_mode": "advanced",
    })

    print("scenario 1: switch to a profile and back")
    root, panel = make_panel(settings_path)
    check("base starts at 60%", abs(panel.v_volume.get() - 60) < 0.01, str(panel.v_volume.get()))
    panel.v_profile.set("night")
    panel._load_selected_profile()
    check("working view shows night 25%", abs(panel.v_volume.get() - 25) < 0.01, str(panel.v_volume.get()))
    check("engine plays 25%", abs(panel.engine._volume() - 0.25) < 0.001, str(panel.engine._volume()))
    stored = read_settings(settings_path)
    check("disk base stays 60%", abs(float(stored["volume"]) - 0.6) < 1e-9, str(stored["volume"]))
    panel.v_profile.set("default")
    panel._load_selected_profile()
    check("back to default 60%", abs(panel.v_volume.get() - 60) < 0.01, str(panel.v_volume.get()))
    check("engine plays 60%", abs(panel.engine._volume() - 0.6) < 0.001, str(panel.engine._volume()))

    print("scenario 2: edit while a profile is active")
    panel.v_profile.set("night")
    panel._load_selected_profile()
    panel.v_volume.set(70)
    panel._slider_volume()
    panel._flush_save()
    stored = read_settings(settings_path)
    check("night profile holds 70%", abs(float(stored["profiles"]["night"]["volume"]) - 0.7) < 1e-9,
          str(stored["profiles"]["night"]["volume"]))
    check("base still 60%", abs(float(stored["volume"]) - 0.6) < 1e-9, str(stored["volume"]))
    check("engine follows profile 70%", abs(panel.engine._volume() - 0.7) < 0.001,
          str(panel.engine._volume()))

    print("scenario 3: save-as then delete the active profile")
    panel.v_profile.set("default")
    panel._load_selected_profile()
    panel.settings.setdefault("profiles", {})["day-copy"] = {
        key: copy.deepcopy(panel.settings.get(key)) for key in
        ("enabled", "volume", "min_gap_ms", "surfaces", "pack", "session_sounds",
         "turn_sounds", "tool_sounds", "model_sounds", "ui_sounds", "per_sound",
         "morph", "per_sound_morph", "assign", "quiet_hours", "surface_volume")}
    panel.settings["active_profile"] = "day-copy"
    panel._flush_save()
    panel._apply_to_ui()
    check("day-copy active", panel.settings.get("active_profile") == "day-copy",
          str(panel.settings.get("active_profile")))
    panel.v_profile.set("day-copy")
    panel.base.get("profiles", {}).pop("day-copy", None)
    panel.base["active_profile"] = "default"
    from chirp_settings import save as cs_save  # noqa: E402
    cs_save(settings_path, panel.base)
    panel._apply_to_ui()
    check("deleted active profile falls back to default",
          panel.settings.get("active_profile") == "default",
          str(panel.settings.get("active_profile")))
    check("default still 60%", abs(panel.v_volume.get() - 60) < 0.01, str(panel.v_volume.get()))
    root.destroy()

    print("scenario 4: legacy _base migration")
    legacy = {
        "volume": 0.25,  # polluted top level (a profile leaked into base)
        "active_profile": "night",
        "profiles": {"night": night},
        "_base": {**copy.deepcopy(night), "volume": 0.6},
    }
    write_settings(settings_path, legacy)
    root, panel = make_panel(settings_path)
    check("working view uses night 25%", abs(panel.v_volume.get() - 25) < 0.01, str(panel.v_volume.get()))
    panel.v_profile.set("default")
    panel._load_selected_profile()
    check("migrated base is 60%", abs(panel.v_volume.get() - 60) < 0.01, str(panel.v_volume.get()))
    stored = read_settings(settings_path)
    check("_base removed from disk", "_base" not in stored)
    check("disk base 60%", abs(float(stored["volume"]) - 0.6) < 1e-9, str(stored["volume"]))
    root.destroy()

    print("PASS: base/overlay profile model behaves")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
