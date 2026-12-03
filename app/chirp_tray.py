"""chirp tray — a menubar icon for the Hermes sound layer.

Everything common lives here: on/off, profile, sound set, volume, test cues,
silence windows, alerts, sound types, surfaces, and an Advanced submenu for
gaps, per-cue mutes, per-surface levels, morph presets, autostart and tools.
The control panel is one click away for deep configuration.

Runs on pythonw (no console). Single instance, guarded by a loopback socket.
Writes are layer-aware and always re-read settings.json first, so the tray can
never revert an edit made in the Studio, the panel or the CLI while it sat idle.
"""

from __future__ import annotations

import copy
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE.parent
sys.path.insert(0, str(PLUGIN_DIR))

import chirp as engine_mod  # noqa: E402
import chirp_pet  # noqa: E402
import chirp_settings as cs  # noqa: E402

try:
    import pystray
    from PIL import Image, ImageDraw
except Exception as exc:  # pragma: no cover - the tray is optional
    (PLUGIN_DIR / "tray.log").open("a", encoding="utf-8").write(f"imports failed: {exc}\n")
    raise SystemExit(1)

LOCK_PORT = 57321
LOG = PLUGIN_DIR / "tray.log"
TITLE = "chirp — Hermes sounds"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "ChirpTray"

#: Curated surface list for the toggle submenu (12 names, matching the Studio cap).
SURFACE_CHOICES = ("cli", "tui", "desktop", "telegram", "discord", "slack",
                   "whatsapp", "signal", "email", "matrix", "google_chat", "sms")
SURFACE_LABELS = {"cli": "cli (terminal)", "tui": "tui (full screen)",
                  "desktop": "desktop (app)", "google_chat": "google chat"}
VOLUME_STEPS = (0, 10, 25, 40, 50, 60, 75, 90, 100)
GAP_STEPS = (0, 50, 90, 150, 250, 500, 1000)
ALERT_CONTEXT_STEPS = (60, 70, 80, 85, 90, 95)
ALERT_STALL_STEPS = (2, 5, 10, 15, 30)
ALERT_REPEAT_STEPS = (5, 10, 15, 30, 60)
ALERT_KINDS = (("model_dropout", "model dropout"), ("context", "context"),
               ("stall", "stall"), ("intervention", "intervention"),
               ("turn_failed", "turn failed"))
SURFACE_LEVELS = (50, 75, 100, 125, 150)
SURFACE_LEVEL_SURFACES = ("cli", "tui", "desktop", "telegram", "discord")


