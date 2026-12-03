"""chirp control panel — profiles, morpher, library, options.

Pure Tkinter; imports the plugin's engine so previews sound exactly like the real thing.
Every change is written to settings.json beside the plugin and applied within a second.
"""

from __future__ import annotations

import copy
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import wave
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:  # optional: OS drag-and-drop from Explorer
    from tkinterdnd2 import DND_FILES, TkinterDnD
    DND_AVAILABLE = True
except Exception:  # the panel still works without it
    DND_FILES = None
    TkinterDnD = None
    DND_AVAILABLE = False

HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE.parent
sys.path.insert(0, str(PLUGIN_DIR))
sys.path.insert(0, str(HERE))

import chirp as engine_mod  # noqa: E402
import chirp_dsp  # noqa: E402
import chirp_packs as cpacks  # noqa: E402
import chirp_diag  # noqa: E402
import chirp_settings as cs  # noqa: E402

BG = cs.PALETTE["bg"]
PANEL = cs.PALETTE["panel"]
ROW = cs.PALETTE["row"]
ACCENT = cs.PALETTE["accent"]
DIM = cs.PALETTE["dim"]
TEXT = cs.PALETTE["text"]
WARN = cs.PALETTE["warn"]
BORDER = cs.PALETTE["border"]
CHECK_BG = cs.PALETTE["check"]
SELECT_BG = cs.PALETTE["select"]
TOOLTIP_BG = cs.PALETTE["tooltip"]
TROUGH = cs.PALETTE["trough"]
TREE_SELECT = cs.PALETTE["tree_select"]
HOVER = cs.PALETTE["hover"]
LOG = PLUGIN_DIR / "panel.log"

#: Plain-language event picker: (label, hook, match field, hint, default value)
EVENT_PRESETS = [
    ("a tool finishes", "post_tool_call", "", "", ""),
    ("a specific tool finishes", "post_tool_call", "tool_name", "tool name, e.g. terminal", "terminal"),
    ("a skill is used", "on_skill_lifecycle", "skill", "skill name", ""),
    ("a subagent finishes", "subagent_stop", "", "", ""),
    ("a reply starts streaming", "on_stream_start", "", "", ""),
    ("a reply finishes streaming", "on_stream_end", "", "", ""),
    ("a session opens", "on_session_open", "", "", ""),
    ("a session is reset", "on_session_reset", "", "", ""),
    ("a session is finalized", "on_session_finalize", "", "", ""),
    ("an approval is answered", "post_approval_response", "", "", ""),
    ("Hermes asks you a question", "on_human_input_request", "", "", ""),
    ("a kanban task completes", "kanban_task_completed", "", "", ""),
    ("a kanban task blocks", "kanban_task_blocked", "", "", ""),
    ("a curator run finishes", "post_curator_run", "", "", ""),
    ("a turn is interrupted", "agent_loop_stopped", "", "", ""),
]
HOOK_LABELS = {hook: label for label, hook, *_rest in EVENT_PRESETS}

#: Friendly tab names (order must match the build order).
TAB_TITLES = ("Sounds", "Effects", "Profiles", "My sounds", "Settings", "Custom events", "Alerts", "Help")

#: Order choices for the Sounds list.
SORT_MODES = ("name", "level (high first)", "length (longest first)",
              "gap (longest first)", "enabled first")

#: Hover explainers for every labelled control in the panel.
TIPS_MAP = {
    "ENABLED": "Master switch for the whole sound layer. Off = total silence.",
    "ALL VOLUME": "Master volume for every sound. Individual rows scale on top of this.",
    "APPLY": "Apply this level to every sound row at once.",
    "GAP BETWEEN SOUNDS": "Smallest gap between any two sounds, in milliseconds. Stops tool loops from machine-gunning.",
    "WHERE TO PLAY": "Which Hermes surfaces get sound: cli, tui, local, desktop, telegram... Use 'all' for every surface.",
    "SOUND SET": "Which folder of WAVs is playing. Packs live under the plugin's sounds/ folder.",
    "THINKING TICK": "Play a soft tick when a reply starts streaming. Off by default; the prompt tick already covers most turns.",
    "ROTATE SOUND SETS": "Switch to the next chosen sound set at the start of every new session — variety without thinking about it.",
    "CHOOSE SETS…": "Pick which sound sets take turns. Only installed sets are listed.",
    "TEST ALL": "Play every sound in the pack, one by one.",
    "RESET": "Reset every sound setting back to defaults (profiles are kept).",
    "SHOW": "Filter the list: all sounds, tools only, turn/session sounds, or only rows you have customised.",
    "SORT": "Order the rows: name, level, length, gap or enabled-first.",
    "SEARCH": "Type part of a sound name to narrow the list.",
    "SOUND": "The event each sound is attached to. Drop a .wav on a row to replace it.",
    "ON": "Enable or mute this one sound.",
    "LEVEL": "This sound's level, as a share of ALL VOLUME.",
    "LENGTH": "Trim the file: left shortens it, right plays the full sound.",
    "GAP": "How long before this sound may play again, in milliseconds.",
    "SAVE AS…": "Save the current settings as a named profile.",
    "DELETE": "Delete the selected profile or custom sound.",
    "EFFECTS FOR EVERY SOUND": "Effects applied to every sound before playback. Changes are instant.",
    "EFFECTS FOR ONE SOUND": "Give one sound its own morph, overriding the global settings.",
    "REVERSE": "Play the sound backwards.",
    "SURPRISE ME": "Roll a random morph: pitch, tape, crush, echo, wobble, humanise.",
    "RESET MORPH": "Return the morpher to clean (no effects).",
    "LOAD": "Load this sound's current override into the sliders.",
    "CLEAR OVERRIDE": "Remove this sound's override and fall back to the global morph.",
    "SAVE AS NEW SOUND…": "Render the morphed sound to a new WAV and assign it to this event.",
    "YOUR PROFILES": "Snapshots of everything: levels, morph, assignments, quiet hours.",
    "SWITCH BY TIME OF DAY": "Switch profiles automatically at set times. Windows may wrap past midnight; first match wins.",
    "ADD RULE": "Add an auto-profile rule (from, to, profile).",
    "EXPORT…": "Write the whole setup to a JSON file.",
    "IMPORT…": "Load a setup from a JSON file.",
    "MY SOUND FILES": "Your own WAVs, stored in the pack's custom/ folder.",
    "ADD WAV…": "Copy a WAV into the library.",
    "AUDITION": "Play the selected custom sound.",
    "USE THIS SOUND FOR…": "Point any event at a custom or pack sound.",
    "CLEAR": "Clear the selection or the assignment.",
    "WHAT HAPPENED": "Everything worth your attention: dropouts, context pressure, stalls, approvals, failures.",
    "WHAT TO WARN ME ABOUT": "Choose which alert kinds are active and when they fire.",
    "TEST ALERT": "Write a test alert and play its sound.",
    "CONTEXT %": "Warn when the prompt fills this share of the model's context window.",
    "STALL MIN": "Warn when a turn runs longer than this many minutes.",
    "REPEAT MIN": "Do not repeat the same alert kind more often than this.",
    "QUIET HOURS": "Mute window (HH:MM to HH:MM). Leave empty to disable. Alert sounds ignore this.",
    "SURFACE VOLUME": "Per-surface volume multipliers, e.g. cli=1.0, tui=0.8.",
    "TOOLS": "Utility actions.",
    "PACKS": "Sound sets. Duplicate one to edit it, or download more from the pack library.",
    "DUPLICATE SOUND SET": "Duplicate the pack you are using so you can edit it without touching the original.",
    "GET MORE PACKS": "Browse and download extra genre packs. They install into your Hermes folder, not the plugin, so updates keep them.",
    "PACK LIBRARY": "Where the pack index (packs.json) is read from. The hosted library is on moddys.net; a local folder or server works too.",
    "COPY DIAGNOSTICS": "Copy a support summary (versions, pack, doctor checks, recent logs) to the clipboard.",
    "SAVE DIAGNOSTICS ZIP": "Write a support zip (doctor, redacted settings, log tails) next to the plugin and show its name in the status line.",
    "OPEN FOLDER": "Open the plugin folder in Explorer.",
    "RELOAD": "Re-read settings.json from disk.",
    "WHEN": "Pick the moment: a tool finishes, a skill is used, a subagent finishes, etc.",
    "NAME": "Which tool/skill this applies to (only for the 'specific' choices).",
    "PLAY": "Which sound to play when it happens.",
    "▶ TEST": "Hear the chosen sound.",
    "ADD": "Create this binding.",
    "advanced (raw event / match / cooldown)": "Show the raw hook, field, regex and cooldown controls.",
    "MY TRIGGERS": "Each line reads: when X happens (detail) -> play Y.",
    "LIVE — WHAT HERMES IS DOING": "Every event Hermes emits, as it happens. Double-click a line to prefill the form.",
    "RECORD EVENTS": "Record events to events.jsonl for the monitor.",
    "SETTINGS": "Where settings.json lives.",
    "PRESETS ▾": "Ready-made profiles: morning, day, evening, night, focus and more.",
    "▾ MASTER": "Master controls: on/off, volume, gap, surfaces and sound set.",
    "PLAY THE TOUR": "Play every sound once, labelled with the event it belongs to.",
    "WHERE SETTINGS LIVE": "The file Hermes and the panel both read; changes apply within a second.",
    "HELP": "The one-screen explanation: what plays, how to change it, where it is stored.",
}

#: One-click morpher characters (shared with the CLI).
MORPH_PRESETS = cs.MORPH_PRESETS


class Tooltip:
    """Hover explainer: a small borderless window after a short delay."""

    def __init__(self, widget, text: str, delay: int = 450):
        self.widget = widget
        self.text = text
        self.delay = delay
        self._after = None
        self._win = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._after = self.widget.after(self.delay, self._show)

    def _cancel(self) -> None:
        if self._after:
            try:
                self.widget.after_cancel(self._after)
            except Exception:
                pass
            self._after = None

    def _show(self) -> None:
        if self._win is not None or not self.text:
            return
        x = self.widget.winfo_rootx() + 14
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self._win = tk.Toplevel(self.widget)
        self._win.wm_overrideredirect(True)
        self._win.wm_geometry(f"+{x}+{y}")
        tk.Label(self._win, text=self.text, justify="left", bg=TOOLTIP_BG, fg=TEXT,
                 relief="solid", bd=1, padx=7, pady=4, font=("Consolas", 9),
                 wraplength=380).pack()

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._win is not None:
            self._win.destroy()
            self._win = None


class Collapsible:
    """A titled section with a hide/show header; state persists when keyed."""

    def __init__(self, parent, title: str, bg: str = PANEL, key: str | None = None,
                 panel=None):
        self.title = title
        self.key = key
        self.panel = panel
        self.frame = tk.Frame(parent, bg=bg)
        self.header = tk.Button(self.frame, text=f"▾ {title}", anchor="w", command=self.toggle,
                                bg=bg, fg=DIM, relief="flat", activebackground=bg,
                                activeforeground=ACCENT, font=("Consolas", 9, "bold"), bd=0)
        self.header.pack(fill="x")
        self.body = tk.Frame(self.frame, bg=bg,
                             highlightbackground=cs.PALETTE["border"], highlightthickness=1)
        self.body.pack(fill="both", expand=True)
        self.open = True
        if panel is not None and key:
            if (panel.settings.get("ui_sections") or {}).get(key) is False:
                self.set_open(False, persist=False)

    def toggle(self) -> None:
        self.set_open(not self.open)

    def set_open(self, value: bool, persist: bool = True) -> None:
        value = bool(value)
        if value != self.open:
            if value:
                self.body.pack(fill="both", expand=True)
            else:
                self.body.pack_forget()
            self.open = value
        self.header.configure(text=("▾ " if self.open else "▸ ") + self.title)
        if persist and self.panel is not None and self.key:
            self.panel.settings.setdefault("ui_sections", {})[self.key] = self.open
            self.panel._save()


