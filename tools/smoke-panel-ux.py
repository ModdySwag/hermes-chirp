"""Smoke the panel's hover affordances, narrow-window tab handling and first-run cue.

Pins three 0.28.1 fixes:
  * every on-screen control in the top bar and Sounds tab has a hover explainer
    (the audit found 14 controls with none, and 48 tips wasted on static labels);
  * shrinking below 1100 px lands on Sounds — not on whatever tab ttk picked —
    and the tab you were reading returns when the window widens again;
  * the first-run status line survives the tab-changed handler.

    app/.venv/Scripts/python.exe tools/smoke-panel-ux.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "app"
for entry in (str(REPO_ROOT), str(APP_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import chirp_panel  # noqa: E402

# GitHub's Windows runner gives the script a cp1252 stdout; labels carry ▾ and ….
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("  ok  " if ok else "  FAIL") + f" {label}")
    if not ok:
        FAILS.append(label)


def selected_title(panel) -> str:
    return panel._tab_meta[panel.tabs.index(panel.tabs.select())][1]


def wait_width(root, predicate, timeout: float = 5.0) -> bool:
    """Pump Tk until the real window width matches; CI window managers are slow."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate(root.winfo_width()):
            return True
        time.sleep(0.02)
    return False


def walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from walk(child)


def build(settings_path: Path, geometry: str = "1180x780"):
    os.environ["CHIRP_SETTINGS"] = str(settings_path)
    root = tk.Tk()
    root.geometry(geometry)
    panel = chirp_panel.Panel(root)
    root.update()
    return root, panel


def scenario_tooltips(root, panel) -> None:
    print("scenario 1: hover explainers reach every named control")
    named = {
        "profile combobox": panel.cmb_profile,
        "SAVE AS…": None,
        "DELETE": None,
        "PRESETS ▾": None,
        "ADVANCED": panel.btn_mode,
        "UNDO": panel.btn_undo,
        "master volume": panel.scale_volume,
        "gap spinbox": panel.spn_gap,
        "WHERE TO PLAY": panel.ent_surfaces,
        "SEARCH": panel.ent_search,
        "SHOW": panel.cmb_filter,
        "SORT": panel.cmb_sort,
        "SOUND SET": panel.cmb_pack,
    }
    labels = {"SAVE AS…", "DELETE", "PRESETS ▾"}
    for widget in walk(root):
        if isinstance(widget, (tk.Button, tk.Menubutton)):
            try:
                text = str(widget.cget("text"))
            except Exception:
                text = ""
            if text in labels:
                named[text] = widget
    for label, widget in named.items():
        check(widget is not None and bool(getattr(widget, "_chirp_tip", False)),
              f"{label} has a tip")
    labelled = [w for w in walk(root) if isinstance(w, tk.Label) and getattr(w, "_chirp_tip", False)]
    check(not labelled, f"no tips on static labels ({len(labelled)} found)")


def scenario_tabs(root, panel) -> None:
    print("scenario 2: narrow window keeps the user's place")
    # A CI window manager applies geometry whenever it likes, so pin the width the
    # panel reads.  No update() inside the patches: a pending Configure callback
    # would re-apply the real width and fight the scenario.
    with mock.patch.object(root, "winfo_width", return_value=1180):
        panel.tabs.select(1)  # Effects
        panel._apply_ui_mode()
        check(selected_title(panel) == "Effects", "Effects selected at 1180")
    with mock.patch.object(root, "winfo_width", return_value=1080):
        panel._apply_ui_mode()
        check(selected_title(panel) == "Sounds", f"narrow window lands on Sounds ({selected_title(panel)})")
    with mock.patch.object(root, "winfo_width", return_value=1180):
        panel._apply_ui_mode()
        check(selected_title(panel) == "Effects", f"widening restores Effects ({selected_title(panel)})")


def scenario_first_run(tmp: Path) -> None:
    print("scenario 3: first-run cue survives the tab handler")
    settings = tmp / "fresh-home" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    root, panel = build(settings)
    root.update()
    text = str(panel.status.cget("text"))
    check("first run" in text, f"status reads the first-run cue ({text!r})")
    check(selected_title(panel) == "Help", "a new install opens on Help")
    root.destroy()


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="chirp-ux-") as tmpname:
        tmp = Path(tmpname)
        settings = tmp / "settings.json"
        settings.write_text(json.dumps({"ui_mode": "advanced", "window_geometry": "1180x780"}),
                            encoding="utf-8")
        root, panel = build(settings)
        try:
            scenario_tooltips(root, panel)
            scenario_tabs(root, panel)
        finally:
            root.destroy()
        scenario_first_run(tmp)
    if FAILS:
        print(f"FAIL: {len(FAILS)} check(s) failed")
        return 1
    print("PASS: panel hover, narrow-tab and first-run behaviour")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
