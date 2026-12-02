"""chirp control panel — every knob for the Hermes sound layer in one window.

Pure Tkinter: no dependencies beyond the standard library.  The panel writes settings.json next to
the plugin, which the plugin re-reads within a second, so every change is live.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import traceback
import wave
from pathlib import Path

import tkinter as tk
from tkinter import ttk

HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE.parent
sys.path.insert(0, str(PLUGIN_DIR))

import chirp as engine_mod  # noqa: E402
import chirp_settings as cs  # noqa: E402

BG = "#0a0f12"
PANEL = "#101a1f"
ROW = "#0d1518"
ACCENT = "#2fd4c8"
DIM = "#6f8f95"
TEXT = "#d7e6e8"
WARN = "#ffb057"

LOG = PLUGIN_DIR / "panel.log"


def _log(message: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except Exception:
        pass


class Ctx:
    """Minimal ctx for the engine: settings.json already carries every value the panel edits."""

    def get_config(self, key, default=None):
        return default


class Panel:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings_path = self._find_settings()
        self.settings = cs.load(self.settings_path)
        self.engine = engine_mod.Chirp(Ctx())
        self.pack_dir = self.engine._pack_dir()
        self.durations = {name: self._duration(name) for name, _ in cs.SOUNDS}
        self.vars: dict[str, dict] = {}
        self._saving = False
        self._build()

    # ---------------------------------------------------------------- plumbing

    def _find_settings(self) -> Path:
        override = os.environ.get("CHIRP_SETTINGS")
        if override:
            return Path(override)
        return PLUGIN_DIR / "settings.json"

    def _duration(self, name: str) -> int:
        try:
            with wave.open(str(self.pack_dir / f"{name}.wav"), "rb") as reader:
                return int(round(1000.0 * reader.getnframes() / (reader.getframerate() or 44100)))
        except Exception:
            return 300

    def _save(self, *_args) -> None:
        if self._saving:
            return
        self._saving = True
        try:
            self._collect()
            cs.save(self.settings_path, self.settings)
            self.status.configure(text=f"saved {time.strftime('%H:%M:%S')} · {self.settings_path.name}",
                                  fg=ACCENT)
            self.engine._settings_at = -10.0  # engine re-reads immediately for the next preview
        except Exception as exc:
            _log(f"save failed: {exc}\n{traceback.format_exc()}")
            self.status.configure(text=f"save failed: {exc}", fg=WARN)
        finally:
            self._saving = False

    def _collect(self) -> None:
        s = self.settings
        s["enabled"] = bool(self.v_enabled.get())
        s["volume"] = round(float(self.v_volume.get()) / 100.0, 2)
        s["min_gap_ms"] = int(self.v_gap.get())
        surfaces = [part.strip() for part in self.v_surfaces.get().split(",") if part.strip()]
        s["surfaces"] = surfaces or ["cli"]
        s["pack"] = self.v_pack.get()
        per = {}
        for name, row in self.vars.items():
            trim_pct = float(row["trim"].get())
            dur = self.durations.get(name, 300)
            trim_ms = 0 if trim_pct >= 99.5 else int(dur * trim_pct / 100.0)
            per[name] = {
                "enabled": bool(row["on"].get()),
                "volume": round(float(row["level"].get()) / 100.0, 2),
                "trim_ms": trim_ms,
                "gap_ms": int(row["gap"].get()),
            }
        s["per_sound"] = per

    def _preview(self, name: str) -> None:
        self._collect()
        cs.save(self.settings_path, self.settings)
        self.engine._settings_at = -10.0
        self.engine.play(name, force=True, event="panel_preview")

    def _reset(self) -> None:
        self.settings = cs.load(self.settings_path)
        for key in ("enabled", "volume", "min_gap_ms", "surfaces", "pack"):
            self.settings[key] = cs.DEFAULTS[key]
        self.settings["per_sound"] = {}
        cs.save(self.settings_path, self.settings)
        self._reload_vars()

    # -------------------------------------------------------------------- ui

    def _build(self) -> None:
        self.root.title("chirp — Hermes sounds")
        self.root.configure(bg=BG)
        self.root.geometry("860x680")
        self.root.minsize(780, 560)

        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TScale", background=PANEL, troughcolor="#1b2b31")
        self.root.option_add("*Font", ("Consolas", 10))

        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=14, pady=(12, 4))
        tk.Label(header, text="CHIRP", bg=BG, fg=ACCENT,
                 font=("Consolas", 20, "bold")).pack(side="left")
        tk.Label(header, text="  sound layer for Hermes", bg=BG, fg=DIM,
                 font=("Consolas", 10)).pack(side="left", pady=(8, 0))
        self.status = tk.Label(header, text="", bg=BG, fg=DIM, font=("Consolas", 9))
        self.status.pack(side="right")

        master = tk.Frame(self.root, bg=PANEL, highlightbackground="#1d333a", highlightthickness=1)
        master.pack(fill="x", padx=14, pady=6)

        self.v_enabled = tk.BooleanVar(value=bool(self.settings.get("enabled", True)))
        tk.Checkbutton(master, text="ENABLED", variable=self.v_enabled, command=self._save,
                       bg=PANEL, fg=TEXT, selectcolor=ROW, activebackground=PANEL,
                       activeforeground=ACCENT, font=("Consolas", 10, "bold"),
                       highlightthickness=0, bd=0).grid(row=0, column=0, padx=10, pady=8, sticky="w")

        tk.Label(master, text="VOLUME", bg=PANEL, fg=DIM).grid(row=0, column=1, padx=(14, 4))
        self.v_volume = tk.DoubleVar(value=float(self.settings.get("volume", 0.6)) * 100)
        ttk.Scale(master, from_=0, to=100, variable=self.v_volume, length=180,
                  command=lambda _v: self._save()).grid(row=0, column=2, padx=4, pady=8)
        self.lbl_volume = tk.Label(master, text="", bg=PANEL, fg=ACCENT, width=4)
        self.lbl_volume.grid(row=0, column=3, padx=(2, 12))
        self.v_volume.trace_add("write", lambda *_: self.lbl_volume.configure(
            text=f"{int(float(self.v_volume.get()))}%"))

        tk.Label(master, text="MIN GAP", bg=PANEL, fg=DIM).grid(row=0, column=4, padx=(10, 4))
        self.v_gap = tk.IntVar(value=int(self.settings.get("min_gap_ms", 90)))
        tk.Spinbox(master, from_=0, to=2000, increment=10, width=6, textvariable=self.v_gap,
                   command=self._save, bg=ROW, fg=TEXT, insertbackground=TEXT,
                   buttonbackground=ROW, relief="flat").grid(row=0, column=5, padx=4)

        tk.Label(master, text="SURFACES", bg=PANEL, fg=DIM).grid(row=1, column=0, padx=10, pady=(0, 8), sticky="w")
        self.v_surfaces = tk.StringVar(value=",".join(self.settings.get("surfaces", ["cli", "tui"])))
        tk.Entry(master, textvariable=self.v_surfaces, bg=ROW, fg=TEXT, insertbackground=TEXT,
                 relief="flat", width=24).grid(row=1, column=1, columnspan=3, sticky="w", pady=(0, 8))
        self.v_surfaces.trace_add("write", lambda *_: self._save())

        tk.Label(master, text="PACK", bg=PANEL, fg=DIM).grid(row=1, column=4, padx=(10, 4), pady=(0, 8), sticky="w")
        packs = sorted(p.name for p in engine_mod.SOUNDS_DIR.iterdir() if p.is_dir()) or ["default"]
        self.v_pack = tk.StringVar(value=str(self.settings.get("pack", "default")))
        tk.OptionMenu(master, self.v_pack, *packs, command=lambda _v: self._save()).configure(
            bg=ROW, fg=TEXT, activebackground=PANEL, activeforeground=ACCENT, relief="flat",
            highlightthickness=0)
        master.grid_columnconfigure(3, weight=1)

        # table header
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=14, pady=(8, 0))
        for text, width in (("SOUND", 18), ("", 4), ("LEVEL", 22), ("LENGTH", 22), ("GAP", 7), ("", 4)):
            tk.Label(head, text=text, bg=BG, fg=DIM, width=width, anchor="w",
                     font=("Consolas", 9)).pack(side="left", padx=2)

        # scrollable rows
        outer = tk.Frame(self.root, bg=BG)
        outer.pack(fill="both", expand=True, padx=14, pady=4)
        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0)
        bar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        self.rows_frame = tk.Frame(canvas, bg=BG)
        self.rows_frame.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=self.rows_frame, anchor="nw")
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        self._reload_vars()

        footer = tk.Frame(self.root, bg=BG)
        footer.pack(fill="x", padx=14, pady=10)
        tk.Button(footer, text="TEST ALL", command=self._test_all, bg=PANEL, fg=ACCENT,
                  relief="flat", activebackground=ROW, activeforeground=ACCENT,
                  font=("Consolas", 10, "bold"), padx=12).pack(side="left")
        tk.Button(footer, text="RESET", command=self._reset, bg=PANEL, fg=WARN,
                  relief="flat", activebackground=ROW, activeforeground=WARN,
                  font=("Consolas", 10), padx=10).pack(side="left", padx=8)
        tk.Label(footer, text=str(self.settings_path), bg=BG, fg=DIM,
                 font=("Consolas", 8)).pack(side="right")

        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)

    def _reload_vars(self) -> None:
        for child in self.rows_frame.winfo_children():
            child.destroy()
        self.vars = {}
        per = self.settings.get("per_sound") or {}
        for index, (name, hint) in enumerate(cs.SOUNDS):
            cfg = cs.sound_cfg(self.settings, name)
            bg = ROW if index % 2 == 0 else PANEL
            row = tk.Frame(self.rows_frame, bg=bg)
            row.pack(fill="x", pady=1)

            tk.Label(row, text=name, bg=bg, fg=TEXT, width=18, anchor="w",
                     font=("Consolas", 10, "bold")).pack(side="left", padx=(8, 2))
            on = tk.BooleanVar(value=cfg["enabled"])
            tk.Checkbutton(row, variable=on, command=self._save, bg=bg, fg=TEXT,
                           selectcolor=bg, activebackground=bg, highlightthickness=0,
                           bd=0).pack(side="left", padx=2)

            level = tk.DoubleVar(value=cfg["volume"] * 100)
            ttk.Scale(row, from_=0, to=100, variable=level, length=150,
                      command=lambda _v: self._save()).pack(side="left", padx=6)
            level_label = tk.Label(row, text=f"{int(cfg['volume'] * 100)}%", bg=bg, fg=DIM, width=4)
            level_label.pack(side="left")
            level.trace_add("write", lambda *_a, v=level, lbl=level_label: lbl.configure(
                text=f"{int(float(v.get()))}%"))

            dur = self.durations.get(name, 300)
            trim = tk.DoubleVar(value=100.0 if cfg["trim_ms"] <= 0 else 100.0 * cfg["trim_ms"] / max(dur, 1))
            ttk.Scale(row, from_=5, to=100, variable=trim, length=150,
                      command=lambda _v: self._save()).pack(side="left", padx=6)
            trim_label = tk.Label(row, text="", bg=bg, fg=DIM, width=7)
            trim_label.pack(side="left")

            def _trim_text(t=trim, d=dur, lbl=trim_label):
                pct = float(t.get())
                lbl.configure(text="full" if pct >= 99.5 else f"{int(d * pct / 100)}ms")
            trim.trace_add("write", lambda *_a, f=_trim_text: f())
            _trim_text()

            gap = tk.IntVar(value=cfg["gap_ms"])
            tk.Spinbox(row, from_=0, to=5000, increment=10, width=5, textvariable=gap,
                       command=self._save, bg=bg, fg=TEXT, insertbackground=TEXT,
                       buttonbackground=bg, relief="flat").pack(side="left", padx=6)

            tk.Button(row, text="▶", command=lambda n=name: self._preview(n), bg=bg, fg=ACCENT,
                      relief="flat", activebackground=bg, activeforeground=ACCENT,
                      font=("Consolas", 11, "bold")).pack(side="left", padx=4)

            self.vars[name] = {"on": on, "level": level, "trim": trim, "gap": gap}

    def _test_all(self) -> None:
        names = [name for name, _ in cs.SOUNDS]

        def step(i: int) -> None:
            if i >= len(names):
                return
            self._preview(names[i])
            self.root.after(self.durations.get(names[i], 300) + 900, lambda: step(i + 1))

        step(0)


def main() -> None:
    try:
        root = tk.Tk()
        Panel(root)
        root.mainloop()
    except Exception:
        _log(traceback.format_exc())
        raise


if __name__ == "__main__":
    main()
