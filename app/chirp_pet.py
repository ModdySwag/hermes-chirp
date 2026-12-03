"""Control the Hermes pet that carries chirp's bird: size presets, show/hide.

The pet itself is a Hermes feature (display.pet in config.yaml); this module is
the one place chirp reads and changes it, so the tray, panel, CLI and /chirp all
agree. Writes go through the `hermes pets` CLI (ruamel-backed, comments kept).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE.parent
PROFILE_HOME = PLUGIN_DIR.parents[1]
CREATE_NO_WINDOW = 0x08000000

PRESETS: dict[str, float] = {"tiny": 0.15, "small": 0.22, "medium": 0.33,
                             "large": 0.50, "xl": 0.80}
DEFAULT_SIZE = 0.33


def resolve_size(value) -> tuple[float | None, str | None]:
    """A preset name or a 0.1-3.0 number → (scale, error)."""
    text = str(value or "").strip().lower()
    if text in PRESETS:
        return PRESETS[text], None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None, f"unknown size '{value}' — use tiny, small, medium, large, xl or 0.1-3.0"
    if not 0.1 <= number <= 3.0:
        return None, "size must be between 0.1 and 3.0"
    return round(number, 2), None


def hermes_exe() -> str | None:
    found = shutil.which("hermes")
    if found:
        return found
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    candidates = []
    candidates += sorted((local / "hermes" / "installs").glob("*/venv/Scripts/hermes.exe"))
    candidates += sorted((local / "hermes").glob("*/venv/Scripts/hermes.exe"))
    candidates.append(local / "hermes" / "hermes-agent" / "venv" / "Scripts" / "hermes.exe")
    return str(candidates[0]) if candidates else None


def _run(args: list[str], timeout: int = 30) -> tuple[bool, str]:
    exe = hermes_exe()
    if not exe:
        return False, "hermes CLI not found"
    env = os.environ.copy()
    env["HERMES_HOME"] = str(PROFILE_HOME)
    try:
        proc = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout,
                              env=env,
                              creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
    except Exception as exc:
        return False, str(exc)
    output = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0:
        return False, output or f"hermes exited {proc.returncode}"
    return True, output


def set_size(value) -> tuple[bool, str]:
    scale, error = resolve_size(value)
    if error:
        return False, error
    ok, output = _run(["pets", "scale", f"{scale:g}"])
    return ok, output or f"{scale:g}"


def show() -> tuple[bool, str]:
    return _run(["pets", "select", "chirp"])


def hide() -> tuple[bool, str]:
    return _run(["pets", "off"])


def _pet_config() -> dict:
    """Read display.pet from config.yaml without a subprocess (best effort)."""
    path = PROFILE_HOME / "config.yaml"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    values: dict[str, str] = {}
    in_display = False
    in_pet = False
    pet_indent = 0
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            in_display = stripped.startswith("display:")
            in_pet = False
            continue
        if in_display and stripped.startswith("pet:") and not in_pet:
            in_pet = True
            pet_indent = indent
            continue
        if in_pet:
            if indent <= pet_indent:
                in_pet = False
                continue
            if ":" in stripped:
                key, value = stripped.split(":", 1)
                values[key.strip()] = value.strip()
    return values


def state() -> dict:
    cfg = _pet_config()
    try:
        scale = float(cfg.get("scale", DEFAULT_SIZE))
    except (TypeError, ValueError):
        scale = DEFAULT_SIZE
    enabled = str(cfg.get("enabled", "")).strip().lower() in {"true", "yes", "1", "on"}
    return {"scale": scale, "enabled": enabled, "preset": _preset_for(scale)}


def _preset_for(scale: float | None) -> str:
    if scale is None:
        return ""
    return min(PRESETS, key=lambda name: abs(PRESETS[name] - scale))


def current() -> float | None:
    return state().get("scale")