def _log(message: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
        cs.rotate_log(LOG)
    except Exception:
        pass


class Ctx:
    def get_config(self, key, default=None):
        return default


def _label(parent, text, fg=DIM, bg=PANEL, font=None):
    return tk.Label(parent, text=text, bg=bg, fg=fg, font=font or ("Consolas", 9))


def _plugin_version() -> str:
    """Read the real version from plugin.yaml so About never drifts behind it."""
    try:
        text = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
        match = re.search(r"^version:\s*([^\s#]+)", text, re.MULTILINE)
        return match.group(1) if match else "?"
    except Exception:
        return "?"


class Panel:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.path = Path(os.environ.get("CHIRP_SETTINGS") or (PLUGIN_DIR / "settings.json"))
        self._first_run = not self.path.is_file()
        # Two layers: `base` is what the file stores for "default"; `settings` is the
        # working view (base overlaid with the active profile) that the widgets edit.
        self._read_error = ""
        try:
            with cs.locked(self.path):
                self.base = cs.load(self.path)
                if self._migrate_base_layer():
                    cs.save(self.path, self.base)
        except cs.SettingsReadError as exc:
            # Never open on defaults AND save them back: keep the panel read-only
            # until the file is readable again, and say why.
            self.base = cs.with_defaults({})
            self._read_error = str(exc)
        self.settings = copy.deepcopy(self.base)
        self._overlay_active_profile()
        self._loaded = copy.deepcopy(self.settings)
        self.engine = engine_mod.Chirp(Ctx())
        self.pack_dir = self.engine._pack_dir()
        self.durations = {name: self._duration(name) for name, _ in cs.SOUNDS}
        self.row_vars: dict[str, dict] = {}
        self.morph_vars: dict[str, tk.DoubleVar] = {}
        self.override_vars: dict[str, tk.DoubleVar] = {}
        self._muted = False
        self._save_timer = None
        self._undo: dict | None = None
        self._undo_timer = None
        self._pack_queue: queue.Queue = queue.Queue()
        self.dnd = DND_AVAILABLE and hasattr(root, "drop_target_register")
        self._drag_item: str | None = None
        self._build()

    # ------------------------------------------------------------------ helpers

    def _duration(self, name: str) -> int:
        try:
            with wave.open(str(self.pack_dir / f"{name}.wav"), "rb") as reader:
                return int(round(1000.0 * reader.getnframes() / (reader.getframerate() or 44100)))
        except Exception:
            return 300

    def _save(self, *_args) -> None:
        """Debounce writes: a burst of edits collapses into one write 300 ms later."""
        if self._muted:
            return
        if self._save_timer is not None:
            try:
                self.root.after_cancel(self._save_timer)
            except Exception:
                pass
        self._save_timer = self.root.after(300, self._flush_save)

    def _flush_save(self, *_args) -> None:
        pending, self._save_timer = self._save_timer, None
        if pending is not None:
            try:
                self.root.after_cancel(pending)
            except Exception:
                pass
        if self._muted:
            return
        try:
            self._persist()
            self.status.configure(text=f"saved {time.strftime('%H:%M:%S')}", fg=ACCENT)
        except Exception as exc:
            _log(f"save failed: {exc}\n{traceback.format_exc()}")
            self.status.configure(text=f"save failed: {exc}", fg=WARN)

    # ---------------------------------------------------------- base / profiles

    def _migrate_base_layer(self) -> bool:
        """One-time: the old build kept a `_base` snapshot inside settings.json."""
        legacy = self.base.pop("_base", None)
        if isinstance(legacy, dict):
            for key in cs.PROFILE_KEYS:
                if key in legacy:
                    self.base[key] = copy.deepcopy(legacy[key])
            return True
        return False

    def _effective_profile(self, data: dict | None = None) -> str:
        """The profile actually playing: a time-of-day rule wins over the manual choice."""
        data = data if data is not None else self.settings
        auto = cs.auto_profile_for(data)
        if auto and auto in (data.get("profiles") or {}):
            return auto
        return str(data.get("active_profile") or "default")

    def _overlay_active_profile(self) -> None:
        name = self._effective_profile()
        if name == "default":
            return
        profile = (self.settings.get("profiles") or {}).get(name)
        if isinstance(profile, dict):
            for key in cs.PROFILE_KEYS:
                if key in profile:
                    self.settings[key] = copy.deepcopy(profile[key])

    def _reload_from_disk(self) -> None:
        with cs.locked(self.path):
            self.base = cs.load(self.path)
            if self._migrate_base_layer():
                cs.save(self.path, self.base)
        self.settings = copy.deepcopy(self.base)
        self._overlay_active_profile()
        self._loaded = copy.deepcopy(self.settings)

    def _persist(self) -> None:
        """Merge this panel's edits onto a fresh read of settings.json.

        The panel may sit open for hours while the Studio, CLI or tray write the
        same file. Saving our startup snapshot back would revert those edits
        (CHIRP-06), so only keys that actually changed in the working view are
        written, into the layer that is playing.  The whole read-merge-write runs
        under the cross-process lock, so a tray write landing in the same few
        milliseconds can no longer be lost.
        """
        with cs.locked(self.path):
            self._persist_locked()

    def _persist_locked(self) -> None:
        if getattr(self, "_read_error", ""):
            # The file could not be read at startup; writing our defaults would wipe it.
            try:
                self.status.configure(text=f"settings unreadable — not saving: {self._read_error}",
                                      fg=WARN)
            except Exception:
                pass
            return
        disk = cs.load(self.path)
        loaded = getattr(self, "_loaded", None)
        if not isinstance(loaded, dict):
            loaded = copy.deepcopy(self.settings)
        active = self._effective_profile()
        changed = False

        for key in cs.GLOBAL_KEYS:
            if key == "profiles":
                continue
            if key in self.settings and self.settings.get(key) != loaded.get(key):
                disk[key] = copy.deepcopy(self.settings[key])
                changed = True

        old_profiles = loaded.get("profiles") if isinstance(loaded.get("profiles"), dict) else {}
        new_profiles = self.settings.get("profiles") if isinstance(self.settings.get("profiles"), dict) else {}
        if new_profiles != old_profiles:
            target = disk.setdefault("profiles", {})
            for name, profile in new_profiles.items():
                if old_profiles.get(name) != profile:
                    target[name] = copy.deepcopy(profile)
                    changed = True
            for name in list(old_profiles):
                if name not in new_profiles:
                    target.pop(name, None)
                    changed = True

        for key in cs.PROFILE_KEYS:
            if key not in self.settings or self.settings.get(key) == loaded.get(key):
                continue
            if active == "default":
                disk[key] = copy.deepcopy(self.settings[key])
            else:
                profile = disk.setdefault("profiles", {}).get(active)
                if not isinstance(profile, dict):
                    profile = {}
                    disk["profiles"][active] = profile
                profile[key] = copy.deepcopy(self.settings[key])
            changed = True

        self.base = disk
        if changed:
            cs.save(self.path, self.base)
            self.engine._settings_at = -10.0
            self.engine._effective_at = -10.0
        self._loaded = copy.deepcopy(self.settings)


    def _activate_profile(self, name: str, profile: dict | None = None) -> bool:
        """Switch profiles: save edits to the old layer, store the choice, re-render."""
        self._flush_save()
        with cs.locked(self.path):
            disk = cs.load(self.path)
            profiles = disk.setdefault("profiles", {})
            if profile is not None:
                profiles[name] = copy.deepcopy(profile)
            if name != "default" and name not in profiles:
                return False
            disk["active_profile"] = name
            cs.save(self.path, disk)
        self.engine._settings_at = -10.0
        self.engine._effective_at = -10.0
        self.base = disk
        self._apply_to_ui()
        return True

    def _preview(self, name: str) -> None:
        self._flush_save()
        self.engine.play(name, force=True, event="panel_preview")
        self.root.after(400, self._check_play_error)

    def _check_play_error(self) -> None:
        try:
            error = str(getattr(self.engine._player, "last_error", "") or "")
        except Exception:
            error = ""
        if error:
            self.status.configure(text=error, fg=WARN)

    # --------------------------------------------------------------- tooltips

    def _tip(self, widget, text: str) -> None:
        if not hasattr(self, "_tips"):
            self._tips = []
        if getattr(widget, "_chirp_tip", False):
            return
        try:
            self._tips.append(Tooltip(widget, text))
            widget._chirp_tip = True
        except Exception:
            pass

    #: Only real controls get hover explainers; a tip on a static label is noise.
    _TIP_TARGETS = (tk.Button, tk.Checkbutton, tk.Entry, tk.Scale, tk.Spinbox,
                    tk.Menubutton, tk.OptionMenu, ttk.Scale, ttk.Combobox)

    def _attach_tips(self, container, mapping: dict) -> None:
        """Attach hover explainers to every descendant control whose label matches the map."""
        for widget in container.winfo_children():
            try:
                label = widget.cget("text")
            except Exception:
                label = ""
            if label and str(label) in mapping and isinstance(widget, self._TIP_TARGETS):
                self._tip(widget, mapping[str(label)])
            try:
                self._attach_tips(widget, mapping)
            except Exception:
                pass

    def _row_visible(self, name: str, hint: str) -> bool:
        wanted = getattr(self, "v_filter", None)
        mode = wanted.get() if wanted is not None else "all"
        if mode == "tools only" and not name.startswith("tool_"):
            return False
        if mode == "turn & session" and name.startswith("tool_"):
            return False
        if mode == "customised only":
            per = (self.settings.get("per_sound") or {}).get(name) or {}
            assigned = (self.settings.get("assign") or {}).get(name)
            if not per and not assigned:
                return False
        search = getattr(self, "v_search", None)
        needle = search.get().strip().lower() if search is not None else ""
        if needle and needle not in name.lower() and needle not in hint.lower():
            return False
        return True

    def _attach_row_tips(self, row, name: str) -> None:
        children = row.winfo_children()
        hints = [
            f"{name}: double-click a .wav anywhere and drop it here to replace this sound",
            "on/off for this sound only",
            "level for this sound, relative to ALL VOLUME",
            "",
            "length: trim this sound (left = shorter, right = full file)",
            "",
            "gap: how long before this sound may repeat",
            "play this sound once",
        ]
        for index, (widget, hint) in enumerate(zip(children, hints)):
            if not hint:
                continue
            if isinstance(widget, self._TIP_TARGETS):
                self._tip(widget, hint)
            elif index == 0:
                # The name is a static label; hang its drop hint on the row itself.
                self._tip(row, hint)

    # ------------------------------------------------------------- drag & drop

    def _bind_drop(self, widget, handler) -> None:
        if not self.dnd:
            return
        try:
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", handler)
        except Exception:
            pass

    def _drop_paths(self, event) -> list[Path]:
        try:
            return [Path(p) for p in self.root.tk.splitlist(event.data)]
        except Exception:
            try:
                return [Path(str(event.data).strip("{}"))]
            except Exception:
                return []

    def _drop_on_sound(self, event, name: str):
        for path in self._drop_paths(event):
            if path.suffix.lower() == ".wav" and path.is_file():
                self._install_wav(path, sound=name)
                return "break"
        self.status.configure(text="drop a .wav file", fg=WARN)
        return "break"

    def _drop_on_library(self, event):
        added = 0
        for path in self._drop_paths(event):
            if path.suffix.lower() == ".wav" and path.is_file():
                self._install_wav(path)
                added += 1
        if added:
            self.status.configure(text=f"added {added} file(s) to the library", fg=ACCENT)
        return "break"

    def _drop_on_profiles(self, event):
        for path in self._drop_paths(event):
            if path.suffix.lower() == ".json" and path.is_file():
                try:
                    self._import_settings_file(path)
                    self.status.configure(text=f"imported {path.name}", fg=ACCENT)
                except Exception as exc:
                    self.status.configure(text=f"import failed: {exc}", fg=WARN)
        return "break"

    def _drop_on_events(self, event):
        selection = self.lst_events.curselection()
        if not selection:
            self.status.configure(text="select a binding first, then drop a .wav", fg=WARN)
            return "break"
        for path in self._drop_paths(event):
            if path.suffix.lower() == ".wav" and path.is_file():
                target = self._install_wav(path)
                if target:
                    self.settings["events"][selection[0]]["sound"] = target.name
                    self._save()
                    self._refresh_event_lists()
                return "break"
        return "break"

    def _drop_on_pack(self, event):
        for path in self._drop_paths(event):
            if path.is_dir():
                target = engine_mod.user_packs_dir() / path.name
                if target.exists():
                    self.status.configure(text=f"pack '{path.name}' already exists", fg=WARN)
                    return "break"
                try:
                    shutil.copytree(path, target)
                except Exception as exc:
                    self.status.configure(text=f"pack copy failed: {exc}", fg=WARN)
                    return "break"
                self._refresh_pack_choices()
                self._use_pack(path.name)
                self.status.configure(text=f"installed pack {path.name}", fg=ACCENT)
                return "break"
        return "break"

    def _install_wav(self, source: Path, sound: str | None = None) -> Path | None:
        """Copy a WAV into the pack's custom folder; assign it when *sound* is given."""
        try:
            custom = self.pack_dir / "custom"
            custom.mkdir(parents=True, exist_ok=True)
            stem = f"{sound}_{source.stem}" if sound else source.stem
            target = custom / f"{stem}.wav"
            counter = 1
            while target.exists():
                target = custom / f"{stem}-{counter}.wav"
                counter += 1
            shutil.copy2(source, target)
            if sound:
                self.settings.setdefault("assign", {})[sound] = f"custom/{target.name}"
                self._save()
                self.engine._settings_at = -10.0
                self.engine._effective_at = -10.0
                self._preview(sound)
            self._refresh_library()
            self._refresh_event_lists()
            self.status.configure(text=f"{target.name} → {sound or 'library'}", fg=ACCENT)
            return target
        except Exception as exc:
            self.status.configure(text=f"copy failed: {exc}", fg=WARN)
            return None

    def _lib_press(self, _event) -> None:
        selection = self.lst_files.curselection()
        self._drag_item = self.lst_files.get(selection[0]) if selection else None

    def _lib_release(self, event) -> None:
        item = self._drag_item
        self._drag_item = None
        if not item:
            return
        widget = self.root.winfo_containing(event.x_root, event.y_root)
        sound = None
        target_widget = widget
        while target_widget is not None:
            sound = getattr(target_widget, "_chirp_sound", None)
            if sound:
                break
            target_widget = getattr(target_widget, "master", None)
        if sound:
            self.settings.setdefault("assign", {})[sound] = f"custom/{item}"
            self._save()
            self.engine._settings_at = -10.0
            self.engine._effective_at = -10.0
            self._preview(sound)
            self._refresh_library()
            return
        if widget is self.lst_events:
            selection = self.lst_events.curselection()
            if selection:
                self.settings["events"][selection[0]]["sound"] = item
                self._save()
                self._refresh_event_lists()

    def _sound_var(self, name: str, key: str):
        return self.row_vars[name][key]

    # ------------------------------------------------------------------- layout

    def _build(self) -> None:
        self._dpi_scaling = self._apply_dpi_scaling()
        self.root.title("chirp — Hermes sounds")
        self.root.configure(bg=BG)
        self._app_icon = None
        self._header_icon = None
        try:
            self._app_icon = tk.PhotoImage(file=str(HERE / "assets" / "chirp-32.png"))
            self.root.iconphoto(True, self._app_icon)
        except Exception:
            self._app_icon = None
        try:
            self._header_icon = tk.PhotoImage(file=str(HERE / "assets" / "chirp-24.png"))
        except Exception:
            self._header_icon = None
        self.root.geometry(self._restore_geometry())
        self.root.minsize(1040, 660)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.option_add("*Font", ("Consolas", 10))

        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TScale", background=PANEL, troughcolor=TROUGH)
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", background=PANEL, foreground=DIM, padding=(14, 6))
        style.map("TNotebook.Tab", background=[("selected", ROW)], foreground=[("selected", ACCENT)])

        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=14, pady=(10, 2))
        if self._header_icon is not None:
            tk.Label(header, image=self._header_icon, bg=BG).pack(side="left", padx=(0, 8))
        tk.Label(header, text="CHIRP", bg=BG, fg=ACCENT, font=("Consolas", 20, "bold")).pack(side="left")
        tk.Label(header, text="  sound layer for Hermes", bg=BG, fg=DIM).pack(side="left", pady=(8, 0))
        self.status = tk.Label(header, text="", bg=BG, fg=DIM, font=("Consolas", 9))
        self.status.pack(side="right")
        self.btn_undo = tk.Button(header, text="UNDO", command=self._undo_last, bg=PANEL,
                                  fg=WARN, relief="flat", padx=8)

        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", padx=14, pady=(2, 6))
        tk.Label(bar, text="PROFILE", bg=BG, fg=DIM).pack(side="left")
        self.v_profile = tk.StringVar(value=str(self.settings.get("active_profile", "default")))
        self.cmb_profile = ttk.Combobox(bar, textvariable=self.v_profile, width=18, state="readonly")
        self.cmb_profile.pack(side="left", padx=6)
        self._tip(self.cmb_profile, "Saved profile: the layer of settings playing right now.")
        self.cmb_profile.bind("<<ComboboxSelected>>", lambda _e: self._load_selected_profile())
        tk.Button(bar, text="SAVE AS…", command=self._save_as, bg=PANEL, fg=ACCENT, relief="flat",
                  padx=10).pack(side="left", padx=4)
        tk.Button(bar, text="DELETE", command=self._delete_profile, bg=PANEL, fg=WARN, relief="flat",
                  padx=10).pack(side="left", padx=4)
        mb = tk.Menubutton(bar, text="PRESETS ▾", bg=PANEL, fg=ACCENT, relief="flat", padx=8,
                           activebackground=ROW, activeforeground=ACCENT)
        presets_menu = tk.Menu(mb, tearoff=0)
        for preset in cs.PROFILE_PRESETS:
            presets_menu.add_command(label=preset, command=lambda n=preset: self._apply_preset(n))
        presets_menu.add_separator()
        presets_menu.add_command(label="Install day plan (morning / day / evening / night)",
                                 command=self._install_day_plan)
        mb.configure(menu=presets_menu)
        mb.pack(side="left", padx=4)
        self.btn_mode = tk.Button(bar, text="", command=self._toggle_mode, bg=PANEL, fg=ACCENT,
                                  relief="flat", padx=8)
        self.btn_mode.pack(side="left", padx=4)
        self._tip(self.btn_mode, "Show every section (effects, library, events) or just the basics.")
        self._tip(self.btn_undo, "Undo the last change made in this panel.")
        self.lbl_auto = tk.Label(bar, text="", bg=BG, fg=DIM, font=("Consolas", 8))
        self.lbl_auto.pack(side="right")

        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        self.lbl_mode_help = tk.Label(self.root, text="", bg=BG, fg=DIM, anchor="w",
                                      font=("Consolas", 9))
        self.lbl_mode_help.pack(fill="x", padx=16, pady=(0, 4))
        self._build_sounds()
        self._build_morph()
        self._build_profiles()
        self._build_library()
        self._build_options()
        self._build_events()
        self._build_alerts()
        self._build_help()
        self._refresh_profiles()
        self._attach_tips(self.root, TIPS_MAP)
        self._hover_buttons(self.root)
        self.tabs.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self.root.bind("<Control-f>", lambda _e: self._focus_search())
        self.root.bind("<Escape>", lambda _e: self._clear_search())
        self._mark_focusable(self.root)
        self._focus_rings(self.tabs)
        self._build_menubar()
        self._bind_shortcuts()
        self.root.bind("<Configure>", self._on_root_configure, add="+")
        for index, title in enumerate(TAB_TITLES):
            try:
                self.tabs.tab(index, text=title)
            except Exception:
                pass
        self._tab_meta = [(self.tabs.nametowidget(tab), self.tabs.tab(tab, "text"))
                          for tab in self.tabs.tabs()]
        self._apply_ui_mode()
        if self._first_run:
            try:
                self.tabs.select(len(TAB_TITLES) - 1)  # Help: the first thing a new user sees
            except tk.TclError:
                pass

            def _first_run_status() -> None:
                # The tab-changed handler fires after this method and overwrites the
                # status line, so set the cue once the event queue has drained.
                try:
                    if self._tab_meta[self.tabs.index(self.tabs.select())][1] == "Help":
                        self.status.configure(
                            text="first run — press PLAY THE TOUR to hear everything", fg=ACCENT)
                except Exception:
                    pass

            self.root.after_idle(_first_run_status)

    def _toggle_mode(self) -> None:
        self.settings["ui_mode"] = "advanced" if str(self.settings.get("ui_mode", "simple")) != "advanced" else "simple"
        self._save()
        self._apply_ui_mode()

    def _apply_ui_mode(self, width: int | None = None) -> None:
        saved_advanced = str(self.settings.get("ui_mode", "simple")) == "advanced"
        width = self.root.winfo_width() if width is None else int(width)
        narrow = width > 1 and width < 1100
        advanced = saved_advanced and not narrow
        self.btn_mode.configure(text="ADVANCED ✓" if saved_advanced else "SIMPLE ✓")
        if saved_advanced and narrow:
            help_text = "Window is narrow — advanced tabs return above 1100 px; showing simple."
        elif advanced:
            help_text = "All sections visible — effects, custom sounds, events and scheduling."
        else:
            help_text = ("Turn sounds on/off, set volume, pick a profile. "
                         "ADVANCED adds effects, custom sounds, events and scheduling.")
        self.lbl_mode_help.configure(text=help_text)
        hidden = []
        user_hidden = {str(title) for title in (self.settings.get("hidden_tabs") or [])}
        # ttk moves the selection itself when the active tab is hidden, so remember
        # what the user was reading BEFORE we hide anything.
        try:
            before_title = self._tab_meta[self.tabs.index(self.tabs.select())][1]
        except Exception:
            before_title = ""
        for index, (frame, title) in enumerate(getattr(self, "_tab_meta", [])):
            path = str(frame)
            is_advanced_tab = index in (1, 3, 4, 5)
            try:
                state = self.tabs.tab(path, "state")
            except tk.TclError:
                state = "hidden"
            if (advanced or not is_advanced_tab) and title not in user_hidden:
                if state == "hidden":
                    try:
                        # Un-hide in place; `insert`/`add` leave the state hidden or reorder.
                        self.tabs.tab(path, state="normal")
                    except tk.TclError:
                        try:
                            self.tabs.add(frame, text=title)
                        except tk.TclError:
                            pass
            else:
                hidden.append(index)
                if state != "hidden":
                    try:
                        self.tabs.hide(path)
                    except tk.TclError:
                        pass
        if hidden:
            try:
                current = self.tabs.index(self.tabs.select())
                after_title = self._tab_meta[current][1]
            except Exception:
                current, after_title = -1, ""
            # Two Tk behaviours to cover: hide() moves the selection on some
            # versions and leaves the hidden tab selected on others.
            if current in hidden or (before_title and after_title != before_title):
                if before_title and before_title not in user_hidden:
                    self._stashed_tab = before_title
                visible = [index for index in range(len(self._tab_meta)) if index not in hidden]
                if visible:
                    try:
                        self.tabs.select(visible[0])
                    except tk.TclError:
                        pass
        else:
            stash = getattr(self, "_stashed_tab", "")
            if stash:
                titles = [title for _, title in getattr(self, "_tab_meta", [])]
                if stash in titles and stash not in user_hidden:
                    try:
                        self.tabs.select(titles.index(stash))
                        self._stashed_tab = ""
                    except tk.TclError:
                        pass
                else:
                    self._stashed_tab = ""

    def _mark_focusable(self, container) -> None:
        """Every interactive control takes keyboard focus; labels stay out of the tab order."""
        for widget in container.winfo_children():
            if isinstance(widget, (tk.Button, tk.Checkbutton, tk.Entry, ttk.Scale, ttk.Combobox)):
                try:
                    widget.configure(takefocus=True)
                except Exception:
                    pass
            self._mark_focusable(widget)

    def _focus_search(self) -> None:
        try:
            self.ent_search.focus_set()
            self.ent_search.selection_range(0, "end")
        except Exception:
            pass

    def _clear_search(self) -> None:
        try:
            if self.v_search.get():
                self.v_search.set("")
        except Exception:
            pass

    def _toggle_tab_hidden(self, index: int) -> None:
        """Hide/show one module from View > Sections; at least one stays visible."""
        meta = getattr(self, "_tab_meta", [])
        if not (0 <= index < len(meta)):
            return
        title = meta[index][1]
        hidden = set(self.settings.get("hidden_tabs") or [])
        if title in hidden:
            hidden.discard(title)
        else:
            if len(hidden) >= len(meta) - 1:
                self.status.configure(text="keep at least one section visible", fg=WARN)
                if hasattr(self, "tab_visible_vars"):
                    self.tab_visible_vars[index].set(True)
                return
            hidden.add(title)
        self.settings["hidden_tabs"] = sorted(hidden)
        self._save()
        if hasattr(self, "tab_visible_vars"):
            self.tab_visible_vars[index].set(title not in hidden)
        self._apply_ui_mode()
        self.status.configure(text=f"section {'hidden' if title in hidden else 'shown'}: {title}", fg=DIM)

    def _on_tab_changed(self, _event=None) -> None:
        """Visible cue on every tab switch instead of a silent jump."""
        try:
            index = self.tabs.index(self.tabs.select())
            title = TAB_TITLES[index]
        except Exception:
            return
        self.status.configure(text=f"section: {title}", fg=DIM)

    def _hover_buttons(self, container) -> None:
        """Colour transition on button hover (no motion, reduce-motion safe)."""
        for widget in container.winfo_children():
            if isinstance(widget, tk.Button):
                try:
                    normal = widget.cget("bg")
                except Exception:
                    normal = ""
                if normal:
                    widget.bind("<Enter>", lambda _e, w=widget, b=normal: w.configure(bg=HOVER), add="+")
                    widget.bind("<Leave>", lambda _e, w=widget, b=normal: w.configure(bg=b), add="+")
            self._hover_buttons(widget)

    def _schedule_search(self) -> None:
        """Debounce row rebuilds while typing in SEARCH."""
        pending = getattr(self, "_search_after", None)
        if pending is not None:
            try:
                self.root.after_cancel(pending)
            except Exception:
                pass
        self._search_after = self.root.after(140, self._render_rows)

    def _build_menubar(self) -> None:
        menubar = tk.Menu(self.root)
        view = tk.Menu(menubar, tearoff=0)
        for index, name in enumerate(("SOUNDS", "MORPH", "PROFILES", "LIBRARY", "OPTIONS", "EVENTS", "ALERTS", "HELP")):
            view.add_command(label=name.title(), command=lambda i=index: self.tabs.select(i))
        view.add_separator()
        modules = tk.Menu(view, tearoff=0)
        hidden = set(self.settings.get("hidden_tabs") or [])
        self.tab_visible_vars = []
        for index, title in enumerate(TAB_TITLES):
            var = tk.BooleanVar(value=title not in hidden)
            self.tab_visible_vars.append(var)
            modules.add_checkbutton(label=title, variable=var,
                                    command=lambda i=index: self._toggle_tab_hidden(i))
        view.add_cascade(label="Sections", menu=modules)
        bird = tk.Menu(view, tearoff=0)
        for label, preset in (("Tiny  0.15", "tiny"), ("Small  0.22", "small"),
                              ("Medium  0.33", "medium"), ("Large  0.50", "large"),
                              ("XL  0.80", "xl")):
            bird.add_command(label=label, command=lambda p=preset: self._bird_size(p))
        bird.add_separator()
        bird.add_command(label="Show bird", command=lambda: self._bird_visibility(True))
        bird.add_command(label="Hide bird", command=lambda: self._bird_visibility(False))
        view.add_cascade(label="Bird", menu=bird)
        menubar.add_cascade(label="View", menu=view)
        panel_menu = tk.Menu(menubar, tearoff=0)
        panel_menu.add_command(label="Reload settings", command=self._apply_to_ui)
        panel_menu.add_command(label="Open plugin folder", command=self._open_folder)
        panel_menu.add_separator()
        panel_menu.add_command(label="Quit", command=self._on_close)
        menubar.add_cascade(label="Panel", menu=panel_menu)
        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="Play the tour", command=self._play_tour)
        help_menu.add_command(label="Get more packs…", command=self._open_pack_browser)
        help_menu.add_separator()
        help_menu.add_command(label="About chirp", command=lambda: messagebox.showinfo(
            "chirp", f"chirp {_plugin_version()} — sound layer for Hermes\n\n"
                     "Profiles, morpher, library, alerts, events.\n"
                     "Hover any control for an explanation; right-click a sound row for quick actions."))
        menubar.add_cascade(label="Help", menu=help_menu)
        self.root.configure(menu=menubar)

    # ------------------------------------------------------------------ window

    def _apply_dpi_scaling(self) -> float:
        """Set Tk scaling from the real screen DPI (96 dpi gives the usual 1.333)."""
        try:
            dpi = float(self.root.winfo_fpixels("1i"))
        except Exception:
            return 1.0
        factor = max(1.0, min(2.5, dpi / 72.0))
        try:
            self.root.tk.call("tk", "scaling", factor)
        except Exception:
            pass
        return factor

    def _restore_geometry(self) -> str:
        """Saved window geometry when it is still on screen; otherwise the opening size."""
        match = re.match(r"^(\d{3,5})x(\d{3,5})\+(-?\d+)\+(-?\d+)$",
                         str(self.settings.get("window_geometry") or ""))
        if match:
            width, height, x, y = (int(part) for part in match.groups())
            if width >= 1040 and height >= 660:
                try:
                    screen_w = self.root.winfo_screenwidth()
                    screen_h = self.root.winfo_screenheight()
                    if -50 < x < screen_w - 200 and -50 < y < screen_h - 200:
                        return f"{width}x{height}+{x}+{y}"
                except Exception:
                    pass
        return "1180x780"

    def _save_geometry(self) -> None:
        try:
            self.settings["window_geometry"] = self.root.geometry()
        except Exception:
            pass

    def _on_close(self) -> None:
        self._save_geometry()
        try:
            self._flush_save()
        except Exception:
            pass
        for attr in ("_save_timer", "_resize_after", "_pack_pump_id", "_alerts_after", "_undo_timer", "_search_after", "_tab_after"):
            pending = getattr(self, attr, None)
            if pending is not None:
                try:
                    self.root.after_cancel(pending)
                except Exception:
                    pass
                setattr(self, attr, None)
        self.root.destroy()

    # ------------------------------------------------------- tab deep links

    def select_tab(self, name: str) -> bool:
        """Select a tab by its visible title; the tray passes PROFILES, ALERTS, …"""
        wanted = str(name or "").strip().upper()
        if not wanted:
            return False
        for tab_id in self.tabs.tabs():
            if str(self.tabs.tab(tab_id, "text") or "").upper() != wanted:
                continue
            if self.tabs.tab(tab_id, "state") == "hidden":
                self.tabs.tab(tab_id, state="normal")
            self.tabs.select(tab_id)
            return True
        return False

    def _listen_for_tab_requests(self, guard: socket.socket) -> None:
        """A second `chirp_panel.py --tab X` connects here instead of opening a window."""
        self._tab_guard = guard
        self._tab_requests: queue.Queue = queue.Queue()

        def accept_loop() -> None:
            while True:
                try:
                    connection, _address = guard.accept()
                except OSError:
                    return
                try:
                    payload = connection.recv(64).decode("utf-8", "replace").strip()
                    if payload:
                        self._tab_requests.put(payload)
                except OSError:
                    pass
                finally:
                    try:
                        connection.close()
                    except Exception:
                        pass

        threading.Thread(target=accept_loop, name="chirp-panel-tabs", daemon=True).start()
        self._pump_tab_requests()

    def _pump_tab_requests(self) -> None:
        try:
            while True:
                name = self._tab_requests.get_nowait()
                if not self.select_tab(name):
                    self.status.configure(text=f"no tab named {name}", fg=WARN)
        except queue.Empty:
            pass
        except Exception as exc:
            _log(f"tab request failed: {exc}")
        try:
            self._tab_after = self.root.after(350, self._pump_tab_requests)
        except Exception:
            self._tab_after = None

    def _on_root_configure(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.root:
            return
        if not getattr(self, "_tab_meta", None):
            return
        pending = getattr(self, "_resize_after", None)
        if pending is not None:
            try:
                self.root.after_cancel(pending)
            except Exception:
                pass
        self._resize_after = self.root.after(160, self._apply_ui_mode)

    def _focus_rings(self, container) -> None:
        """Give keyboard focus a visible teal ring on the classic Tk controls."""
        for widget in container.winfo_children():
            try:
                if widget.winfo_class() in {"Button", "Entry", "Checkbutton", "Spinbox",
                                            "Listbox", "Text"}:
                    widget.configure(highlightthickness=1, highlightcolor=ACCENT,
                                     highlightbackground=ROW)
                    if widget.winfo_class() not in {"Listbox", "Text"}:
                        widget.configure(takefocus=True)
            except Exception:
                pass
            self._focus_rings(widget)

    def _bind_shortcuts(self) -> None:
        for index in range(len(TAB_TITLES)):
            self.root.bind_all(f"<Control-Key-{index + 1}>",
                               self._shortcut(lambda i=index: self.tabs.select(i)))
        self.root.bind_all("<F1>", self._shortcut(lambda: self.tabs.select(len(TAB_TITLES) - 1)))
        self.root.bind_all("<Control-s>", self._shortcut(self._flush_save))
        self.root.bind_all("<Control-t>", self._shortcut(self._test_all))
        self.root.bind_all("<Control-m>", self._shortcut(self._toggle_enabled))

    def _shortcut(self, action):
        def run(_event=None):
            try:
                action()
            except Exception:
                _log(traceback.format_exc())
            return "break"
        return run

    def _toggle_enabled(self) -> None:
        value = not bool(self.settings.get("enabled", True))
        try:
            self.v_enabled.set(value)
        except Exception:
            pass
        self._set("enabled", value)
        self.status.configure(text="sound on" if value else "sound muted", fg=ACCENT)

    # --------------------------------------------------------------- tab: sounds

    def _build_sounds(self) -> None:
        tab = tk.Frame(self.tabs, bg=BG)
        self.tabs.add(tab, text="SOUNDS")

        self.master_section = Collapsible(tab, "MASTER", key="sounds_master", panel=self)
        self.master_section.frame.pack(fill="x", pady=(8, 4))
        master = self.master_section.body

        self.v_enabled = tk.BooleanVar(value=bool(self.settings.get("enabled", True)))
        tk.Checkbutton(master, text="ENABLED", variable=self.v_enabled,
                       command=lambda: self._set("enabled", bool(self.v_enabled.get())),
                       bg=PANEL, fg=TEXT, selectcolor=CHECK_BG, activebackground=PANEL,
                       activeforeground=ACCENT, font=("Consolas", 10, "bold"),
                       highlightthickness=0, bd=0).grid(row=0, column=0, padx=10, pady=6, sticky="w")

        _label(master, "ALL VOLUME").grid(row=0, column=1, padx=(12, 4))
        self.v_volume = tk.DoubleVar(value=float(self.settings.get("volume", 0.6)) * 100)
        self.scale_volume = ttk.Scale(master, from_=0, to=100, variable=self.v_volume, length=200,
                                      command=lambda _v: self._slider_volume())
        self.scale_volume.grid(row=0, column=2, padx=4)
        self._tip(self.scale_volume, "Master volume for every sound. Rows scale on top of this.")
        self.lbl_volume = _label(master, "", ACCENT)
        self.lbl_volume.grid(row=0, column=3, padx=(2, 12))

        _label(master, "GAP BETWEEN SOUNDS").grid(row=0, column=4, padx=(12, 4))
        self.v_gap = tk.IntVar(value=int(self.settings.get("min_gap_ms", 90)))
        self.spn_gap = tk.Spinbox(master, from_=0, to=2000, increment=10, width=6, textvariable=self.v_gap,
                                  command=lambda: self._set("min_gap_ms", int(self.v_gap.get())),
                                  bg=ROW, fg=TEXT, insertbackground=TEXT, buttonbackground=ROW,
                                  relief="flat")
        self.spn_gap.grid(row=0, column=5, sticky="w", padx=(0, 10))
        self._tip(self.spn_gap, "Smallest gap between any two sounds, in milliseconds.")

        _label(master, "SET EVERY SOUND").grid(row=1, column=0, padx=10, pady=(0, 6), sticky="w")
        self.v_all_level = tk.DoubleVar(value=100.0)
        ttk.Scale(master, from_=0, to=100, variable=self.v_all_level, length=200).grid(
            row=1, column=1, columnspan=2, sticky="w", padx=(4, 4), pady=(0, 6))
        tk.Button(master, text="APPLY", command=self._apply_all_level, bg=ROW, fg=ACCENT,
                  relief="flat", padx=8).grid(row=1, column=3, sticky="w", pady=(0, 6))

        _label(master, "WHERE TO PLAY").grid(row=1, column=4, sticky="w", pady=(0, 6))
        self.v_surfaces = tk.StringVar(value=",".join(self.settings.get("surfaces", ["cli", "tui", "desktop"])))
        self.ent_surfaces = tk.Entry(master, textvariable=self.v_surfaces, bg=ROW, fg=TEXT,
                                     insertbackground=TEXT, relief="flat", width=18)
        self.ent_surfaces.grid(row=1, column=5, sticky="w", pady=(0, 6))
        self._tip(self.ent_surfaces, "Which Hermes surfaces get sound: cli, tui, local, desktop, telegram…")
        self.v_surfaces.trace_add("write", lambda *_: self._set(
            "surfaces", [p for p in (re.sub(r"[^a-z0-9_-]", "", t.strip().lower())
                                     for t in self.v_surfaces.get().split(",")) if p] or ["cli"]))

        _label(master, "SOUND SET").grid(row=1, column=6, padx=(12, 2), sticky="w", pady=(0, 6))
        self.v_pack = tk.StringVar(value=str(self.settings.get("pack", "default")))
        self.cmb_pack = tk.OptionMenu(master, self.v_pack, *(engine_mod.list_packs() or ["default"]),
                                      command=self._use_pack)
        self.cmb_pack.configure(bg=ROW, fg=TEXT, activebackground=PANEL, activeforeground=ACCENT,
                                relief="flat", highlightthickness=0, width=14)
        self.cmb_pack.grid(row=1, column=7, sticky="w", padx=(0, 10), pady=(0, 6))
        self._tip(self.cmb_pack, "Which folder of WAVs is playing. Packs live under sounds/.")

        self.v_think = tk.BooleanVar(value=bool(self.settings.get("think_sounds", False)))
        tk.Checkbutton(master, text="THINKING TICK", variable=self.v_think,
                       command=lambda: self._set("think_sounds", bool(self.v_think.get())),
                       bg=PANEL, fg=TEXT, selectcolor=CHECK_BG, activebackground=PANEL,
                       activeforeground=ACCENT, font=("Consolas", 9),
                       highlightthickness=0, bd=0).grid(row=2, column=0, padx=10, pady=(0, 6), sticky="w")
        tk.Label(master, text="a soft tick when a reply starts streaming (off by default)",
                 bg=PANEL, fg=DIM, font=("Consolas", 8)).grid(row=2, column=1, columnspan=3,
                                                              sticky="w", padx=(4, 0), pady=(0, 6))

        head = tk.Frame(tab, bg=BG)
        head.pack(fill="x", pady=(6, 0))
        for text, width in (("SOUND", 17), ("ON", 4), ("LEVEL", 22), ("LENGTH", 22), ("GAP", 7), ("", 4)):
            tk.Label(head, text=text, bg=BG, fg=DIM, width=width, anchor="w",
                     font=("Consolas", 9)).pack(side="left", padx=2)

        filt = tk.Frame(tab, bg=BG)
        filt.pack(fill="x", pady=(4, 0))
        tk.Label(filt, text="SHOW", bg=BG, fg=DIM).pack(side="left")
        self.v_filter = tk.StringVar(value="all")
        self.cmb_filter = ttk.Combobox(filt, textvariable=self.v_filter, state="readonly", width=16,
                                       values=["all", "tools only", "turn & session", "customised only"])
        self.cmb_filter.pack(side="left", padx=4)
        self._tip(self.cmb_filter, "Filter the list: all sounds, tools only, turn/session, or customised.")
        self.v_filter.trace_add("write", lambda *_: self._render_rows())
        tk.Label(filt, text="SEARCH", bg=BG, fg=DIM).pack(side="left", padx=(10, 2))
        self.v_search = tk.StringVar(value="")
        self.ent_search = tk.Entry(filt, textvariable=self.v_search, width=16, bg=ROW, fg=TEXT,
                                   insertbackground=TEXT, relief="flat")
        self.ent_search.pack(side="left")
        self._tip(self.ent_search, "Type part of a sound name to narrow the list (Ctrl+F).")
        self.v_search.trace_add("write", lambda *_: self._schedule_search())
        tk.Label(filt, text="SORT", bg=BG, fg=DIM).pack(side="left", padx=(10, 2))
        self.v_sort = tk.StringVar(value=str(self.settings.get("sound_sort", "name")))
        self.cmb_sort = ttk.Combobox(filt, textvariable=self.v_sort, state="readonly", width=18,
                                     values=list(SORT_MODES))
        self.cmb_sort.pack(side="left", padx=4)
        self._tip(self.cmb_sort, "Order the rows: name, level, length, gap or enabled-first.")
        self.v_sort.trace_add("write", lambda *_: self._sort_changed())

        outer = tk.Frame(tab, bg=BG)
        outer.pack(fill="both", expand=True)
        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0)
        bar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        self.rows_frame = tk.Frame(canvas, bg=BG)
        self.rows_frame.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=self.rows_frame, anchor="nw")
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        self._render_rows()
        self._refresh_volume_labels()

        foot = tk.Frame(tab, bg=BG)
        foot.pack(fill="x", pady=6)
        tk.Button(foot, text="TEST ALL", command=self._test_all, bg=PANEL, fg=ACCENT,
                  relief="flat", padx=12, font=("Consolas", 10, "bold")).pack(side="left")
        tk.Button(foot, text="RESET", command=self._reset, bg=PANEL, fg=WARN, relief="flat",
                  padx=10).pack(side="left", padx=8)
        tk.Label(foot, text=str(self.path), bg=BG, fg=DIM, font=("Consolas", 8)).pack(side="right")

    def _slider_volume(self) -> None:
        value = round(float(self.v_volume.get()) / 100.0, 2)
        self.settings["volume"] = value
        self.lbl_volume.configure(text=f"{int(value * 100)}%")
        self._save()

    def _refresh_volume_labels(self) -> None:
        self.lbl_volume.configure(text=f"{int(float(self.v_volume.get()))}%")

    def _apply_all_level(self) -> None:
        value = round(float(self.v_all_level.get()) / 100.0, 2)
        for name, row in self.row_vars.items():
            row["level"].set(value * 100)
            self.settings.setdefault("per_sound", {}).setdefault(name, {})["volume"] = value
        self._save()
        self.status.configure(text=f"all levels set to {int(value * 100)}%", fg=ACCENT)

    def _render_rows(self) -> None:
        for child in self.rows_frame.winfo_children():
            child.destroy()
        self.row_vars = {}
        for index, (name, _hint) in enumerate(self._sorted_sounds()):
            if not self._row_visible(name, _hint):
                continue
            cfg = cs.sound_cfg(self.settings, name)
            bg = ROW if index % 2 == 0 else PANEL
            row = tk.Frame(self.rows_frame, bg=bg)
            row.pack(fill="x", pady=1)
            row._chirp_sound = name
            name_label = tk.Label(row, text=name, bg=bg, fg=TEXT, width=17, anchor="w",
                                  font=("Consolas", 10, "bold"))
            name_label.pack(side="left", padx=(8, 2))
            self._bind_drop(row, lambda e, n=name: self._drop_on_sound(e, n))
            self._bind_drop(name_label, lambda e, n=name: self._drop_on_sound(e, n))
            on = tk.BooleanVar(value=cfg["enabled"])
            tk.Checkbutton(row, variable=on, bg=bg, selectcolor=CHECK_BG, activebackground=bg,
                           highlightthickness=0, bd=0,
                           command=lambda n=name: self._toggle_sound(n)).pack(side="left", padx=2)

            level = tk.DoubleVar(value=cfg["volume"] * 100)
            ttk.Scale(row, from_=0, to=100, variable=level, length=150,
                      command=lambda _v, n=name: self._level_changed(n)).pack(side="left", padx=6)
            level_label = tk.Label(row, text=f"{int(cfg['volume'] * 100)}%", bg=bg, fg=DIM, width=4)
            level_label.pack(side="left")
            level.trace_add("write", lambda *_a, v=level, lbl=level_label: lbl.configure(
                text=f"{int(float(v.get()))}%"))

            dur = self.durations.get(name, 300)
            trim = tk.DoubleVar(value=100.0 if cfg["trim_ms"] <= 0 else 100.0 * cfg["trim_ms"] / max(dur, 1))
            ttk.Scale(row, from_=5, to=100, variable=trim, length=150,
                      command=lambda _v, n=name: self._trim_changed(n)).pack(side="left", padx=6)
            trim_label = tk.Label(row, text="", bg=bg, fg=DIM, width=7)
            trim_label.pack(side="left")

            def _trim_text(t=trim, d=dur, lbl=trim_label):
                pct = float(t.get())
                lbl.configure(text="full" if pct >= 99.5 else f"{int(d * pct / 100)}ms")
            trim.trace_add("write", lambda *_a, f=_trim_text: f())
            _trim_text()

            gap = tk.IntVar(value=cfg["gap_ms"])
            tk.Spinbox(row, from_=0, to=5000, increment=10, width=5, textvariable=gap,
                       command=lambda n=name: self._gap_changed(n), bg=bg, fg=TEXT,
                       insertbackground=TEXT, buttonbackground=bg, relief="flat").pack(side="left", padx=6)
            tk.Button(row, text="▶", command=lambda n=name: self._preview(n), bg=bg, fg=ACCENT,
                      relief="flat", activebackground=bg, activeforeground=ACCENT,
                      font=("Consolas", 11, "bold")).pack(side="left", padx=4)
            self.row_vars[name] = {"on": on, "level": level, "trim": trim, "gap": gap}
            self._attach_row_tips(row, name)
            row.bind("<Button-3>", lambda e, n=name: self._row_menu(e, n))
            name_label.bind("<Button-3>", lambda e, n=name: self._row_menu(e, n))

    def _sort_changed(self) -> None:
        self.settings["sound_sort"] = str(self.v_sort.get())
        self._save()
        self._render_rows()

    def _sorted_sounds(self) -> list[tuple[str, str]]:
        sounds = list(cs.SOUNDS)
        mode = str(getattr(self, "v_sort", None).get() if getattr(self, "v_sort", None) else "name")

        def cfg(name: str) -> dict:
            return cs.sound_cfg(self.settings, name)

        if mode == "level (high first)":
            return sorted(sounds, key=lambda item: cfg(item[0])["volume"], reverse=True)
        if mode == "length (longest first)":
            return sorted(sounds, key=lambda item: self.durations.get(item[0], 0), reverse=True)
        if mode == "gap (longest first)":
            return sorted(sounds, key=lambda item: cfg(item[0])["gap_ms"], reverse=True)
        if mode == "enabled first":
            return sorted(sounds, key=lambda item: (not cfg(item[0])["enabled"], item[0]))
        return sounds

    def _row_menu(self, event, name: str) -> None:
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label=f"Play {name}", command=lambda: self._preview(name))
        menu.add_command(label="Replace with a WAV…", command=lambda: self._replace_sound(name))
        menu.add_command(label="Reset to default", command=lambda: self._reset_sound(name))
        menu.add_separator()
        cfg = cs.sound_cfg(self.settings, name)
        menu.add_command(label="Mute" if cfg["enabled"] else "Unmute",
                         command=lambda: self._menu_toggle(name))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _replace_sound(self, name: str) -> None:
        source = filedialog.askopenfilename(filetypes=[("WAV", "*.wav")])
        if source:
            self._install_wav(Path(source), sound=name)

    def _reset_sound(self, name: str) -> None:
        (self.settings.get("assign") or {}).pop(name, None)
        (self.settings.get("per_sound") or {}).pop(name, None)
        self._save()
        self._render_rows()
        self.status.configure(text=f"{name} reset to default", fg=ACCENT)

    def _menu_toggle(self, name: str) -> None:
        cfg = cs.sound_cfg(self.settings, name)
        self.settings.setdefault("per_sound", {}).setdefault(name, {})["enabled"] = not cfg["enabled"]
        self._save()
        self._render_rows()

    def _toggle_sound(self, name: str) -> None:
        self.settings.setdefault("per_sound", {}).setdefault(name, {})["enabled"] = bool(
            self.row_vars[name]["on"].get())
        self._save()

    def _level_changed(self, name: str) -> None:
        value = round(float(self.row_vars[name]["level"].get()) / 100.0, 2)
        self.settings.setdefault("per_sound", {}).setdefault(name, {})["volume"] = value
        self._save()

    def _trim_changed(self, name: str) -> None:
        pct = float(self.row_vars[name]["trim"].get())
        dur = self.durations.get(name, 300)
        self.settings.setdefault("per_sound", {}).setdefault(name, {})["trim_ms"] = (
            0 if pct >= 99.5 else int(dur * pct / 100))
        self._save()

    def _gap_changed(self, name: str) -> None:
        self.settings.setdefault("per_sound", {}).setdefault(name, {})["gap_ms"] = int(
            self.row_vars[name]["gap"].get())
        self._save()

    def _test_all(self) -> None:
        names = [name for name, _ in cs.SOUNDS]

        def step(i: int) -> None:
            if i >= len(names):
                return
            self._preview(names[i])
            self.root.after(self.durations.get(names[i], 300) + 900, lambda: step(i + 1))
        step(0)

    def _reset(self) -> None:
        if not messagebox.askyesno("chirp", "Reset every sound setting to defaults?"):
            return
        with cs.locked(self.path):
            current = cs.load(self.path)
            fresh = copy.deepcopy(cs.DEFAULTS)
            for key in cs.GLOBAL_KEYS:
                if key in current and key not in ("profiles", "active_profile"):
                    fresh[key] = copy.deepcopy(current[key])
            fresh["profiles"] = copy.deepcopy(current.get("profiles") or {})
            fresh["active_profile"] = "default"
            self.base = fresh
            cs.save(self.path, self.base)
        self._apply_to_ui()
        self.status.configure(text="reset to defaults (profiles kept)", fg=ACCENT)

    def _set(self, key: str, value) -> None:
        self.settings[key] = value
        self._save()

    def _use_pack(self, name: str) -> None:
        """Switch the playing pack: save it, re-read the engine, reload durations and rows."""
        name = str(name or "default")
        self.settings["pack"] = name
        self.v_pack.set(name)
        self._flush_save()  # the engine reads the file, so write now rather than after the debounce
        self.pack_dir = self.engine._pack_dir()
        self.durations = {sound: self._duration(sound) for sound, _ in cs.SOUNDS}
        self._render_rows()
        self._refresh_volume_labels()
        self._refresh_rotation_label()
        self.status.configure(text=f"sound set: {name}", fg=ACCENT)

    def _refresh_pack_choices(self) -> None:
        """Rebuild the SOUND SET dropdown from every packs root."""
        names = engine_mod.list_packs() or ["default"]
        menu = self.cmb_pack["menu"]
        menu.delete(0, "end")
        for name in names:
            menu.add_command(label=name, command=tk._setit(self.v_pack, name, self._use_pack))

    # ---------------------------------------------------------------- tab: morph

    def _build_morph(self) -> None:
        tab = tk.Frame(self.tabs, bg=BG)
        self.tabs.add(tab, text="MORPH")
        morph = self.settings.get("morph") or {}
        self.v_reverse = tk.BooleanVar(value=bool(morph.get("reverse")))
        self.v_override_reverse = tk.BooleanVar(value=False)

        left = tk.Frame(tab, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        left.pack(side="left", fill="both", expand=True, padx=(0, 6), pady=8)
        tk.Label(left, text="EFFECTS FOR EVERY SOUND", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).grid(row=0, column=0, columnspan=3, sticky="w", padx=10, pady=6)
        self._morph_block(left, self.morph_vars, morph, self._global_morph_changed, row0=1)
        tk.Label(left, text="PRESET", bg=PANEL, fg=DIM).grid(row=7, column=0, padx=10, pady=4, sticky="w")
        self.v_morph_preset = tk.StringVar(value="clean")
        ttk.Combobox(left, textvariable=self.v_morph_preset, values=list(MORPH_PRESETS),
                     state="readonly", width=12).grid(row=7, column=1, padx=6, sticky="w")
        tk.Button(left, text="APPLY", command=self._apply_morph_preset, bg=ROW, fg=ACCENT,
                  relief="flat", padx=8).grid(row=7, column=2, sticky="w")
        tk.Checkbutton(left, text="REVERSE", variable=self.v_reverse, bg=PANEL, fg=TEXT,
                       selectcolor=ROW, activebackground=PANEL,
                       command=self._global_morph_changed).grid(row=8, column=0, padx=10, pady=4, sticky="w")
        tk.Button(left, text="SURPRISE ME", command=self._randomize_morph, bg=ROW, fg=ACCENT,
                  relief="flat", padx=10).grid(row=9, column=0, padx=10, pady=8, sticky="w")
        tk.Button(left, text="RESET MORPH", command=self._reset_morph, bg=ROW, fg=WARN,
                  relief="flat", padx=10).grid(row=9, column=1, padx=4, pady=8, sticky="w")

        right = tk.Frame(tab, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        right.pack(side="left", fill="both", expand=True, pady=8)
        tk.Label(right, text="EFFECTS FOR ONE SOUND", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).grid(row=0, column=0, columnspan=3, sticky="w", padx=10, pady=6)
        self.v_override_sound = tk.StringVar(value=cs.SOUNDS[0][0])
        ttk.Combobox(right, textvariable=self.v_override_sound, values=[n for n, _ in cs.SOUNDS],
                     state="readonly", width=16).grid(row=1, column=0, padx=10, sticky="w")
        tk.Button(right, text="LOAD", command=self._load_override, bg=ROW, fg=TEXT,
                  relief="flat", padx=8).grid(row=1, column=1, padx=4, sticky="w")
        self._morph_block(right, self.override_vars, {}, self._override_changed, row0=2)
        tk.Checkbutton(right, text="REVERSE", variable=self.v_override_reverse, bg=PANEL, fg=TEXT,
                       selectcolor=ROW, activebackground=PANEL,
                       command=self._override_changed).grid(row=9, column=0, padx=10, pady=4, sticky="w")
        tk.Button(right, text="CLEAR OVERRIDE", command=self._clear_override, bg=ROW, fg=WARN,
                  relief="flat", padx=10).grid(row=10, column=0, padx=10, pady=8, sticky="w")
        tk.Button(right, text="SAVE AS NEW SOUND…", command=self._bake, bg=ROW, fg=ACCENT,
                  relief="flat", padx=10).grid(row=10, column=1, padx=4, pady=8, sticky="w")

        self._load_override()

    def _morph_block(self, parent, store: dict, values: dict, callback, row0: int = 1) -> None:
        for i, (key, label, lo, hi, unit) in enumerate(cs.MORPH_SLIDERS):
            _label(parent, label, bg=parent["bg"]).grid(row=row0 + i, column=0, sticky="w", padx=10, pady=2)
            var = store.get(key) or tk.DoubleVar(value=float(values.get(key, cs.DEFAULTS["morph"][key])))
            store[key] = var
            ttk.Scale(parent, from_=lo, to=hi, variable=var, length=190,
                      command=lambda _v: callback()).grid(row=row0 + i, column=1, padx=6, pady=2)
            lbl = tk.Label(parent, text="", bg=parent["bg"], fg=DIM, width=8)
            lbl.grid(row=row0 + i, column=2, padx=(0, 10))

            def refresh(v=var, l=lbl, u=unit, k=key):
                val = float(v.get())
                l.configure(text=(f"{val:.0f} {u}" if u in ("st", "bit", "ct") else f"{val:.2f} {u}"))
            var.trace_add("write", lambda *_a, f=refresh: f())
            refresh()

    def _morph_values(self, store: dict, reverse_var) -> dict:
        return {
            "pitch": round(float(store["pitch"].get()), 2),
            "tape": round(float(store["tape"].get()), 2),
            "crush": int(float(store["crush"].get())),
            "echo": round(float(store["echo"].get()), 2),
            "wobble": round(float(store["wobble"].get()), 2),
            "humanise": round(float(store["humanise"].get()), 1),
            "reverse": bool(reverse_var.get()),
        }

    def _global_morph_changed(self) -> None:
        self.settings["morph"] = self._morph_values(self.morph_vars, self.v_reverse)
        self._save()

    def _override_changed(self) -> None:
        name = self.v_override_sound.get()
        self.settings.setdefault("per_sound_morph", {})[name] = self._morph_values(
            self.override_vars, self.v_override_reverse)
        self._save()

    def _load_override(self) -> None:
        name = self.v_override_sound.get()
        current = (self.settings.get("per_sound_morph") or {}).get(name) or {}
        base = dict(cs.DEFAULTS["morph"])
        base.update(self.settings.get("morph") or {})
        base.update(current)
        for key, var in self.override_vars.items():
            var.set(float(base.get(key, cs.DEFAULTS["morph"][key])))
        self.v_override_reverse.set(bool(base.get("reverse", False)))

    def _clear_override(self) -> None:
        name = self.v_override_sound.get()
        (self.settings.get("per_sound_morph") or {}).pop(name, None)
        self._load_override()
        self._save()

    def _randomize_morph(self) -> None:
        import random
        picks = {
            "pitch": random.choice([-12, -7, -5, -2, 0, 2, 5, 7, 12]),
            "tape": round(random.choice([0.5, 0.75, 1.0, 1.25, 1.5, 2.0]), 2),
            "crush": random.choice([4, 6, 8, 10, 12, 16]),
            "echo": round(random.choice([0.0, 0.2, 0.35, 0.5, 0.7]), 2),
            "wobble": round(random.choice([0.0, 0.2, 0.4, 0.7]), 2),
            "humanise": random.choice([0, 10, 25, 50]),
        }
        for key, value in picks.items():
            self.morph_vars[key].set(value)
        self.v_reverse.set(random.random() < 0.25)
        self._global_morph_changed()
        self.status.configure(text="morph randomized", fg=ACCENT)

    def _reset_morph(self) -> None:
        for key, value in cs.DEFAULTS["morph"].items():
            if key != "reverse":
                self.morph_vars[key].set(float(value))
        self.v_reverse.set(False)
        self._global_morph_changed()

    def _apply_morph_preset(self) -> None:
        preset = MORPH_PRESETS.get(self.v_morph_preset.get())
        if not preset:
            return
        for key, value in preset.items():
            if key == "reverse":
                continue
            self.morph_vars[key].set(float(value))
        self.v_reverse.set(bool(preset.get("reverse", False)))
        self._global_morph_changed()
        self.status.configure(text=f"morph preset: {self.v_morph_preset.get()}", fg=ACCENT)

    def _bake(self) -> None:
        name = self.v_override_sound.get()
        values = self._morph_values(self.override_vars, self.v_override_reverse)
        src = self.engine._stem_path(name)
        try:
            frames, rate = engine_mod._read_trimmed(src, 0)
            out = chirp_dsp.morph(frames, rate, pitch=values["pitch"], tape=values["tape"],
                                  reverse=values["reverse"], crush=values["crush"],
                                  echo=values["echo"], wobble=values["wobble"])
            custom = self.pack_dir / "custom"
            custom.mkdir(parents=True, exist_ok=True)
            target = custom / f"{name}_morph.wav"
            with wave.open(str(target), "wb") as writer:
                writer.setnchannels(1)
                writer.setsampwidth(2)
                writer.setframerate(rate)
                writer.writeframes(out)
            self.settings.setdefault("assign", {})[name] = f"custom/{target.name}"
            self._save()
            self._refresh_library()
            self.status.configure(text=f"baked {target.name}", fg=ACCENT)
        except Exception as exc:
            messagebox.showerror("chirp", f"bake failed: {exc}")

    # ------------------------------------------------------------- tab: profiles

    def _build_profiles(self) -> None:
        tab = tk.Frame(self.tabs, bg=BG)
        self.tabs.add(tab, text="PROFILES")

        left = tk.Frame(tab, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        left.pack(side="left", fill="both", expand=True, padx=(0, 6), pady=8)
        tk.Label(left, text="YOUR PROFILES", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).pack(anchor="w", padx=10, pady=6)
        self.lst_profiles = tk.Listbox(left, bg=ROW, fg=TEXT, selectbackground=SELECT_BG,
                                       relief="flat", height=12, highlightthickness=0)
        self.lst_profiles.pack(fill="both", expand=True, padx=10, pady=(0, 6))
        tk.Button(left, text="DUPLICATE SELECTED", command=self._duplicate_profile, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).pack(anchor="w", padx=10, pady=(0, 6))
        self._bind_drop(self.lst_profiles, self._drop_on_profiles)

        preset_row = tk.Frame(left, bg=PANEL)
        preset_row.pack(fill="x", padx=10, pady=(0, 4))
        tk.Label(preset_row, text="PRESET", bg=PANEL, fg=DIM).pack(side="left")
        self.v_preset_name = tk.StringVar(value="focus")
        ttk.Combobox(preset_row, textvariable=self.v_preset_name, state="readonly", width=14,
                     values=list(cs.PROFILE_PRESETS)).pack(side="left", padx=4)
        tk.Button(preset_row, text="INSTALL", command=self._install_profile_preset,
                  bg=ROW, fg=ACCENT, relief="flat", padx=8).pack(side="left")
        tk.Button(left, text="INSTALL DAY PLAN (morning / day / evening / night)",
                  command=self._install_day_plan, bg=ROW, fg=ACCENT, relief="flat",
                  padx=8).pack(anchor="w", padx=10, pady=(0, 8))

        right_section = Collapsible(tab, "SWITCH BY TIME OF DAY", key="profiles_auto", panel=self)
        right_section.frame.pack(side="left", fill="both", expand=True, pady=8)
        right = right_section.body
        tk.Label(right, text="RULES", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).pack(anchor="w", padx=10, pady=6)
        self.auto_frame = tk.Frame(right, bg=PANEL)
        self.auto_frame.pack(fill="x", padx=10)
        tk.Button(right, text="ADD RULE", command=self._add_auto_rule, bg=ROW, fg=ACCENT,
                  relief="flat", padx=10).pack(anchor="w", padx=10, pady=6)
        tk.Label(right, text="Windows wrap past midnight; first match wins.",
                 bg=PANEL, fg=DIM, font=("Consolas", 8)).pack(anchor="w", padx=10)
        tk.Button(right, text="EXPORT…", command=self._export, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).pack(anchor="w", padx=10, pady=(14, 4))
        tk.Button(right, text="IMPORT…", command=self._import, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).pack(anchor="w", padx=10)

    def _refresh_profiles(self) -> None:
        self.lst_profiles.delete(0, "end")
        for name in sorted((self.settings.get("profiles") or {})):
            self.lst_profiles.insert("end", name)
        names = ["default"] + sorted((self.settings.get("profiles") or {}))
        self.cmb_profile.configure(values=names)
        self.cmb_profile.set(str(self.settings.get("active_profile", "default")))
        for child in self.auto_frame.winfo_children():
            child.destroy()
        for index, rule in enumerate(self.settings.get("auto_profiles") or []):
            row = tk.Frame(self.auto_frame, bg=PANEL)
            row.pack(fill="x", pady=1)
            for key, width in (("from", 6), ("to", 6), ("profile", 16)):
                var = tk.StringVar(value=str(rule.get(key, "")))
                tk.Entry(row, textvariable=var, width=width, bg=ROW, fg=TEXT, insertbackground=TEXT,
                         relief="flat").pack(side="left", padx=2)
                var.trace_add("write", lambda *_a, r=rule, k=key, v=var: self._auto_rule_changed(r, k, v))
            tk.Button(row, text="×", command=lambda r=rule: self._remove_auto_rule(r), bg=PANEL,
                      fg=WARN, relief="flat", padx=6).pack(side="left")
        auto = cs.auto_profile_for(self.settings)
        self.lbl_auto.configure(text=f"auto: {auto}" if auto else "auto: —")

    def _auto_rule_changed(self, rule: dict, key: str, var: tk.StringVar) -> None:
        rule[key] = var.get().strip()
        self._save()

    def _add_auto_rule(self) -> None:
        self.settings.setdefault("auto_profiles", []).append({"from": "22:00", "to": "07:00", "profile": "night"})
        self._save()
        self._refresh_profiles()

    def _remove_auto_rule(self, rule: dict) -> None:
        rules = self.settings.get("auto_profiles") or []
        if rule in rules:
            rules.remove(rule)
        self._save()
        self._refresh_profiles()

    def _save_as(self) -> None:
        name = _ask("Save profile as", "name")
        if not name:
            return
        name = name.strip()
        # A profile is a full snapshot of the effective values; the base layer is untouched.
        self.settings.setdefault("profiles", {})[name] = cs.snapshot(self.settings)
        self.settings["active_profile"] = name
        self._flush_save()
        self._apply_to_ui()
        self.status.configure(text=f"saved profile: {name}", fg=ACCENT)

    def _duplicate_profile(self) -> None:
        selection = self.lst_profiles.curselection()
        if not selection:
            self.status.configure(text="select a profile first", fg=WARN)
            return
        source = self.lst_profiles.get(selection[0])
        name = _ask("Duplicate profile as", f"{source}-copy")
        name = (name or "").strip()
        if not name:
            return
        profiles = self.settings.setdefault("profiles", {})
        if name == "default" or name in profiles:
            self.status.configure(text=f"profile already exists: {name}", fg=WARN)
            return
        if source == "default":
            profiles[name] = cs.snapshot(self.settings)
        else:
            profiles[name] = copy.deepcopy(profiles.get(source) or {})
        self._save()
        self._refresh_profiles()
        self.status.configure(text=f"duplicated profile: {source} -> {name}", fg=ACCENT)

    def _install_profile_preset(self) -> None:
        name = self.v_preset_name.get()
        self.settings.setdefault("profiles", {})[name] = cs.build_profile(name)
        self._flush_save()
        self._refresh_profiles()
        self.status.configure(text=f"installed profile: {name}", fg=ACCENT)

    def _apply_preset(self, name: str) -> None:
        """One click from the header menu: install the preset and make it the active profile."""
        self._activate_profile(name, profile=cs.build_profile(name))
        self.status.configure(text=f"preset applied: {name}", fg=ACCENT)

    def _install_day_plan(self) -> None:
        profiles = self.settings.setdefault("profiles", {})
        rules = []
        for name, preset, start, end in cs.DAY_PLAN:
            profiles[name] = cs.build_profile(preset)
            rules.append({"from": start, "to": end, "profile": name})
        self.settings["auto_profiles"] = rules
        self._flush_save()
        self._refresh_profiles()
        self.status.configure(text="day plan installed (morning/day/evening/night)", fg=ACCENT)

    def _load_selected_profile(self) -> None:
        name = self.v_profile.get() or "default"
        if not self._activate_profile(name):
            self.v_profile.set(str(self.settings.get("active_profile") or "default"))
            self.status.configure(text=f"no profile named {name}", fg=WARN)
            return
        self.status.configure(text=f"profile: {name}", fg=ACCENT)

    def _delete_profile(self) -> None:
        name = self.v_profile.get()
        if name in ("default", ""):
            return
        if not messagebox.askyesno("chirp", f"Delete profile '{name}'?"):
            return
        self._flush_save()
        with cs.locked(self.path):
            disk = cs.load(self.path)
            removed = copy.deepcopy((disk.get("profiles") or {}).get(name))
            disk.setdefault("profiles", {}).pop(name, None)
            if str(disk.get("active_profile") or "default") == name:
                disk["active_profile"] = "default"
            cs.save(self.path, disk)
        self.engine._settings_at = -10.0
        self.engine._effective_at = -10.0
        self.base = disk
        self._apply_to_ui()
        if removed is not None:
            self._offer_undo({"kind": "profile", "name": name, "profile": removed},
                             f"profile {name}")
        else:
            self.status.configure(text=f"deleted profile: {name}", fg=ACCENT)

    # ------------------------------------------------------------------- undo

    def _offer_undo(self, undo: dict, label: str) -> None:
        """Keep the removed item in memory and show UNDO in the header for 12 s."""
        self._undo = undo
        if self._undo_timer is not None:
            try:
                self.root.after_cancel(self._undo_timer)
            except Exception:
                pass
        self.btn_undo.configure(text=f"UNDO {label}")
        if not self.btn_undo.winfo_manager():
            self.btn_undo.pack(side="right", padx=(0, 8))
        self.status.configure(text=f"deleted {label} — UNDO available", fg=WARN)
        self._undo_timer = self.root.after(12000, self._clear_undo)

    def _clear_undo(self) -> None:
        self._undo = None
        self._undo_timer = None
        try:
            self.btn_undo.pack_forget()
        except Exception:
            pass

    def _undo_last(self) -> None:
        undo = self._undo
        if not undo:
            return
        self._clear_undo()
        if undo["kind"] == "profile":
            self.settings.setdefault("profiles", {})[undo["name"]] = copy.deepcopy(undo["profile"])
            self._flush_save()
            self._refresh_profiles()
            self.status.configure(text=f"restored profile: {undo['name']}", fg=ACCENT)
            return
        if undo["kind"] == "sound":
            target = Path(undo["custom_dir"]) / undo["name"]
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(undo["trashed"]), str(target))
            except OSError as exc:
                self.status.configure(text=f"undo failed: {exc}", fg=WARN)
                return
            assign = self.settings.setdefault("assign", {})
            for key, value in (undo.get("assign") or {}).items():
                assign.setdefault(key, value)
            self._save()
            self._refresh_library()
            self.status.configure(text=f"restored {undo['name']}", fg=ACCENT)

    def _export(self) -> None:
        target = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON", "*.json")])
        if target:
            self._flush_save()
            payload = cs.wrap_export(self.base)
            Path(target).write_text(json.dumps(payload, indent=2), encoding="utf-8")
            self.status.configure(text=f"exported {Path(target).name}", fg=ACCENT)

    def _import(self) -> None:
        source = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if not source:
            return
        try:
            self._import_settings_file(Path(source))
            self.status.configure(text="imported", fg=ACCENT)
        except Exception as exc:
            messagebox.showerror("chirp", f"import failed: {exc}")

    def _import_settings_file(self, source: Path) -> None:
        data = cs.unwrap_export(json.loads(Path(source).read_text(encoding="utf-8")))
        data.pop("_base", None)  # legacy export artifact
        self._flush_save()
        with cs.locked(self.path):
            disk = cs.load(self.path)
            self.base = cs._merge(disk, data)  # noqa: SLF001 - same package
            self.base["active_profile"] = str(data.get("active_profile")
                                               or self.base.get("active_profile") or "default")
            cs.save(self.path, self.base)
        self.engine._settings_at = -10.0
        self.engine._effective_at = -10.0
        self._apply_to_ui()

    # -------------------------------------------------------------- tab: library

    def _build_library(self) -> None:
        tab = tk.Frame(self.tabs, bg=BG)
        self.tabs.add(tab, text="LIBRARY")

        left = tk.Frame(tab, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        left.pack(side="left", fill="both", expand=True, padx=(0, 6), pady=8)
        tk.Label(left, text="MY SOUND FILES", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).pack(anchor="w", padx=10, pady=6)
        self.lbl_lib_empty = tk.Label(
            left, text="No custom sounds yet — ADD WAV… below, or drag a .wav here.",
            bg=PANEL, fg=DIM, font=("Consolas", 9), justify="left", wraplength=460)
        self.lbl_lib_empty.pack(anchor="w", padx=10, pady=(0, 6))
        self.lst_files = tk.Listbox(left, bg=ROW, fg=TEXT, selectbackground=SELECT_BG,
                                    relief="flat", height=12, highlightthickness=0)
        self.lst_files.pack(fill="both", expand=True, padx=10)
        self._bind_drop(self.lst_files, self._drop_on_library)
        self.lst_files.bind("<ButtonPress-1>", self._lib_press)
        self.lst_files.bind("<ButtonRelease-1>", self._lib_release)
        row = tk.Frame(left, bg=PANEL)
        row.pack(fill="x", padx=10, pady=8)
        tk.Button(row, text="ADD WAV…", command=self._add_wav, bg=ROW, fg=ACCENT,
                  relief="flat", padx=10).pack(side="left")
        tk.Button(row, text="AUDITION", command=self._audition_file, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).pack(side="left", padx=6)
        tk.Button(row, text="DELETE", command=self._delete_file, bg=ROW, fg=WARN,
                  relief="flat", padx=10).pack(side="left")

        right_section = Collapsible(tab, "ASSIGN A SOUND", key="library_assign", panel=self)
        right_section.frame.pack(side="left", fill="both", expand=True, pady=8)
        right = right_section.body
        tk.Label(right, text="USE THIS SOUND FOR…", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", padx=10, pady=6)
        self.v_assign_sound = tk.StringVar(value=cs.SOUNDS[0][0])
        ttk.Combobox(right, textvariable=self.v_assign_sound, values=[n for n, _ in cs.SOUNDS],
                     state="readonly", width=16).grid(row=1, column=0, padx=10, sticky="w")
        self.v_assign_file = tk.StringVar(value="(default)")
        self.cmb_assign_file = ttk.Combobox(right, textvariable=self.v_assign_file, width=24, state="readonly")
        self.cmb_assign_file.grid(row=1, column=1, padx=6, sticky="w")
        self.cmb_assign_file.bind("<<ComboboxSelected>>", lambda _e: self._assign())
        tk.Button(right, text="CLEAR", command=self._clear_assign, bg=ROW, fg=WARN,
                  relief="flat", padx=10).grid(row=2, column=0, padx=10, pady=8, sticky="w")
        self._refresh_library()

    def _custom_files(self) -> list[str]:
        folder = self.pack_dir / "custom"
        return sorted(p.name for p in folder.glob("*.wav")) if folder.is_dir() else []

    def _refresh_library(self) -> None:
        files = self._custom_files()
        if hasattr(self, "lbl_lib_empty"):
            if files:
                self.lbl_lib_empty.pack_forget()
            else:
                self.lbl_lib_empty.pack(anchor="w", padx=10, pady=(0, 6), before=self.lst_files)
        self.lst_files.delete(0, "end")
        for name in files:
            self.lst_files.insert("end", name)
        current = self.settings.get("assign") or {}
        values = ["(default)"] + files + sorted(
            p.name for p in self.pack_dir.glob("*.wav"))
        self.cmb_assign_file.configure(values=values)
        self.v_assign_file.set(current.get(self.v_assign_sound.get()) or "(default)")

    def _add_wav(self) -> None:
        source = filedialog.askopenfilename(filetypes=[("WAV", "*.wav")])
        if not source:
            return
        try:
            custom = self.pack_dir / "custom"
            custom.mkdir(parents=True, exist_ok=True)
            target = custom / Path(source).name
            shutil.copy2(source, target)
            self._refresh_library()
            self.status.configure(text=f"added {target.name}", fg=ACCENT)
        except Exception as exc:
            messagebox.showerror("chirp", f"add failed: {exc}")

    def _audition_file(self) -> None:
        selection = self.lst_files.curselection()
        if not selection:
            return
        name = self.lst_files.get(selection[0])
        assign = self.settings.setdefault("assign", {})
        assign["__audition__"] = f"custom/{name}"
        self._save()
        self.engine.play("__audition__", force=True, event="panel_audition")
        assign.pop("__audition__", None)  # the buffer is built synchronously; keep the map clean

    def _delete_file(self) -> None:
        selection = self.lst_files.curselection()
        if not selection:
            return
        name = self.lst_files.get(selection[0])
        if not messagebox.askyesno("chirp", f"Delete custom sound '{name}'?"):
            return
        source = self.pack_dir / "custom" / name
        trash = PLUGIN_DIR / "trash"
        trashed = trash / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"
        try:
            trash.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(trashed))
        except OSError as exc:
            self.status.configure(text=f"delete failed: {exc}", fg=WARN)
            return
        assign = self.settings.get("assign") or {}
        removed_assign = {key: value for key, value in assign.items()
                          if value in (name, f"custom/{name}")}
        for key in removed_assign:
            assign.pop(key, None)
        self._save()
        self._refresh_library()
        if trashed.is_file():
            self._offer_undo({"kind": "sound", "name": name, "trashed": str(trashed),
                              "custom_dir": str(self.pack_dir / "custom"),
                              "assign": copy.deepcopy(removed_assign)}, f"sound {name}")

    def _assign(self) -> None:
        sound = self.v_assign_sound.get()
        choice = self.v_assign_file.get()
        assign = self.settings.setdefault("assign", {})
        if choice == "(default)":
            assign.pop(sound, None)
        else:
            assign[sound] = choice if choice in self._custom_files() else f"custom/{choice}"
        self._save()
        self.status.configure(text=f"{sound} → {choice}", fg=ACCENT)
        self._preview(sound)

    def _clear_assign(self) -> None:
        (self.settings.get("assign") or {}).pop(self.v_assign_sound.get(), None)
        self._save()
        self._refresh_library()

    # -------------------------------------------------------------- tab: options

    def _build_options(self) -> None:
        tab = tk.Frame(self.tabs, bg=BG)
        self.tabs.add(tab, text="OPTIONS")
        options_section = Collapsible(tab, "PREFERENCES", key="options", panel=self)
        options_section.frame.pack(fill="x", padx=0, pady=8, anchor="n")
        box = options_section.body

        tk.Label(box, text="QUIET HOURS", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).grid(row=0, column=0, sticky="w", padx=10, pady=6)
        quiet = self.settings.get("quiet_hours") or {}
        self.v_qfrom = tk.StringVar(value=str(quiet.get("from", "")))
        self.v_qto = tk.StringVar(value=str(quiet.get("to", "")))
        tk.Entry(box, textvariable=self.v_qfrom, width=7, bg=ROW, fg=TEXT, insertbackground=TEXT,
                 relief="flat").grid(row=0, column=1, padx=4)
        tk.Label(box, text="to", bg=PANEL, fg=DIM).grid(row=0, column=2)
        tk.Entry(box, textvariable=self.v_qto, width=7, bg=ROW, fg=TEXT, insertbackground=TEXT,
                 relief="flat").grid(row=0, column=3, padx=4)
        tk.Button(box, text="APPLY", command=self._apply_quiet, bg=ROW, fg=ACCENT,
                  relief="flat", padx=8).grid(row=0, column=4, padx=8)
        tk.Label(box, text="HH:MM — empty disables", bg=PANEL, fg=DIM,
                 font=("Consolas", 8)).grid(row=0, column=5, sticky="w", padx=6)

        tk.Label(box, text="SURFACE VOLUME", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).grid(row=1, column=0, sticky="w", padx=10, pady=6)
        self.v_surfvol = tk.StringVar(value=", ".join(
            f"{k}={v}" for k, v in (self.settings.get("surface_volume") or {}).items()) or "cli=1.0, tui=1.0")
        tk.Entry(box, textvariable=self.v_surfvol, width=40, bg=ROW, fg=TEXT,
                 insertbackground=TEXT, relief="flat").grid(row=1, column=1, columnspan=3, sticky="w", padx=4)
        tk.Button(box, text="APPLY", command=self._apply_surface_volume, bg=ROW, fg=ACCENT,
                  relief="flat", padx=8).grid(row=1, column=4, padx=8)

        tk.Label(box, text="TOOLS", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).grid(row=2, column=0, sticky="w", padx=10, pady=6)
        tk.Button(box, text="TEST ALL", command=self._test_all, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).grid(row=2, column=1, sticky="w", padx=4)
        tk.Button(box, text="OPEN FOLDER", command=self._open_folder, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).grid(row=2, column=2, sticky="w", padx=4)
        tk.Button(box, text="RELOAD", command=self._apply_to_ui, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).grid(row=2, column=3, sticky="w", padx=4)
        tk.Button(box, text="COPY DIAGNOSTICS", command=self._copy_diagnostics, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).grid(row=2, column=4, sticky="w", padx=4)
        tk.Button(box, text="SAVE DIAGNOSTICS ZIP", command=self._save_diagnostics_zip, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).grid(row=2, column=5, sticky="w", padx=4)

        tk.Label(box, text="PACKS", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).grid(row=3, column=0, sticky="w", padx=10, pady=6)
        tk.Button(box, text="DUPLICATE SOUND SET", command=self._new_pack, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).grid(row=3, column=1, sticky="w", padx=4)
        tk.Button(box, text="GET MORE PACKS", command=self._open_pack_browser, bg=ROW, fg=ACCENT,
                  relief="flat", padx=10).grid(row=3, column=2, sticky="w", padx=4)

        rotation = self.settings.get("pack_rotation") or {}
        self.v_rotate = tk.BooleanVar(value=bool(rotation.get("enabled", False)))
        tk.Checkbutton(box, text="ROTATE SOUND SETS", variable=self.v_rotate,
                       command=self._toggle_rotation, bg=PANEL, fg=TEXT,
                       selectcolor=CHECK_BG, activebackground=PANEL, activeforeground=ACCENT,
                       highlightthickness=0, bd=0).grid(row=4, column=0, sticky="w", padx=10, pady=(0, 2))
        tk.Button(box, text="CHOOSE SETS…", command=self._choose_rotation_packs, bg=ROW, fg=ACCENT,
                  relief="flat", padx=10).grid(row=4, column=1, sticky="w", padx=4, pady=(0, 2))
        self.lbl_rotation = tk.Label(box, text="", bg=PANEL, fg=DIM, font=("Consolas", 8))
        self.lbl_rotation.grid(row=4, column=2, columnspan=3, sticky="w", padx=6, pady=(0, 2))
        self._refresh_rotation_label()

        drop_label = tk.Label(box, text="⤓  drop a pack folder here to install it", bg=ROW, fg=DIM,
                              padx=10, pady=6, font=("Consolas", 9))
        drop_label.grid(row=5, column=0, columnspan=4, sticky="w", padx=10, pady=(0, 10))
        self._bind_drop(drop_label, self._drop_on_pack)

    def _apply_quiet(self) -> None:
        self.settings["quiet_hours"] = {"from": self.v_qfrom.get().strip(), "to": self.v_qto.get().strip()}
        self._save()

    def _apply_surface_volume(self) -> None:
        values = {}
        for part in self.v_surfvol.get().split(","):
            if "=" in part:
                key, _, value = part.partition("=")
                try:
                    values[key.strip().lower()] = float(value)
                except ValueError:
                    pass
        self.settings["surface_volume"] = values
        self._save()

    def _open_folder(self) -> None:
        subprocess.Popen(["explorer", str(self.path.parent)])

    # ----------------------------------------------------------- pack rotation

    def _toggle_rotation(self) -> None:
        rotation = self.settings.setdefault("pack_rotation", {})
        if not isinstance(rotation, dict):
            rotation = {}
            self.settings["pack_rotation"] = rotation
        rotation["enabled"] = bool(self.v_rotate.get())
        self._save()
        self._refresh_rotation_label()

    def _choose_rotation_packs(self) -> None:
        names = engine_mod.list_packs() or ["default"]
        current = set((self.settings.get("pack_rotation") or {}).get("packs") or [])
        win = tk.Toplevel(self.root)
        win.title("chirp — sound sets on rotation")
        win.configure(bg=BG)
        win.transient(self.root)
        tk.Label(win, text="SOUND SETS ON ROTATION", bg=BG, fg=ACCENT,
                 font=("Consolas", 12, "bold")).pack(anchor="w", padx=14, pady=(12, 2))
        tk.Label(win, text="Choose the sets that take turns. Each new session plays the next one.",
                 bg=BG, fg=DIM, font=("Consolas", 9)).pack(anchor="w", padx=14)
        frame = tk.Frame(win, bg=BG)
        frame.pack(fill="both", expand=True, padx=14, pady=8)
        listing = tk.Listbox(frame, selectmode="multiple", exportselection=False, bg=ROW, fg=TEXT,
                             selectbackground=SELECT_BG, relief="flat", highlightthickness=0, height=12)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=listing.yview)
        listing.configure(yscrollcommand=scroll.set)
        listing.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for index, name in enumerate(names):
            listing.insert("end", name)
            if name in current:
                listing.selection_set(index)
        buttons = tk.Frame(win, bg=BG)
        buttons.pack(fill="x", padx=14, pady=(0, 12))

        def _select_all() -> None:
            listing.selection_set(0, "end")

        def _clear() -> None:
            listing.selection_clear(0, "end")

        def _ok() -> None:
            chosen = [listing.get(index) for index in listing.curselection()]
            rotation = self.settings.setdefault("pack_rotation", {})
            if not isinstance(rotation, dict):
                rotation = {}
                self.settings["pack_rotation"] = rotation
            rotation["packs"] = chosen
            if chosen:
                rotation["enabled"] = True
            self.v_rotate.set(bool(rotation.get("enabled")))
            self._flush_save()
            self._refresh_rotation_label()
            win.destroy()

        tk.Button(buttons, text="SELECT ALL", command=_select_all, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).pack(side="left")
        tk.Button(buttons, text="CLEAR", command=_clear, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).pack(side="left", padx=6)
        tk.Button(buttons, text="SAVE", command=_ok, bg=ROW, fg=ACCENT,
                  relief="flat", padx=12).pack(side="right")
        tk.Button(buttons, text="CANCEL", command=win.destroy, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).pack(side="right", padx=6)
        win.geometry("+%d+%d" % (self.root.winfo_rootx() + 120, self.root.winfo_rooty() + 90))

    def _refresh_rotation_label(self) -> None:
        if not hasattr(self, "lbl_rotation"):
            return
        rotation = self.settings.get("pack_rotation") or {}
        chosen = [str(name) for name in (rotation.get("packs") or [])]
        installed = set(engine_mod.list_packs())
        valid = [name for name in chosen if name in installed]
        enabled = bool(rotation.get("enabled", False))
        if not enabled:
            text = f"off — {len(valid)} set(s) chosen"
        elif not valid:
            text = "on — CHOOSE SETS… to add at least one"
        else:
            upcoming = self.engine.rotation_next_pack(raw=self.settings)
            text = (f"on — next session: {upcoming}" if upcoming
                    else "on — waiting for an installed set")
            text += f" · {len(valid)} set(s)"
        self.lbl_rotation.configure(text=text)

    def _copy_diagnostics(self) -> None:
        """Put a compact support bundle on the clipboard (no raw settings dump)."""
        lines = [
            f"chirp {_plugin_version()}  python {sys.version.split()[0]}",
            f"plugin:   {PLUGIN_DIR}",
            f"settings: {self.path}",
            f"pack:     {self.pack_dir}",
            f"profile:  {self._effective_profile()} (manual {self.settings.get('active_profile')})",
            f"enabled={self.settings.get('enabled')} volume={self.settings.get('volume')} "
            f"surfaces={self.settings.get('surfaces')}",
        ]
        try:
            import winsound  # noqa: F401
            lines.append("winsound: available")
        except Exception as exc:
            lines.append(f"winsound: UNAVAILABLE ({exc})")
        missing = [stem for stem, _label in cs.SOUNDS if not (self.pack_dir / f"{stem}.wav").is_file()]
        lines.append("pack files: " + ("all present" if not missing else "missing " + ", ".join(missing)))
        for label, path, count in (("alerts", PLUGIN_DIR / "alerts.jsonl", 5),
                                   ("events", PLUGIN_DIR / "events.jsonl", 5),
                                   ("panel.log", PLUGIN_DIR / "panel.log", 20),
                                   ("tray.log", PLUGIN_DIR / "tray.log", 20)):
            tail = cs.tail_lines(path, count, max_bytes=256 * 1024)
            if tail:
                lines.append(f"== {label} (last {len(tail)}) ==\n" + "\n".join(tail))
            else:
                lines.append(f"== {label} == (none)")
        text = "\n".join(lines)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()
        self.status.configure(text=f"diagnostics copied ({len(text)} chars)", fg=ACCENT)

    def _save_diagnostics_zip(self) -> None:
        """Write the same support bundle the CLI produces, next to the plugin."""
        try:
            target = chirp_diag.default_zip_name(PLUGIN_DIR)
            counter = 1
            while target.exists():
                target = target.with_name(f"{target.stem}-{counter}{target.suffix}")
                counter += 1
            chirp_diag.write_zip(target, self.engine, PLUGIN_DIR, self.path,
                                 _plugin_version(), settings=self.base)
            self.status.configure(text=f"diagnostics zip: {target.name}", fg=ACCENT)
        except Exception as exc:
            self.status.configure(text=f"diagnostics zip failed: {exc}", fg=WARN)

    def _new_pack(self) -> None:
        name = _ask("New pack name", "pack")
        if not name:
            return
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "pack"
        target = engine_mod.user_packs_dir() / name
        if target.exists():
            messagebox.showerror("chirp", "pack already exists")
            return
        source = self.pack_dir if self.pack_dir.is_dir() else engine_mod.SOUNDS_DIR / "default"
        try:
            shutil.copytree(source, target)
        except Exception as exc:
            messagebox.showerror("chirp", f"could not duplicate the pack: {exc}")
            return
        self._refresh_pack_choices()
        self._use_pack(name)
        self.status.configure(text=f"created pack {name}", fg=ACCENT)

    # ------------------------------------------------------------ pack library

    def _pack_library_url(self) -> str:
        return str(self.settings.get("pack_index_url") or "").strip() or cpacks.DEFAULT_INDEX_URL

    def _open_pack_browser(self) -> None:
        """Browse the hosted pack index and install selected packs into the user packs root."""
        existing = getattr(self, "_packs_win", None)
        if existing is not None:
            try:
                alive = bool(existing.winfo_exists())
            except tk.TclError:
                alive = False
            if alive:
                existing.deiconify()
                existing.lift()
                existing.focus_force()
                return

        win = tk.Toplevel(self.root)
        self._packs_win = win
        self._pack_index = None
        self._pack_rows = {}
        busy = bool(getattr(self, "_packs_busy", False))
        win.title("chirp — pack library")
        win.configure(bg=BG)
        win.geometry("780x580")
        win.minsize(660, 480)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(2, weight=1)

        head = tk.Frame(win, bg=BG)
        head.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 4))
        tk.Label(head, text="MORE SOUND PACKS", bg=BG, fg=ACCENT,
                 font=("Consolas", 14, "bold")).pack(side="left")
        tk.Label(head, text="  download, verify and install into your Hermes folder",
                 bg=BG, fg=DIM, font=("Consolas", 9)).pack(side="left", pady=(4, 0))

        url_row = tk.Frame(win, bg=BG)
        url_row.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 8))
        tk.Label(url_row, text="PACK LIBRARY", bg=BG, fg=DIM).pack(side="left")
        self._v_pack_url = tk.StringVar(value=self._pack_library_url())
        tk.Entry(url_row, textvariable=self._v_pack_url, bg=ROW, fg=TEXT,
                 insertbackground=TEXT, relief="flat").pack(side="left", fill="x", expand=True, padx=8)
        self._btn_refresh_packs = tk.Button(url_row, text="REFRESH", command=self._load_pack_index,
                                            bg=ROW, fg=ACCENT, relief="flat", padx=10)
        self._btn_refresh_packs.pack(side="right")

        tree_frame = tk.Frame(win, bg=BG)
        tree_frame.grid(row=2, column=0, sticky="nsew", padx=14)
        tree_frame.columnconfigure(0, weight=1)
        tree_frame.rowconfigure(0, weight=1)
        style = ttk.Style(win)
        style.configure("Chirp.Treeview", background=ROW, fieldbackground=ROW, foreground=TEXT,
                        rowheight=22, borderwidth=1)
        style.configure("Chirp.Treeview.Heading", background=PANEL, foreground=DIM, relief="flat")
        style.map("Chirp.Treeview", background=[("selected", TREE_SELECT)],
                  foreground=[("selected", TEXT)])
        self._pack_tree = ttk.Treeview(tree_frame, style="Chirp.Treeview", show="headings",
                                       selectmode="extended",
                                       columns=("pack", "size", "status"))
        for column, title, width, anchor in (("pack", "PACK", 300, "w"),
                                             ("size", "SIZE", 90, "e"),
                                             ("status", "STATUS", 130, "w")):
            self._pack_tree.heading(column, text=title, anchor=anchor)
            self._pack_tree.column(column, width=width, anchor=anchor, stretch=column == "pack")
        bar = ttk.Scrollbar(tree_frame, orient="vertical", command=self._pack_tree.yview)
        self._pack_tree.configure(yscrollcommand=bar.set)
        self._pack_tree.grid(row=0, column=0, sticky="nsew")
        bar.grid(row=0, column=1, sticky="ns")
        self._pack_tree.bind("<<TreeviewSelect>>", lambda _e: self._pack_detail())
        self._pack_tree.bind("<Double-1>", lambda _e: self._install_selected_packs())

        self._pack_detail_label = tk.Label(win, text=" ", bg=BG, fg=DIM, justify="left",
                                           anchor="w", wraplength=730, font=("Consolas", 9))
        self._pack_detail_label.grid(row=3, column=0, sticky="ew", padx=16, pady=(6, 4))

        self._pack_progress = ttk.Progressbar(win, mode="determinate", maximum=100)
        self._pack_progress.grid(row=4, column=0, sticky="ew", padx=14)

        foot = tk.Frame(win, bg=BG)
        foot.grid(row=5, column=0, sticky="ew", padx=14, pady=12)
        self._pack_status_label = tk.Label(foot, text="", bg=BG, fg=DIM,
                                           font=("Consolas", 9), anchor="w")
        self._pack_status_label.pack(side="left")
        tk.Button(foot, text="CLOSE", command=win.destroy, bg=ROW, fg=TEXT,
                  relief="flat", padx=12).pack(side="right", padx=(8, 0))
        self._btn_install_packs = tk.Button(foot, text="INSTALL SELECTED",
                                            command=self._install_selected_packs,
                                            bg=ROW, fg=ACCENT, relief="flat", padx=12)
        self._btn_install_packs.pack(side="right")

        win.protocol("WM_DELETE_WINDOW", win.destroy)
        self._attach_tips(win, TIPS_MAP)
        previous = getattr(self, "_pack_pump_id", None)
        if previous is not None:
            try:
                self.root.after_cancel(previous)
            except Exception:
                pass
        self._pack_pump_id = self.root.after(120, self._pack_pump)
        if busy:
            self._set_pack_busy(True)
            self._pack_status("still working — progress will show here…")
            self._pack_progress_set(0)
        else:
            self._load_pack_index()

    def _pack_widgets_alive(self) -> bool:
        win = getattr(self, "_packs_win", None)
        try:
            return win is not None and win.winfo_exists()
        except tk.TclError:
            return False

    def _post_pack(self, job) -> None:
        """Queue a UI job from a worker thread; Tk itself is only touched on the main thread."""
        self._pack_queue.put(job)

    def _pack_pump(self) -> None:
        """Main-thread poller: run queued pack jobs, keep polling while the dialog exists."""
        while True:
            try:
                job = self._pack_queue.get_nowait()
            except queue.Empty:
                break
            try:
                job()
            except Exception:
                _log(traceback.format_exc())
        if self._pack_widgets_alive():
            self._pack_pump_id = self.root.after(120, self._pack_pump)

    def _pack_status(self, text: str, warn: bool = False) -> None:
        if self._pack_widgets_alive():
            self._pack_status_label.configure(text=text, fg=WARN if warn else DIM)

    def _pack_progress_set(self, pct: int | None) -> None:
        if not self._pack_widgets_alive():
            return
        if pct is None:
            self._pack_progress.stop()
            self._pack_progress.configure(mode="indeterminate")
            self._pack_progress.start(12)
        else:
            self._pack_progress.stop()
            self._pack_progress.configure(mode="determinate", value=max(0, min(100, pct)))

    def _pack_detail(self) -> None:
        if not self._pack_widgets_alive():
            return
        selection = self._pack_tree.selection()
        if not selection:
            self._pack_detail_label.configure(text=" ")
            return
        entry = self._pack_rows.get(selection[0])
        if not entry:
            return
        tags = ", ".join(entry.get("tags") or [])
        detail = entry.get("description") or ""
        if tags:
            detail = f"{detail}   [{tags}]" if detail else f"[{tags}]"
        self._pack_detail_label.configure(text=detail)

    def _set_pack_busy(self, busy: bool) -> None:
        self._packs_busy = busy
        if not self._pack_widgets_alive():
            return
        state = "disabled" if busy else "normal"
        self._btn_install_packs.configure(state=state)
        self._btn_refresh_packs.configure(state=state)

    def _load_pack_index(self) -> None:
        if getattr(self, "_packs_busy", False) or not self._pack_widgets_alive():
            return
        url = self._v_pack_url.get().strip() or cpacks.DEFAULT_INDEX_URL
        self.settings["pack_index_url"] = url
        self._save()
        self._set_pack_busy(True)
        self._pack_status("reading the library…")
        self._pack_progress_set(None)
        threading.Thread(target=self._index_worker, args=(url,), daemon=True).start()

    def _index_worker(self, url: str) -> None:
        try:
            index = cpacks.fetch_index(url)
        except Exception as exc:
            message = str(exc) if isinstance(exc, cpacks.PackError) else f"unexpected error: {exc}"
            self._post_pack(lambda: self._index_failed(message))
            return
        self._post_pack(lambda: self._index_loaded(index))

    def _index_failed(self, message: str) -> None:
        if not self._pack_widgets_alive():
            return
        self._set_pack_busy(False)
        self._pack_progress_set(0)
        self._pack_status(message, warn=True)

    def _index_loaded(self, index: dict) -> None:
        if not self._pack_widgets_alive():
            return
        self._pack_index = index
        installed = set(engine_mod.list_packs())
        self._pack_rows = {entry["id"]: entry for entry in index["packs"]}
        self._pack_tree.delete(*self._pack_tree.get_children())
        first_available = ""
        for entry in index["packs"]:
            status = "✓ installed" if entry["id"] in installed else "available"
            self._pack_tree.insert("", "end", iid=entry["id"],
                                   values=(entry["title"], cpacks.human_size(entry["bytes"]), status))
            if not first_available and entry["id"] not in installed:
                first_available = entry["id"]
        self._set_pack_busy(False)
        self._pack_progress_set(0)
        count = len(index["packs"])
        self._pack_status(f"{count} packs in the library · {len(installed & set(self._pack_rows))} installed")
        if first_available:
            self._pack_tree.selection_set(first_available)
            self._pack_tree.see(first_available)
        self._pack_detail()

    def _install_selected_packs(self) -> None:
        if getattr(self, "_packs_busy", False) or not self._pack_widgets_alive():
            return
        selected = [pack_id for pack_id in self._pack_tree.selection() if pack_id in self._pack_rows]
        if not selected:
            self._pack_status("select one or more packs first", warn=True)
            return
        installed = set(engine_mod.list_packs())
        entries = [self._pack_rows[pack_id] for pack_id in selected]
        replacing = [entry for entry in entries if entry["id"] in installed]
        if replacing:
            names = ", ".join(entry["title"] for entry in replacing[:4])
            more = "" if len(replacing) <= 4 else f" (+{len(replacing) - 4} more)"
            if not messagebox.askyesno("chirp", f"Already installed: {names}{more}.\nReplace with a fresh download?",
                                       parent=self._packs_win):
                entries = [entry for entry in entries if entry["id"] not in installed]
        if not entries:
            self._pack_status("nothing to install")
            return
        base_url = str(self._pack_index.get("base_url")) if self._pack_index else ""
        if not base_url:
            self._pack_status("library not loaded; press REFRESH", warn=True)
            return
        self._set_pack_busy(True)
        self._pack_progress_set(0)
        self._pack_status(f"installing {len(entries)} pack(s)…")
        threading.Thread(target=self._install_worker, args=(entries, base_url), daemon=True).start()

    def _install_worker(self, entries: list[dict], base_url: str) -> None:
        total = max(1, len(entries))
        last_pct = [-1]

        for number, entry in enumerate(entries, start=1):
            def progress(done: int, expected: int, number=number, entry=entry) -> None:
                fraction = (done / expected) if expected else 0.0
                pct = int(100 * (number - 1 + max(0.0, min(1.0, fraction))) / total)
                if pct != last_pct[0]:
                    last_pct[0] = pct
                    self._post_pack(lambda value=pct: self._pack_progress_set(value))

            self._post_pack(lambda n=number, e=entry:
                            self._pack_status(f"downloading {e['title']} ({n}/{total})…"))
            try:
                cpacks.install(entry, base_url, engine_mod.user_packs_dir(),
                               progress=progress, replace=True)
            except Exception as exc:
                message = str(exc) if isinstance(exc, cpacks.PackError) else f"unexpected error: {exc}"
                self._post_pack(lambda text=message, title=entry["title"]:
                                self._install_failed(title, text))
                return
        self._post_pack(lambda: self._install_done([entry["id"] for entry in entries]))

    def _install_failed(self, title: str, message: str) -> None:
        if not self._pack_widgets_alive():
            return
        self._set_pack_busy(False)
        self._pack_progress_set(0)
        self._pack_status(f"{title}: {message}", warn=True)

    def _install_done(self, installed_ids: list[str]) -> None:
        if not self._pack_widgets_alive():
            return
        self._set_pack_busy(False)
        self._pack_progress_set(100)
        installed = set(engine_mod.list_packs())
        for entry_id, entry in self._pack_rows.items():
            status = "✓ installed" if entry_id in installed else "available"
            try:
                self._pack_tree.set(entry_id, "status", status)
            except tk.TclError:
                pass
        self._refresh_pack_choices()
        played = installed_ids[-1] if installed_ids else ""
        if played:
            self._use_pack(played)
        self._pack_status(f"installed {len(installed_ids)} pack(s)"
                          + (f" — now playing {played} (saved for Hermes)" if played else ""))
        self.root.after(1600, lambda: self._pack_progress_set(0))

    # ------------------------------------------------------------------ refresh

    # --------------------------------------------------------------- tab: events

    def _build_events(self) -> None:
        tab = tk.Frame(self.tabs, bg=BG)
        self.tabs.add(tab, text="EVENTS")

        left = tk.Frame(tab, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        left.pack(side="left", fill="both", expand=True, padx=(0, 6), pady=8)
        tk.Label(left, text="MY TRIGGERS", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).pack(anchor="w", padx=10, pady=(6, 0))
        tk.Label(left, text="Pick when it happens, pick what to hear, press ADD.",
                 bg=PANEL, fg=DIM, font=("Consolas", 8)).pack(anchor="w", padx=10, pady=(0, 4))
        self.lbl_events_empty = tk.Label(
            left, text="No triggers yet — pick WHEN and PLAY below, then press ADD.",
            bg=PANEL, fg=DIM, font=("Consolas", 9), justify="left", wraplength=460)
        self.lbl_events_empty.pack(anchor="w", padx=10, pady=(0, 4))
        self.lst_events = tk.Listbox(left, bg=ROW, fg=TEXT, selectbackground=SELECT_BG,
                                     relief="flat", highlightthickness=0, height=9)
        self.lst_events.pack(fill="both", expand=True, padx=10)
        self._bind_drop(self.lst_events, self._drop_on_events)

        simple = tk.Frame(left, bg=PANEL)
        simple.pack(fill="x", padx=10, pady=(6, 2))
        tk.Label(simple, text="WHEN", bg=PANEL, fg=DIM).grid(row=0, column=0, sticky="w")
        self.v_when = tk.StringVar(value=EVENT_PRESETS[0][0])
        self.cmb_when = ttk.Combobox(simple, textvariable=self.v_when,
                                     values=[p[0] for p in EVENT_PRESETS], state="readonly", width=28)
        self.cmb_when.grid(row=0, column=1, sticky="w", padx=4)
        self.cmb_when.bind("<<ComboboxSelected>>", lambda _e: self._when_changed())

        tk.Label(simple, text="NAME", bg=PANEL, fg=DIM).grid(row=1, column=0, sticky="w", pady=3)
        self.v_detail = tk.StringVar(value="terminal")
        self.ent_detail = tk.Entry(simple, textvariable=self.v_detail, width=30, bg=ROW, fg=TEXT,
                                   insertbackground=TEXT, relief="flat")
        self.ent_detail.grid(row=1, column=1, sticky="w", padx=4, pady=3)
        self.lbl_detail_hint = tk.Label(simple, text="", bg=PANEL, fg=DIM, font=("Consolas", 8))
        self.lbl_detail_hint.grid(row=2, column=1, sticky="w", padx=4)

        tk.Label(simple, text="PLAY", bg=PANEL, fg=DIM).grid(row=3, column=0, sticky="w", pady=3)
        self.v_sound_simple = tk.StringVar(value="tool_generic")
        self.cmb_sound_simple = ttk.Combobox(simple, textvariable=self.v_sound_simple, width=18,
                                             state="readonly")
        self.cmb_sound_simple.grid(row=3, column=1, sticky="w", padx=4, pady=3)
        tk.Button(simple, text="▶ TEST", command=self._test_simple, bg=ROW, fg=TEXT,
                  relief="flat", padx=8).grid(row=3, column=2, padx=4)
        tk.Button(simple, text="ADD", command=self._add_event, bg=ROW, fg=ACCENT,
                  relief="flat", padx=12, font=("Consolas", 10, "bold")).grid(row=3, column=3, padx=4)

        self.v_advanced = tk.BooleanVar(value=False)
        tk.Checkbutton(simple, text="advanced (raw event / match / cooldown)", variable=self.v_advanced,
                       bg=PANEL, fg=DIM, selectcolor=CHECK_BG, activebackground=PANEL,
                       command=self._toggle_advanced).grid(row=4, column=0, columnspan=4, sticky="w", pady=(4, 0))

        self.adv_frame = tk.Frame(left, bg=PANEL)
        form = self.adv_frame
        self.v_ev_hook = tk.StringVar(value=engine_mod.CUSTOM_HOOKS[0])
        ttk.Combobox(form, textvariable=self.v_ev_hook, values=list(engine_mod.CUSTOM_HOOKS),
                     state="readonly", width=20).grid(row=0, column=0, padx=(0, 4))
        self.v_ev_field = tk.StringVar(value="")
        ttk.Combobox(form, textvariable=self.v_ev_field, values=["(any)"] + list(engine_mod.EVENT_FIELDS),
                     state="readonly", width=12).grid(row=0, column=1, padx=4)
        self.v_ev_field.set("(any)")
        self.v_ev_sound = tk.StringVar(value="tool_generic")
        self.cmb_ev_sound = ttk.Combobox(form, textvariable=self.v_ev_sound, width=14, state="readonly")
        self.cmb_ev_sound.grid(row=0, column=2, padx=4)
        self.v_ev_regex = tk.StringVar(value="")
        tk.Entry(form, textvariable=self.v_ev_regex, width=22, bg=ROW, fg=TEXT,
                 insertbackground=TEXT, relief="flat").grid(row=1, column=0, columnspan=2, sticky="w", pady=4)
        tk.Label(form, text="MATCH (regex)", bg=PANEL, fg=DIM, font=("Consolas", 8)).grid(
            row=1, column=2, sticky="w")
        self.v_ev_cool = tk.IntVar(value=500)
        tk.Label(form, text="COOLDOWN ms", bg=PANEL, fg=DIM, font=("Consolas", 8)).grid(
            row=2, column=0, sticky="w")
        tk.Spinbox(form, from_=0, to=60000, increment=100, width=7, textvariable=self.v_ev_cool,
                   bg=ROW, fg=TEXT, insertbackground=TEXT, buttonbackground=ROW,
                   relief="flat").grid(row=2, column=1, sticky="w", pady=2)
        tk.Button(form, text="ADD BINDING", command=self._add_event, bg=ROW, fg=ACCENT,
                  relief="flat", padx=10).grid(row=2, column=2, sticky="e")

        btns = tk.Frame(left, bg=PANEL)
        btns.pack(fill="x", padx=10, pady=(0, 8))
        tk.Button(btns, text="DELETE", command=self._delete_event, bg=ROW, fg=WARN,
                  relief="flat", padx=10).pack(side="left")
        tk.Button(btns, text="TEST", command=self._test_event, bg=ROW, fg=TEXT,
                  relief="flat", padx=10).pack(side="left", padx=6)

        right_section = Collapsible(tab, "LIVE MONITOR", key="events_monitor", panel=self)
        right_section.frame.pack(side="left", fill="both", expand=True, pady=8)
        right = right_section.body
        tk.Label(right, text="LIVE — WHAT HERMES IS DOING", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).pack(anchor="w", padx=10, pady=6)
        self.lst_monitor = tk.Listbox(right, bg=ROW, fg=TEXT, selectbackground=SELECT_BG,
                                      relief="flat", highlightthickness=0)
        self.lst_monitor.pack(fill="both", expand=True, padx=10)
        mrow = tk.Frame(right, bg=PANEL)
        mrow.pack(fill="x", padx=10, pady=6)
        self.v_monitor = tk.BooleanVar(value=bool(self.settings.get("monitor", True)))
        tk.Checkbutton(mrow, text="RECORD EVENTS", variable=self.v_monitor, bg=PANEL, fg=TEXT,
                       selectcolor=CHECK_BG, activebackground=PANEL,
                       command=lambda: self._set("monitor", bool(self.v_monitor.get()))).pack(side="left")
        tk.Button(mrow, text="CLEAR", command=self._clear_monitor, bg=ROW, fg=WARN,
                  relief="flat", padx=10).pack(side="left", padx=8)
        tk.Label(right, text="Watch here to find events you have not bound yet.",
                 bg=PANEL, fg=DIM, font=("Consolas", 8)).pack(anchor="w", padx=10)
        self.lst_monitor.bind("<Double-Button-1>", self._monitor_pick)

        self._when_changed()
        self._toggle_advanced()
        self._refresh_event_lists()

    def _preset(self, label: str | None = None):
        wanted = label if label is not None else self.v_when.get()
        for preset in EVENT_PRESETS:
            if preset[0] == wanted:
                return preset
        return EVENT_PRESETS[0]

    def _when_changed(self) -> None:
        _label, _hook, field, hint, default = self._preset()
        if field:
            self.ent_detail.configure(state="normal")
            self.lbl_detail_hint.configure(text=hint)
            if not self.v_detail.get():
                self.v_detail.set(default)
        else:
            self.lbl_detail_hint.configure(text="no name needed — every time it happens")
            self.ent_detail.configure(state="disabled")

    def _toggle_advanced(self) -> None:
        if self.v_advanced.get():
            self.adv_frame.pack(fill="x", padx=10, pady=6)
        else:
            self.adv_frame.pack_forget()

    def _test_simple(self) -> None:
        self.engine.play(self.v_sound_simple.get() or "tool_generic", force=True, event="event_test")

    def _monitor_pick(self, _event=None) -> None:
        selection = self.lst_monitor.curselection()
        if not selection:
            return
        text = self.lst_monitor.get(selection[0])
        for label, hook, field, _hint, _default in EVENT_PRESETS:
            if f"  {label}:" in text:
                self.v_when.set(label)
                self._when_changed()
                if field:
                    for token in text.split():
                        if token.startswith(f"{field}="):
                            self.v_detail.set(token.split("=", 1)[1])
                            break
                break

    def _event_sound_choices(self) -> list[str]:
        return sorted(set(self.engine.sound_names()) | set(self._custom_files()))

    def _refresh_event_lists(self) -> None:
        bindings = self.settings.get("events") or []
        if hasattr(self, "lbl_events_empty"):
            if bindings:
                self.lbl_events_empty.pack_forget()
            else:
                self.lbl_events_empty.pack(anchor="w", padx=10, pady=(0, 4), before=self.lst_events)
        self.lst_events.delete(0, "end")
        for binding in bindings:
            label = binding.get("label") or HOOK_LABELS.get(binding.get("hook"), binding.get("hook", "?"))
            detail = binding.get("detail") or binding.get("regex") or ""
            if detail == ".*":
                detail = ""
            suffix = f" ({detail})" if detail else ""
            self.lst_events.insert("end", f"when {label}{suffix}  →  {binding.get('sound', '')}")
        choices = self._event_sound_choices()
        self.cmb_ev_sound.configure(values=choices)
        self.cmb_sound_simple.configure(values=choices)
        try:
            lines = (PLUGIN_DIR / "events.jsonl").read_text(encoding="utf-8").splitlines()[-120:]
        except Exception:
            lines = []
        self.lst_monitor.delete(0, "end")
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except Exception:
                continue
            fields = " ".join(f"{k}={v}" for k, v in (entry.get("fields") or {}).items())
            verb = HOOK_LABELS.get(entry.get("hook", ""), entry.get("hook", "?"))
            self.lst_monitor.insert("end", f"{str(entry.get('ts', ''))[11:19]}  {verb}: {fields}")
        try:
            self.root.after(2000, self._refresh_event_lists)
        except Exception:
            pass

    def _add_event(self) -> None:
        if self.v_advanced.get():
            field = self.v_ev_field.get()
            binding = {
                "hook": self.v_ev_hook.get(),
                "field": "" if field in ("(any)", "") else field,
                "regex": self.v_ev_regex.get().strip(),
                "sound": self.v_ev_sound.get() or "tool_generic",
                "cooldown_ms": int(self.v_ev_cool.get()),
                "enabled": True,
            }
        else:
            label, hook, field, _hint, _default = self._preset()
            detail = self.v_detail.get().strip() if field else ""
            binding = {
                "hook": hook,
                "field": field,
                "regex": f"^{re.escape(detail)}$" if detail else "",
                "sound": self.v_sound_simple.get() or "tool_generic",
                "cooldown_ms": 500,
                "enabled": True,
                "label": label,
                "detail": detail,
            }
        self.settings.setdefault("events", []).append(binding)
        self._save()
        self._refresh_event_lists()
        verb = binding.get("label") or binding.get("hook")
        self.status.configure(text=f"bound: when {verb} → {binding['sound']}", fg=ACCENT)

    def _delete_event(self) -> None:
        selection = self.lst_events.curselection()
        if not selection:
            return
        events = self.settings.get("events") or []
        index = selection[0]
        if 0 <= index < len(events):
            events.pop(index)
        self._save()
        self._refresh_event_lists()

    def _test_event(self) -> None:
        selection = self.lst_events.curselection()
        if not selection:
            return
        binding = (self.settings.get("events") or [])[selection[0]]
        self.engine.play(binding.get("sound") or "tool_generic", force=True, event="event_test")

    def _clear_monitor(self) -> None:
        try:
            (PLUGIN_DIR / "events.jsonl").write_text("", encoding="utf-8")
        except Exception:
            pass
        self._refresh_event_lists()

    # --------------------------------------------------------------- tab: alerts

    def _build_alerts(self) -> None:
        tab = tk.Frame(self.tabs, bg=BG)
        self.tabs.add(tab, text="ALERTS")

        left = tk.Frame(tab, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        left.pack(side="left", fill="both", expand=True, padx=(0, 6), pady=8)
        tk.Label(left, text="WHAT HAPPENED", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).pack(anchor="w", padx=10, pady=6)
        self.lbl_alerts_empty = tk.Label(
            left, text="Nothing has happened yet. Warnings and test alerts show here.",
            bg=PANEL, fg=DIM, font=("Consolas", 9), justify="left", wraplength=460)
        self.lbl_alerts_empty.pack(anchor="w", padx=10, pady=(0, 4))
        self.lst_alerts = tk.Listbox(left, bg=ROW, fg=TEXT, selectbackground=SELECT_BG,
                                     relief="flat", highlightthickness=0)
        self.lst_alerts.pack(fill="both", expand=True, padx=10)
        row = tk.Frame(left, bg=PANEL)
        row.pack(fill="x", padx=10, pady=8)
        tk.Button(row, text="CLEAR", command=self._clear_alerts, bg=ROW, fg=WARN,
                  relief="flat", padx=10).pack(side="left")
        tk.Button(row, text="TEST ALERT", command=self._test_alert, bg=ROW, fg=ACCENT,
                  relief="flat", padx=10).pack(side="left", padx=6)

        right_section = Collapsible(tab, "ALERT SETTINGS", key="alerts_thresholds", panel=self)
        right_section.frame.pack(side="left", fill="both", expand=True, pady=8)
        right = right_section.body
        tk.Label(right, text="WHAT TO WARN ME ABOUT", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 11, "bold")).pack(anchor="w", padx=10, pady=6)
        alerts = self.settings.get("alerts") or {}
        kinds = alerts.get("kinds") or {}
        self.alert_vars: dict[str, tk.BooleanVar] = {}
        for kind, label in (("model_dropout", "model dropouts / API errors"),
                            ("context", "context window filling up"),
                            ("stall", "turns that stall"),
                            ("intervention", "approvals / interventions needed"),
                            ("turn_failed", "failed turns")):
            var = tk.BooleanVar(value=bool(kinds.get(kind, True)))
            tk.Checkbutton(right, text=label, variable=var, bg=PANEL, fg=TEXT,
                           selectcolor=CHECK_BG, activebackground=PANEL,
                           command=self._save_alerts).pack(anchor="w", padx=10, pady=1)
            self.alert_vars[kind] = var

        th = tk.Frame(right, bg=PANEL)
        th.pack(fill="x", padx=10, pady=(10, 2))
        self.v_ctx_pct = tk.IntVar(value=int(alerts.get("context_pct", 80)))
        self.v_stall_min = tk.IntVar(value=int(alerts.get("stall_min", 5)))
        self.v_repeat_min = tk.IntVar(value=int(alerts.get("repeat_min", 10)))
        for label, var, lo, hi in (("CONTEXT %", self.v_ctx_pct, 0, 100),
                                   ("STALL MIN", self.v_stall_min, 0, 120),
                                   ("REPEAT MIN", self.v_repeat_min, 0, 240)):
            tk.Label(th, text=label, bg=PANEL, fg=DIM).pack(side="left", padx=(0, 2))
            tk.Spinbox(th, from_=lo, to=hi, width=5, textvariable=var, bg=ROW, fg=TEXT,
                       insertbackground=TEXT, buttonbackground=ROW, relief="flat").pack(side="left", padx=(0, 10))
        tk.Button(right, text="APPLY", command=self._save_alerts, bg=ROW, fg=ACCENT,
                  relief="flat", padx=10).pack(anchor="w", padx=10, pady=6)
        tk.Label(right, text="Balloons are raised by the tray icon; sounds use error/approval.",
                 bg=PANEL, fg=DIM, font=("Consolas", 8)).pack(anchor="w", padx=10)

        self._refresh_alerts()

    # --------------------------------------------------------------- tab: help

    def _build_help(self) -> None:
        tab = tk.Frame(self.tabs, bg=BG)
        self.tabs.add(tab, text="HELP")
        box = tk.Frame(tab, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        box.pack(fill="both", expand=True, padx=0, pady=8)

        tk.Label(box, text="HOW CHIRP WORKS", bg=PANEL, fg=ACCENT,
                 font=("Consolas", 13, "bold")).pack(anchor="w", padx=14, pady=(12, 6))
        bullets = (
            "chirp plays a short sound for things Hermes does: a chime when a session starts, "
            "a tick when a prompt is sent, a click for each tool, a sting when a reply finishes.",
            "To hear everything once, press PLAY THE TOUR — each sound is labelled with its event.",
            "Sounds come in sets. Pick one under SOUND SET on the Sounds tab; GET MORE PACKS "
            "downloads genre sets from the library.",
            "To replace one sound, drag a .wav onto its row on the Sounds tab, or use "
            "My sounds → ADD WAV….",
            "Profiles are saved setups: SAVE AS… in the header, then switch from the dropdown. "
            "Auto profiles switch by the clock.",
            "For variety, tick ROTATE SOUND SETS in Settings → PACKS and choose which sets "
            "take turns; each new session plays the next one.",
            "Everything is stored in one settings file (below). Hermes re-reads it within a "
            "second, so changes apply while you listen.",
        )
        for line in bullets:
            row = tk.Frame(box, bg=PANEL)
            row.pack(fill="x", padx=14, pady=2)
            tk.Label(row, text="•", bg=PANEL, fg=ACCENT,
                     font=("Consolas", 10, "bold")).pack(side="left", anchor="n")
            tk.Label(row, text=line, bg=PANEL, fg=TEXT, wraplength=1000, justify="left",
                     font=("Consolas", 10)).pack(side="left", padx=(6, 0), anchor="w")

        controls = tk.Frame(box, bg=PANEL)
        controls.pack(fill="x", padx=14, pady=(14, 4))
        tk.Button(controls, text="PLAY THE TOUR", command=self._play_tour, bg=ROW, fg=ACCENT,
                  relief="flat", padx=12).pack(side="left")
        tk.Button(controls, text="GET MORE PACKS", command=self._open_pack_browser, bg=ROW,
                  fg=TEXT, relief="flat", padx=12).pack(side="left", padx=8)
        tk.Button(controls, text="OPEN FOLDER", command=self._open_folder, bg=ROW, fg=TEXT,
                  relief="flat", padx=12).pack(side="left")
        self.lbl_tour = tk.Label(controls, text="", bg=PANEL, fg=ACCENT,
                                 font=("Consolas", 9))
        self.lbl_tour.pack(side="left", padx=12)

        path_row = tk.Frame(box, bg=PANEL)
        path_row.pack(fill="x", padx=14, pady=(8, 12))
        tk.Label(path_row, text="WHERE SETTINGS LIVE", bg=PANEL, fg=DIM).pack(side="left")
        tk.Label(path_row, text=str(self.path), bg=PANEL, fg=TEXT,
                 font=("Consolas", 8)).pack(side="left", padx=8)
        tk.Label(box, text="SHORTCUTS   Ctrl+1…8 tabs · F1 Help · Ctrl+T test all · "
                           "Ctrl+M mute · Ctrl+S save · Ctrl+F search · Esc clear",
                 bg=PANEL, fg=DIM, font=("Consolas", 8)).pack(anchor="w", padx=14, pady=(0, 10))

    def _play_tour(self) -> None:
        """Narrate every sound once: name + event label, played in order."""
        names = [(stem, label) for stem, label in cs.SOUNDS]
        if not names:
            return

        def step(index: int) -> None:
            if index >= len(names):
                self.lbl_tour.configure(text="tour finished")
                return
            stem, label = names[index]
            self.lbl_tour.configure(text=f"{index + 1}/{len(names)}  {stem} — {label}")
            self._preview(stem)
            self.root.after(self.durations.get(stem, 300) + 900, lambda: step(index + 1))

        self._flush_save()
        step(0)

    def _save_alerts(self) -> None:
        alerts = self.settings.setdefault("alerts", {})
        alerts["kinds"] = {kind: bool(var.get()) for kind, var in self.alert_vars.items()}
        alerts["context_pct"] = int(self.v_ctx_pct.get())
        alerts["stall_min"] = int(self.v_stall_min.get())
        alerts["repeat_min"] = int(self.v_repeat_min.get())
        self._save()

    def _alerts_path(self) -> Path:
        return PLUGIN_DIR / "alerts.jsonl"

    def _refresh_alerts(self) -> None:
        lines = cs.tail_lines(self._alerts_path(), 200, max_bytes=128 * 1024)
        self.lst_alerts.delete(0, "end")
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except Exception:
                continue
            stamp = str(entry.get("ts", ""))[11:19]
            self.lst_alerts.insert("end", f"{stamp}  [{entry.get('severity','info'):7s}] "
                                          f"{entry.get('kind','?'):13s} {entry.get('message','')}")
        if hasattr(self, "lbl_alerts_empty"):
            if self.lst_alerts.size():
                self.lbl_alerts_empty.pack_forget()
            else:
                self.lbl_alerts_empty.pack(anchor="w", padx=10, pady=(0, 4), before=self.lst_alerts)
        try:
            self._alerts_after = self.root.after(2500, self._refresh_alerts)
        except Exception:
            pass

    def _clear_alerts(self) -> None:
        try:
            self._alerts_path().write_text("", encoding="utf-8")
        except Exception:
            pass
        self._refresh_alerts()

    def _test_alert(self) -> None:
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "test",
                 "severity": "warning", "message": "test alert from the control panel", "detail": ""}
        try:
            with open(self._alerts_path(), "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
            self.engine.play("approval", force=True, event="test_alert")
        except Exception:
            pass
        self._refresh_alerts()

    def _apply_to_ui(self) -> None:
        if self._save_timer is not None:
            self._flush_save()
        self._muted = True
        try:
            self._reload_from_disk()
            self.pack_dir = self.engine._pack_dir()
            self.durations = {name: self._duration(name) for name, _ in cs.SOUNDS}
            self.v_enabled.set(bool(self.settings.get("enabled", True)))
            self.v_volume.set(float(self.settings.get("volume", 0.6)) * 100)
            self.v_gap.set(int(self.settings.get("min_gap_ms", 90)))
            self.v_surfaces.set(",".join(self.settings.get("surfaces", ["cli", "tui", "desktop"])))
            if hasattr(self, "v_think"):
                self.v_think.set(bool(self.settings.get("think_sounds", False)))
            if hasattr(self, "v_rotate"):
                self.v_rotate.set(bool((self.settings.get("pack_rotation") or {}).get("enabled", False)))
            self._refresh_rotation_label()
            self._refresh_pack_choices()
            self.v_pack.set(str(self.settings.get("pack", "default")))
            morph = self.settings.get("morph") or {}
            for key, var in self.morph_vars.items():
                var.set(float(morph.get(key, cs.DEFAULTS["morph"][key])))
            self.v_reverse.set(bool(morph.get("reverse", False)))
            self._render_rows()
            self._refresh_profiles()
            self._refresh_library()
            self._refresh_volume_labels()
            self._refresh_alert_controls()
        finally:
            self._muted = False

    def _refresh_alert_controls(self) -> None:
        """Show the alert thresholds of the profile that is actually playing."""
        alerts = self.settings.get("alerts") or {}
        kinds = alerts.get("kinds") or {}
        try:
            self.v_ctx_pct.set(int(alerts.get("context_pct", 80)))
            self.v_stall_min.set(int(alerts.get("stall_min", 5)))
            self.v_repeat_min.set(int(alerts.get("repeat_min", 10)))
            for kind, var in getattr(self, "alert_vars", {}).items():
                var.set(bool(kinds.get(kind, True)))
        except Exception:
            pass

    def _bird_size(self, preset: str) -> None:
        import chirp_pet
        ok, message = chirp_pet.set_size(preset)
        self.status.configure(text=f"bird size: {preset}" if ok else f"bird: {message}",
                              fg=ACCENT if ok else WARN)

    def _bird_visibility(self, show: bool) -> None:
        import chirp_pet
        ok, message = (chirp_pet.show() if show else chirp_pet.hide())
        self.status.configure(text=("bird shown" if show else "bird hidden") if ok else f"bird: {message}",
                              fg=ACCENT if ok else WARN)


def _ask(title: str, initial: str) -> str | None:
    from tkinter import simpledialog
    return simpledialog.askstring("chirp", title, initialvalue=initial)


def _requested_tab(argv: list[str] | None = None) -> str | None:
    """`--tab NAME` opens the panel straight on that tab (used by the tray)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if "--tab" in args:
        index = args.index("--tab")
        if index + 1 < len(args):
            return args[index + 1]
    return None


def main() -> None:
    wanted_tab = _requested_tab()
    guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        guard.bind(("127.0.0.1", 57323))
        guard.listen(1)
    except OSError:
        # Another panel is up: hand it the tab request instead of starting a second window.
        try:
            with socket.create_connection(("127.0.0.1", 57323), timeout=1.0) as client:
                client.sendall((wanted_tab or "show").encode("utf-8"))
        except OSError:
            pass
        _log("another panel is already running; forwarded tab request")
        try:
            guard.close()
        except Exception:
            pass
        return
    try:
        root = TkinterDnD.Tk() if DND_AVAILABLE else tk.Tk()
        panel = Panel(root)
        panel._listen_for_tab_requests(guard)
        if wanted_tab:
            root.after(0, lambda: panel.select_tab(wanted_tab))
        root.mainloop()
    except Exception:
        _log(traceback.format_exc())
        raise
    finally:
        try:
            guard.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