def _log(message: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
        cs.rotate_log(LOG)
    except Exception:
        pass


def _plugin_version() -> str:
    try:
        text = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
        match = re.search(r"^version:\s*([^\s#]+)", text, re.MULTILINE)
        return match.group(1) if match else "?"
    except Exception:
        return "?"


class Ctx:
    def get_config(self, key, default=None):
        return default


class Tray:
    def __init__(self) -> None:
        self.path = Path(os.environ.get("CHIRP_SETTINGS") or (PLUGIN_DIR / "settings.json"))
        self._read_error = ""
        try:
            self.settings = cs.load(self.path)
        except cs.SettingsReadError as exc:
            self.settings = cs.with_defaults({})
            self._read_error = str(exc)
        self._sig = self._path_signature()
        self.engine = engine_mod.Chirp(Ctx())
        self._title_timer: threading.Timer | None = None
        self._tour_stop = threading.Event()
        self.icon = pystray.Icon("chirp", self._image(), TITLE, self._menu())

    # ------------------------------------------------------------------ assets

    def _image(self) -> "Image.Image":
        """The bird mark; falls back to the drawn glyph if the asset is missing."""
        try:
            return Image.open(HERE / "assets" / "chirp-64.png").convert("RGBA")
        except Exception:
            pass
        size = 64
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((2, 2, 61, 61), fill=(10, 20, 24, 255), outline=(47, 212, 200, 255), width=3)
        for i, height in enumerate((10, 22, 34, 22, 10)):
            x = 16 + i * 7
            draw.rounded_rectangle((x, 32 - height // 2, x + 4, 32 + height // 2),
                                   radius=2, fill=(47, 212, 200, 255))
        return img

    # --------------------------------------------------------------- settings

    def _path_signature(self):
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _reload(self) -> None:
        """Pick up edits made by the Studio, panel or CLI while the tray was idle."""
        self.settings = cs.load(self.path)
        self._sig = self._path_signature()

    def _effective(self, data: dict | None = None) -> dict:
        """The settings actually playing: the active (or clock-selected) profile wins."""
        data = data if isinstance(data, dict) else self.settings
        merged = dict(data)
        name = cs.auto_profile_for(data) or str(data.get("active_profile") or "default")
        profile = (data.get("profiles") or {}).get(name)
        if name != "default" and isinstance(profile, dict):
            for key in cs.PROFILE_KEYS:
                if key in profile:
                    merged[key] = copy.deepcopy(profile[key])
        return merged

    def _active_name(self, data: dict | None = None) -> str:
        data = data if isinstance(data, dict) else self.settings
        return cs.auto_profile_for(data) or str(data.get("active_profile") or "default")

    def _stamp_engine(self) -> None:
        self.engine._settings_at = -10.0
        self.engine._effective_at = -10.0

    def _write(self, key: str, value, *, global_key: bool = False) -> None:
        """Write one root key into the layer that is actually playing.

        The file is re-read first: writing our startup snapshot back would revert
        whatever the Studio, CLI or panel changed while this menu was open.
        """
        if getattr(self, "_read_error", ""):
            try:
                self._notify("settings file unreadable — change not saved", "chirp")
            except Exception:
                pass
            return
        with cs.locked(self.path):
            disk = cs.load(self.path)
            name = self._active_name(disk)
            if not global_key and key in cs.PROFILE_KEYS and name != "default":
                profiles = disk.setdefault("profiles", {})
                profile = profiles.get(name)
                if not isinstance(profile, dict):
                    profile = {}
                    profiles[name] = profile
                profile[key] = copy.deepcopy(value)
            else:
                disk[key] = copy.deepcopy(value)
            cs.save(self.path, disk)
        self.settings = disk
        self._sig = self._path_signature()
        self._stamp_engine()

    def _write_path(self, path: str, value, *, global_key: bool = False) -> None:
        """Write a dotted key (alerts.balloon, per_sound.boot.enabled) layer-aware."""
        root, dot, leaf = str(path).partition(".")
        if not dot:
            self._write(root, value, global_key=global_key)
            return
        view = self._effective().get(root)
        if not isinstance(view, dict):
            view = {}
        cs.set_path(view, leaf, value)
        self._write(root, view, global_key=global_key)

    def _flag(self, key: str, default: bool = True, *, global_key: bool = False) -> bool:
        value = self._effective().get(key, default)
        return bool(value)

    def _toggle_flag(self, key: str, default: bool = True, *, global_key: bool = False) -> None:
        self._write(key, not self._flag(key, default), global_key=global_key)

    def _toggle_path(self, path: str, default: bool = True, *, global_key: bool = False) -> None:
        current = cs.get_path(self._effective(), path, default)
        self._write_path(path, not bool(current), global_key=global_key)
        self.icon.update_menu()

    # ------------------------------------------------------------------- menu

    def _status_text(self, _item=None) -> str:
        eff = self._effective()
        state = "on" if eff.get("enabled", True) else "off"
        try:
            volume = int(round(float(eff.get("volume", 0.6)) * 100))
        except Exception:
            volume = 60
        try:
            pack = self.engine._pack_dir().name
        except Exception:
            pack = str(eff.get("pack") or "default")
        return f"chirp {_plugin_version()} · {state} · {volume}% · {pack} · {self._active_name()}"

    def _menu(self) -> "pystray.Menu":
        return pystray.Menu(
            pystray.MenuItem(self._status_text, None, enabled=False),
            pystray.MenuItem("Sounds enabled", self._toggle,
                             checked=lambda _i: bool(self._effective().get("enabled", True))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Profile", self._profile_menu()),
            pystray.MenuItem("Sound set", self._pack_menu()),
            pystray.MenuItem("Volume", self._volume_menu()),
            pystray.MenuItem("Test sound", self._test_menu()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Silence", self._silence_menu()),
            pystray.MenuItem("Alerts", self._alerts_menu()),
            pystray.MenuItem("Sound types", self._types_menu()),
            pystray.MenuItem("Surfaces", self._surfaces_menu()),
            pystray.MenuItem("Bird", self._bird_menu()),
            pystray.MenuItem("Advanced", self._advanced_menu()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open Studio…", self._studio),
            pystray.MenuItem("Control panel…", self._panel),
            pystray.MenuItem("Quit tray", self._quit),
        )

    # ------------------------------------------------------------------ profile

    def _profile_menu(self) -> "pystray.Menu":
        items = []
        auto = cs.auto_profile_for(self.settings)
        if auto:
            items.append(pystray.MenuItem(f"auto: {auto}", None, enabled=False))
            items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("default (base layer)", self._profile_action("default"),
                                      checked=self._is_profile("default")))
        for name in sorted(self.settings.get("profiles") or {}):
            items.append(pystray.MenuItem(name, self._profile_action(name),
                                          checked=self._is_profile(name)))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Manage profiles & auto rules…", self._tab_action("PROFILES")))
        return pystray.Menu(*items)

    # ---------------------------------------------------------------- sound set

    def _pack_menu(self) -> "pystray.Menu":
        items = []
        try:
            packs = engine_mod.list_packs()
        except Exception:
            packs = []
        for name in packs:
            items.append(pystray.MenuItem(name, self._pack_action(name), checked=self._is_pack(name)))
        if not packs:
            items.append(pystray.MenuItem("no packs installed", None, enabled=False))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Rotate sets each session", self._toggle_rotation,
                                      checked=lambda _i: bool((self.settings.get("pack_rotation") or {}).get("enabled"))))
        items.append(pystray.MenuItem("Rotation sets", self._rotation_sets_menu()))
        items.append(pystray.MenuItem("Next set now", self._next_pack))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Open sound packs folder", self._open_packs_folder))
        items.append(pystray.MenuItem("Browse & install packs…", self._tab_action("OPTIONS")))
        return pystray.Menu(*items)

    def _rotation_sets_menu(self) -> "pystray.Menu":
        items = []
        try:
            packs = engine_mod.list_packs()
        except Exception:
            packs = []
        for name in packs:
            items.append(pystray.MenuItem(name, self._rotation_pack_action(name),
                                          checked=lambda _i, n=name: n in self._rotation_packs()))
        if not packs:
            items.append(pystray.MenuItem("no packs installed", None, enabled=False))
        return pystray.Menu(*items)

    def _rotation_packs(self) -> list[str]:
        return [str(name) for name in ((self.settings.get("pack_rotation") or {}).get("packs") or [])]

    def _rotation_pack_action(self, name: str):
        def toggle(_icon, _item):
            with cs.locked(self.path):
                disk = cs.load(self.path)
                rotation = disk.get("pack_rotation")
                if not isinstance(rotation, dict):
                    rotation = {"enabled": False, "packs": []}
                packs = [str(entry) for entry in (rotation.get("packs") or [])]
                if name in packs:
                    packs.remove(name)
                else:
                    packs.append(name)
                rotation["packs"] = packs
                disk["pack_rotation"] = rotation
                cs.save(self.path, disk)
            self.settings = disk
            self._sig = self._path_signature()
            self._stamp_engine()
            self.icon.update_menu()
        return toggle

    def _toggle_rotation(self, _icon=None, _item=None) -> None:
        with cs.locked(self.path):
            disk = cs.load(self.path)
            rotation = disk.get("pack_rotation")
            if not isinstance(rotation, dict):
                rotation = {"enabled": False, "packs": []}
            rotation["enabled"] = not bool(rotation.get("enabled"))
            if rotation["enabled"] and not rotation.get("packs"):
                try:
                    rotation["packs"] = engine_mod.list_packs()
                except Exception:
                    rotation["packs"] = []
            disk["pack_rotation"] = rotation
            cs.save(self.path, disk)
        self.settings = disk
        self._sig = self._path_signature()
        self._stamp_engine()
        self.icon.update_menu()

    def _next_pack(self, _icon=None, _item=None) -> None:
        self._reload()
        try:
            pick = self.engine.rotation_advance()
        except Exception as exc:
            _log(f"rotation failed: {exc}")
            pick = None
        if pick:
            self._notify(f"Now playing: {pick}", "chirp — rotation")
        else:
            self._notify("No rotation sets installed", "chirp — rotation")
        self.icon.update_menu()

    # ------------------------------------------------------------------- volume

    def _volume_menu(self) -> "pystray.Menu":
        items = [pystray.MenuItem(f"{pct}%", self._volume_action(pct),
                                  checked=self._is_volume(pct))
                 for pct in VOLUME_STEPS]
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Louder  +10%", self._nudge_volume(10)))
        items.append(pystray.MenuItem("Quieter  −10%", self._nudge_volume(-10)))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Per-surface level", self._surface_levels_menu()))
        return pystray.Menu(*items)

    # --------------------------------------------------------------- test cues

    def _test_menu(self) -> "pystray.Menu":
        items = [pystray.MenuItem("Play all cues", self._tour)]
        items.append(pystray.Menu.SEPARATOR)
        for name, description in cs.SOUNDS:
            items.append(pystray.MenuItem(f"{name} · {description}", self._play_action(name)))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Mute individual cues…", self._cue_mute_menu()))
        return pystray.Menu(*items)

    # ----------------------------------------------------------------- silence

    def _silence_menu(self) -> "pystray.Menu":
        items = []
        eff = self._effective()
        quiet = eff.get("quiet_hours") or {}
        if cs.in_quiet_hours(eff):
            items.append(pystray.MenuItem(f"silent until {quiet.get('to') or '—'}", None, enabled=False))
            items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("15 minutes", self._quiet_minutes(15)))
        items.append(pystray.MenuItem("30 minutes", self._quiet_minutes(30)))
        items.append(pystray.MenuItem("1 hour", self._quiet_minutes(60)))
        items.append(pystray.MenuItem("2 hours", self._quiet_minutes(120)))
        items.append(pystray.MenuItem("4 hours", self._quiet_minutes(240)))
        items.append(pystray.MenuItem("Rest of today", self._quiet_rest_of_day))
        items.append(pystray.MenuItem("Until 08:00", self._quiet_until_morning))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Clear silence", self._quiet_clear))
        return pystray.Menu(*items)

    # ------------------------------------------------------------------ alerts

    def _alerts_menu(self) -> "pystray.Menu":
        context_items = [pystray.MenuItem(f"{pct}%", self._alert_set_action("context_pct", pct),
                                          checked=self._alert_is("context_pct", pct))
                         for pct in ALERT_CONTEXT_STEPS]
        stall_items = [pystray.MenuItem(f"{minutes} min", self._alert_set_action("stall_min", minutes),
                                        checked=self._alert_is("stall_min", minutes))
                       for minutes in ALERT_STALL_STEPS]
        repeat_items = [pystray.MenuItem(f"{minutes} min", self._alert_set_action("repeat_min", minutes),
                                         checked=self._alert_is("repeat_min", minutes))
                        for minutes in ALERT_REPEAT_STEPS]
        kind_items = [pystray.MenuItem(label, self._alert_kind_action(kind),
                                       checked=lambda _i, k=kind: bool((self._effective().get("alerts") or {}).get("kinds", {}).get(k, True)))
                      for kind, label in ALERT_KINDS]
        return pystray.Menu(
            pystray.MenuItem("Alerts enabled", self._toggle_alerts,
                             checked=lambda _i: bool((self._effective().get("alerts") or {}).get("enabled", True))),
            pystray.MenuItem("Desktop balloons", self._toggle_balloons,
                             checked=lambda _i: bool((self._effective().get("alerts") or {}).get("balloon", True))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Context alert at", pystray.Menu(*context_items)),
            pystray.MenuItem("Stall alert after", pystray.Menu(*stall_items)),
            pystray.MenuItem("Repeat alerts every", pystray.Menu(*repeat_items)),
            pystray.MenuItem("Alert kinds", pystray.Menu(*kind_items)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Alerts settings…", self._tab_action("ALERTS")),
        )

    # -------------------------------------------------------------- sound types

    def _types_menu(self) -> "pystray.Menu":
        groups = (("session_sounds", "Session start / end"),
                  ("turn_sounds", "Turn finished / failed"),
                  ("tool_sounds", "Tool calls"),
                  ("model_sounds", "Model changes"),
                  ("ui_sounds", "Approvals / subagents / compact"),
                  ("think_sounds", "Thinking tick"))
        items = [pystray.MenuItem(label, self._group_action(key),
                                  checked=lambda _i, k=key: bool(self._effective().get(k, cs.DEFAULTS.get(k, True))))
                 for key, label in groups]
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Mute individual cues…", self._cue_mute_menu()))
        return pystray.Menu(*items)

    def _group_action(self, key: str):
        def toggle(_icon, _item):
            self._toggle_flag(key)
            self.icon.update_menu()
        return toggle

    # ---------------------------------------------------------------- surfaces

    def _surfaces(self) -> list[str]:
        surfaces = self._effective().get("surfaces", ["cli", "tui", "desktop"])
        if isinstance(surfaces, str):
            surfaces = [part.strip() for part in surfaces.replace(";", ",").split(",") if part.strip()]
        if not isinstance(surfaces, (list, tuple, set)):
            surfaces = ["cli", "tui", "desktop"]
        return [str(name).strip().lower() for name in surfaces if str(name).strip()]

    def _surfaces_menu(self) -> "pystray.Menu":
        items = [pystray.MenuItem("All surfaces (any platform)", self._toggle_all_surfaces,
                                  checked=lambda _i: "all" in self._surfaces()),
                 pystray.Menu.SEPARATOR]
        for name in SURFACE_CHOICES:
            items.append(pystray.MenuItem(SURFACE_LABELS.get(name, name), self._surface_action(name),
                                          checked=lambda _i, n=name: self._surface_on(n)))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Surfaces & quiet settings…", self._tab_action("OPTIONS")))
        return pystray.Menu(*items)

    def _surface_on(self, name: str) -> bool:
        surfaces = self._surfaces()
        return "all" in surfaces or name in surfaces

    def _surface_action(self, name: str):
        def toggle(_icon, _item):
            with cs.locked(self.path):
                disk = cs.load(self.path)
                eff = self._effective(disk)
                current = eff.get("surfaces", ["cli", "tui", "desktop"])
                if isinstance(current, str):
                    current = [part.strip() for part in current.replace(";", ",").split(",") if part.strip()]
                if not isinstance(current, (list, tuple)):
                    current = ["cli", "tui", "desktop"]
                values = [str(entry).strip().lower() for entry in current if str(entry).strip()]
                if "all" in values:
                    values = list(SURFACE_CHOICES)
                if name in values:
                    values = [entry for entry in values if entry != name]
                else:
                    values.append(name)
                ordered = [entry for entry in SURFACE_CHOICES if entry in values]
                ordered += [entry for entry in values if entry not in SURFACE_CHOICES]
                self._write_surfaces(disk, ordered)
        return toggle

    def _toggle_all_surfaces(self, _icon, _item) -> None:
        with cs.locked(self.path):
            disk = cs.load(self.path)
            if "all" in self._surfaces():
                self._write_surfaces(disk, ["cli", "tui", "desktop"])
            else:
                self._write_surfaces(disk, ["all"])

    def _write_surfaces(self, disk: dict, values: list[str]) -> None:
        name = self._active_name(disk)
        if name != "default" and isinstance((disk.get("profiles") or {}).get(name), dict):
            disk["profiles"][name]["surfaces"] = values
        else:
            disk["surfaces"] = values
        cs.save(self.path, disk)
        self.settings = disk
        self._sig = self._path_signature()
        self._stamp_engine()
        self.icon.update_menu()

    # --------------------------------------------------------------- bird pet

    def _bird_menu(self) -> "pystray.Menu":
        pet = chirp_pet.state()
        scale = pet.get("scale")
        label = f"size {scale:g} · {'shown' if pet.get('enabled') else 'hidden'}" if scale else "size unknown"
        items = [pystray.MenuItem(label, None, enabled=False), pystray.Menu.SEPARATOR]
        for preset, value in chirp_pet.PRESETS.items():
            items.append(pystray.MenuItem(f"{preset} ({value:g})", self._bird_size_action(preset),
                                          checked=self._bird_is(preset)))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Show bird", self._bird_show))
        items.append(pystray.MenuItem("Hide bird", self._bird_hide))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("CLI: hermes chirp pet size <preset>", None, enabled=False))
        return pystray.Menu(*items)

    def _bird_is(self, preset: str):
        def check(_i):
            scale = chirp_pet.current()
            return scale is not None and abs(scale - chirp_pet.PRESETS[preset]) < 0.01
        return check

    def _bird_size_action(self, preset: str):
        def apply(_icon, _item):
            ok, message = chirp_pet.set_size(preset)
            self._notify(f"bird size: {preset}" if ok else f"bird: {message}", "chirp — bird")
            self.icon.update_menu()
        return apply

    def _bird_show(self, _icon=None, _item=None) -> None:
        ok, message = chirp_pet.show()
        self._notify("bird shown" if ok else f"bird: {message}", "chirp — bird")
        self.icon.update_menu()

    def _bird_hide(self, _icon=None, _item=None) -> None:
        ok, message = chirp_pet.hide()
        self._notify("bird hidden" if ok else f"bird: {message}", "chirp — bird")
        self.icon.update_menu()

    # ---------------------------------------------------------------- advanced

    def _advanced_menu(self) -> "pystray.Menu":
        gap_items = [pystray.MenuItem(f"{ms} ms" if ms else "no gap", self._gap_action(ms),
                                      checked=self._is_gap(ms)) for ms in GAP_STEPS]
        morph_items = [pystray.MenuItem(name, self._morph_action(name), checked=self._is_morph(name))
                       for name in ("clean", "chipmunk", "demon", "ghost", "lofi", "radio", "robot")]
        items = [
            pystray.MenuItem("Minimum gap", pystray.Menu(*gap_items)),
            pystray.MenuItem("Mute individual cues", self._cue_mute_menu()),
            pystray.MenuItem("Per-surface level", self._surface_levels_menu()),
            pystray.MenuItem("Morph preset", pystray.Menu(*morph_items)),
            pystray.MenuItem("Morph settings…", self._tab_action("MORPH")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open settings.json", self._open_settings_file),
            pystray.MenuItem("Open chirp folder", self._open_plugin_folder),
            pystray.MenuItem("Open sound packs folder", self._open_packs_folder),
            pystray.MenuItem("Copy diagnostics to clipboard", self._copy_diagnostics),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Help & guide…", self._tab_action("HELP")),
            pystray.MenuItem("About chirp", self._about),
        ]
        if os.name == "nt":
            items.insert(5, pystray.MenuItem("Start with Windows", self._toggle_autostart,
                                             checked=lambda _i: self._autostart_installed()))
        return pystray.Menu(*items)

    def _cue_mute_menu(self) -> "pystray.Menu":
        items = []
        for name, description in cs.SOUNDS:
            items.append(pystray.MenuItem(f"{name} · {description}", self._cue_action(name),
                                          checked=lambda _i, n=name: bool((self._effective().get("per_sound") or {}).get(n, {}).get("enabled", True))))
        return pystray.Menu(*items)

    def _cue_action(self, name: str):
        def toggle(_icon, _item):
            self._toggle_path(f"per_sound.{name}.enabled", True)
        return toggle

    def _surface_levels_menu(self) -> "pystray.Menu":
        return pystray.Menu(*[pystray.MenuItem(surface, self._surface_level_menu(surface))
                              for surface in SURFACE_LEVEL_SURFACES])

    def _surface_level_menu(self, surface: str) -> "pystray.Menu":
        items = []
        for pct in SURFACE_LEVELS:
            items.append(pystray.MenuItem(f"{pct}%", self._surface_level_action(surface, pct),
                                          checked=self._is_surface_level(surface, pct)))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Reset to 100%", self._surface_level_action(surface, 100)))
        return pystray.Menu(*items)

    def _surface_level_action(self, surface: str, pct: int):
        def set_level(_icon, _item):
            values = dict(self._effective().get("surface_volume") or {})
            if pct == 100:
                values.pop(surface, None)
            else:
                values[surface] = pct / 100.0
            self._write("surface_volume", values)
            self.icon.update_menu()
        return set_level

    def _is_surface_level(self, surface: str, pct: int):
        def check(_i):
            values = self._effective().get("surface_volume") or {}
            try:
                return int(round(float(values.get(surface, 1.0)) * 100)) == pct
            except Exception:
                return pct == 100
        return check

    def _morph_action(self, name: str):
        def apply(_icon, _item):
            preset = copy.deepcopy(cs.MORPH_PRESETS.get(name) or cs.MORPH_PRESETS["clean"])
            self._write("morph", preset)
            self.icon.update_menu()
            self._notify(f"Morph preset: {name}", "chirp — morph")
        return apply

    def _is_morph(self, name: str):
        def check(_i):
            preset = cs.MORPH_PRESETS.get(name) or cs.MORPH_PRESETS["clean"]
            current = self._effective().get("morph") or {}
            try:
                for key, value in preset.items():
                    if isinstance(value, bool):
                        if bool(current.get(key)) != value:
                            return False
                    elif abs(float(current.get(key, 0.0)) - float(value)) > 1e-6:
                        return False
                return True
            except Exception:
                return False
        return check

    # ----------------------------------------------------------------- actions

    def _profile_action(self, name: str):
        def choose(_icon, _item):
            self._profile(name)
        return choose

    def _profile(self, name: str) -> None:
        with cs.locked(self.path):
            disk = cs.load(self.path)
            profiles = disk.get("profiles") or {}
            if name != "default" and name not in profiles:
                return
            disk["active_profile"] = name
            cs.save(self.path, disk)
        self.settings = disk
        self._sig = self._path_signature()
        self._stamp_engine()
        self.icon.update_menu()
        _log(f"profile via tray: {name}")

    def _is_profile(self, name: str):
        return lambda _i: self._active_name() == name

    def _pack_action(self, name: str):
        def choose(_icon, _item):
            self._write("pack", name)
            self.icon.update_menu()
            self._notify(f"Sound set: {name}", "chirp")
        return choose

    def _is_pack(self, name: str):
        def check(_i):
            try:
                return self.engine._pack_dir().name == name
            except Exception:
                return str(self._effective().get("pack") or "default") == name
        return check

    def _toggle(self, _icon, _item) -> None:
        self._toggle_flag("enabled")
        self.icon.update_menu()

    def _volume_action(self, pct: int):
        def set_volume(_icon, _item):
            self._write("volume", pct / 100.0)
            self._play("prompt")
            self.icon.update_menu()
        return set_volume

    def _nudge_volume(self, delta: int):
        def nudge(_icon, _item):
            try:
                current = int(round(float(self._effective().get("volume", 0.6)) * 100))
            except Exception:
                current = 60
            target = max(0, min(100, current + delta))
            self._write("volume", target / 100.0)
            self._play("prompt")
            self.icon.update_menu()
        return nudge

    def _is_volume(self, pct: int):
        def check(_i):
            try:
                return int(round(float(self._effective().get("volume", 0.6)) * 100)) == pct
            except Exception:
                return False
        return check

    def _gap_action(self, ms: int):
        def set_gap(_icon, _item):
            self._write("min_gap_ms", ms)
            self.icon.update_menu()
        return set_gap

    def _is_gap(self, ms: int):
        def check(_i):
            try:
                return int(self._effective().get("min_gap_ms", 90)) == ms
            except Exception:
                return False
        return check

    def _alert_set_action(self, key: str, value: int):
        def apply(_icon, _item):
            self._write_path(f"alerts.{key}", value)
            self.icon.update_menu()
        return apply

    def _alert_is(self, key: str, value: int):
        def check(_i):
            try:
                return int((self._effective().get("alerts") or {}).get(key, -1)) == value
            except Exception:
                return False
        return check

    def _alert_kind_action(self, kind: str):
        def toggle(_icon, _item):
            self._toggle_path(f"alerts.kinds.{kind}", True)
        return toggle

    def _toggle_alerts(self, _icon, _item) -> None:
        self._toggle_path("alerts.enabled", True)

    def _toggle_balloons(self, _icon, _item) -> None:
        self._toggle_path("alerts.balloon", True)

    def _quiet_minutes(self, minutes: int):
        def apply(_icon, _item):
            now = datetime.now()
            end = now + timedelta(minutes=minutes)
            self._write("quiet_hours", {"from": now.strftime("%H:%M"), "to": end.strftime("%H:%M")})
            self._notify(f"Silent for {minutes} minutes", "chirp — silence")
            self.icon.update_menu()
        return apply

    def _quiet_rest_of_day(self, _icon=None, _item=None) -> None:
        now = datetime.now()
        self._write("quiet_hours", {"from": now.strftime("%H:%M"), "to": "23:59"})
        self._notify("Silent for the rest of today", "chirp — silence")
        self.icon.update_menu()

    def _quiet_until_morning(self, _icon=None, _item=None) -> None:
        now = datetime.now()
        self._write("quiet_hours", {"from": now.strftime("%H:%M"), "to": "08:00"})
        self._notify("Silent until 08:00", "chirp — silence")
        self.icon.update_menu()

    def _quiet_clear(self, _icon=None, _item=None) -> None:
        self._write("quiet_hours", {"from": "", "to": ""})
        self.icon.update_menu()

    def _play_action(self, name: str):
        def play(_icon, _item):
            self._play(name)
        return play

    def _play(self, name: str) -> None:
        self._stamp_engine()
        self.engine.play(name, force=True, event="tray")

    def _duration_ms(self, name: str) -> int:
        try:
            import wave
            with wave.open(str(self.engine._pack_dir() / f"{name}.wav"), "rb") as reader:
                return int(round(1000.0 * reader.getnframes() / (reader.getframerate() or 44100)))
        except Exception:
            return 300

    def _tour(self, _icon=None, _item=None) -> None:
        self._tour_stop.set()
        self._tour_stop = threading.Event()
        stop = self._tour_stop

        def run():
            for name, _description in cs.SOUNDS:
                if stop.is_set():
                    return
                try:
                    self._play(name)
                except Exception as exc:
                    _log(f"tour play failed ({name}): {exc}")
                    return
                if stop.wait(self._duration_ms(name) / 1000.0 + 0.35):
                    return

        threading.Thread(target=run, name="chirp-tour", daemon=True).start()
        self._notify("Playing every cue", "chirp — test")

    # ------------------------------------------------------------------- tools

    def _launch_panel(self, tab: str | None = None) -> None:
        pythonw = Path(sys.executable)
        flags = 0
        if os.name == "nt":
            if pythonw.name.lower() == "python.exe":
                pythonw = pythonw.with_name("pythonw.exe")
            flags = CREATE_NO_WINDOW | DETACHED_PROCESS
        command = [str(pythonw), str(HERE / "chirp_panel.py")]
        if tab:
            command += ["--tab", tab]
        try:
            subprocess.Popen(command, cwd=str(HERE),
                             creationflags=flags, close_fds=True)
        except Exception as exc:
            _log(f"panel launch failed: {exc}")

    def _panel(self, _icon=None, _item=None) -> None:
        self._launch_panel()

    def _studio(self, _icon=None, _item=None) -> None:
        """Open the Studio in a WebView2 window — the same page as the site shots."""
        import subprocess
        import sys
        script = Path(__file__).resolve().parent / "chirp_webpanel.py"
        try:
            flags = 0x08000000 if os.name == "nt" else 0
            subprocess.Popen([sys.executable, str(script)], cwd=str(script.parent),
                             creationflags=flags, close_fds=True)
        except Exception as exc:
            _log(f"open studio failed: {exc}")

    def _tab_action(self, tab: str):
        def open_tab(_icon=None, _item=None):
            self._launch_panel(tab)
        return open_tab

    def _open_settings_file(self, _icon=None, _item=None) -> None:
        try:
            os.startfile(str(self.path))  # type: ignore[attr-defined]
        except Exception as exc:
            _log(f"open settings failed: {exc}")

    def _open_plugin_folder(self, _icon=None, _item=None) -> None:
        try:
            os.startfile(str(PLUGIN_DIR))  # type: ignore[attr-defined]
        except Exception as exc:
            _log(f"open folder failed: {exc}")

    def _open_packs_folder(self, _icon=None, _item=None) -> None:
        try:
            target = engine_mod.user_packs_dir()
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))  # type: ignore[attr-defined]
        except Exception as exc:
            _log(f"open packs folder failed: {exc}")

    def _copy_diagnostics(self, _icon=None, _item=None) -> None:
        try:
            from chirp_diag import build_text
            text = build_text(self.engine, PLUGIN_DIR, self.path, _plugin_version(),
                              settings=self.settings)
        except Exception as exc:
            text = f"chirp {_plugin_version()}\nsettings: {self.path}\ndiagnostics failed: {exc}\n"
        try:
            self._clipboard(text)
            self._notify("Diagnostics copied to the clipboard", "chirp — diagnostics")
        except Exception as exc:
            _log(f"clipboard failed: {exc}")
            self._notify(f"Clipboard failed: {exc}", "chirp")

    def _clipboard(self, text: str) -> None:
        if os.name != "nt":
            import shutil
            if shutil.which("pbcopy"):
                command = ["pbcopy"]
            elif shutil.which("wl-copy"):
                command = ["wl-copy"]
            elif shutil.which("xclip"):
                command = ["xclip", "-selection", "clipboard"]
            else:
                raise OSError("no clipboard tool found (pbcopy, wl-copy or xclip)")
            subprocess.run(command, input=text.encode("utf-8"), check=True)
            return
        import ctypes
        from ctypes import wintypes

        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        data = text.encode("utf-16-le") + b"\x00\x00"
        if not user32.OpenClipboard(None):
            raise OSError("OpenClipboard failed")
        try:
            user32.EmptyClipboard()
            handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not handle:
                raise OSError("GlobalAlloc failed")
            pointer = kernel32.GlobalLock(wintypes.HGLOBAL(handle))
            if not pointer:
                raise OSError("GlobalLock failed")
            try:
                ctypes.memmove(pointer, data, len(data))
            finally:
                kernel32.GlobalUnlock(wintypes.HGLOBAL(handle))
            if not user32.SetClipboardData(CF_UNICODETEXT, wintypes.HANDLE(handle)):
                raise OSError("SetClipboardData failed")
        finally:
            user32.CloseClipboard()

    # -------------------------------------------------------------- autostart

    def _autostart_command(self) -> str:
        pythonw = HERE / ".venv" / "Scripts" / "pythonw.exe"
        if not pythonw.is_file():
            pythonw = Path(sys.executable)
            if pythonw.name.lower() == "python.exe":
                pythonw = pythonw.with_name("pythonw.exe")
        return f'"{pythonw}" "{HERE / "chirp_tray.py"}"'

    def _autostart_installed(self) -> bool:
        if os.name != "nt":
            return False
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                try:
                    value, _kind = winreg.QueryValueEx(key, RUN_VALUE)
                except FileNotFoundError:
                    return False
            return bool(str(value).strip())
        except Exception:
            return False

    def _toggle_autostart(self, _icon=None, _item=None) -> None:
        if os.name != "nt":
            return
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                if self._autostart_installed():
                    winreg.DeleteValue(key, RUN_VALUE)
                    self._notify("chirp will not start with Windows", "chirp — autostart")
                else:
                    winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, self._autostart_command())
                    self._notify("chirp starts with Windows", "chirp — autostart")
        except Exception as exc:
            _log(f"autostart toggle failed: {exc}")
            self._notify(f"Autostart failed: {exc}", "chirp")
        self.icon.update_menu()

    def _about(self, _icon=None, _item=None) -> None:
        _log(f"about: chirp {_plugin_version()} settings={self.path}")
        self._notify(f"chirp {_plugin_version()} — settings: {self.path}", "chirp — about")

    # ------------------------------------------------------------- notifications

    def _toasts_allowed(self) -> bool:
        """False when Windows notifications are off (Focus Assist / notification setting)."""
        if os.name != "nt":
            return True
        try:
            import winreg

            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"SOFTWARE\Microsoft\Windows\CurrentVersion\Notifications\Settings")
            try:
                value, _kind = winreg.QueryValueEx(key, "NOC_GLOBAL_SETTING_TOASTS_ENABLED")
                return bool(value)
            finally:
                winreg.CloseKey(key)
        except FileNotFoundError:
            return True
        except Exception:
            return True

    def _notify(self, message: str, title: str) -> bool:
        """Balloon when Windows allows it; otherwise flash the message in the tray tooltip."""
        if self._toasts_allowed():
            try:
                self.icon.notify(message, title)
                return True
            except Exception as exc:
                _log(f"balloon failed: {exc}")
        _log(f"balloon suppressed; tray flash: {message}")
        self._flash(message)
        return False

    def _flash(self, message: str) -> None:
        if self._title_timer is not None:
            try:
                self._title_timer.cancel()
            except Exception:
                pass
        try:
            self.icon.title = f"chirp — {message}"
        except Exception:
            return
        self._title_timer = threading.Timer(8.0, self._restore_title)
        self._title_timer.daemon = True
        self._title_timer.start()

    def _restore_title(self) -> None:
        try:
            self.icon.title = TITLE
        except Exception:
            pass

    def _quit(self, icon, _item) -> None:
        self._tour_stop.set()
        icon.stop()

    def run(self) -> None:
        threading.Thread(target=self._watch_alerts, name="chirp-alerts", daemon=True).start()
        self.icon.run()

    def _watch_alerts(self) -> None:
        path = PLUGIN_DIR / "alerts.jsonl"
        try:
            offset = path.stat().st_size if path.exists() else 0
        except OSError:
            offset = 0
        while True:
            time.sleep(5)
            try:
                if self._path_signature() != self._sig:
                    self._reload()
                    try:
                        self.icon.menu = self._menu()
                        self.icon.update_menu()
                    except Exception as exc:
                        _log(f"menu refresh: {exc}")
                if not path.exists():
                    continue
                size = path.stat().st_size
                if size < offset:
                    offset = size
                if size == offset:
                    continue
                with open(path, "rb") as handle:
                    handle.seek(offset)
                    data = handle.read()
                    offset = handle.tell()
                cfg = self._effective().get("alerts") or {}
                if not cfg.get("enabled", True) or not cfg.get("balloon", True):
                    continue
                for line in data.decode("utf-8", "replace").splitlines():
                    try:
                        entry = json.loads(line)
                    except Exception:
                        continue
                    if entry.get("severity") not in ("warning", "error"):
                        continue
                    if not (cfg.get("kinds") or {}).get(entry.get("kind", ""), True):
                        continue
                    kind = str(entry.get("kind") or "alert")
                    title = "chirp — still thinking" if kind == "stall" else f"chirp — {kind}"
                    self._notify(str(entry.get("message") or "alert"), title)
            except Exception as exc:
                _log(f"alert watcher: {exc}")


def main() -> None:
    if os.name == "nt":
        try:
            import ctypes
            # Must match the Start Menu shortcut's AppUserModelID, or Windows
            # brands the balloon as "Python".
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Moddy.Chirp")
        except Exception:
            pass
    guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        guard.bind(("127.0.0.1", LOCK_PORT))
        guard.listen(1)
    except OSError:
        _log("already running; exiting")
        return
    try:
        Tray().run()
    except Exception:
        _log(traceback.format_exc())
    finally:
        try:
            guard.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
