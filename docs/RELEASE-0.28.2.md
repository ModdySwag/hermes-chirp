# chirp 0.28.2: the Studio catches up with the panel

The Studio was a good-looking subset of the Tk panel. This release finishes the job: every page the panel has, the Studio has too, and `hermes chirp ui` now opens the Studio window unless you ask for the tray.

## The Studio is the desktop surface

`hermes chirp ui` opens a WebView2 window with the Studio in it. `hermes chirp ui --tray` still opens the tray, and the tray has both entries: **Open Studio…** (WebView2) and **Control panel…** (Tk). If pywebview or WebView2 is missing, it falls back to the Tk panel. Both read the same `settings.json`, so nothing is duplicated behind the scenes.

pywebview is pinned in the installer (`>=6,<7`), so a fresh install gets the window without extra steps.

## An application menu bar

File, Edit, View, Tools and Help, with the usual keys (F5 reload, Alt+F/E/V/T/H, Escape returns to the menu title). File has reload, export, import and close. View jumps to any page. Tools runs the cue test, the mute toggle, diagnostics and the settings folder. About shows the version that is actually loaded.

## Effects, for real

A new page with a global morph (pitch, tape, crush, echo, wobble, reverse) and a per-cue override that layers on top. Both write through a new API that clamps every value server-side, and the state now returns the effective morph and the per-cue map, so the sliders show the settings you saved instead of resetting to defaults on reload.

## My sounds

The library tab, as a page: every WAV in the active set's `custom/` folder with its length, size and the cues that use it. Audition through the engine, assign any custom or pack file to any cue, clear an assignment, upload with or without a cue, delete into the plugin's `trash/` folder, or drag a `.wav` onto the page. Uploads and deletes invalidate the pack listing immediately.

## Custom events

The trigger list, the plain-language WHEN/NAME/PLAY form, the advanced hook/field/regex/cooldown box, and the live monitor, all in the Studio. `GET /api/events` returns the bindings, the presets and the tail of `events.jsonl`; `POST /api/events` validates a replacement list. The WHEN presets moved into `chirp.py`, so the panel and the Studio read one list.

## Alerts

A page with the master switch, tray balloons, the five kinds, the context/stall/repeat thresholds, a real test alert and the recent `alerts.jsonl` entries. Settings write into the active profile, where they belong. The three alert selects on the Settings page became a shortcut to this page.

## Utilities

Diagnostics copy and save (the same redacted bundle the CLI and panel write), settings export and import (tagged, validated through `chirp_settings`), and buttons that open the settings, plugin and custom-WAV folders. File > Import and Tools > Save diagnostics are real menu items now.

## Fixes

- A custom WAV named directly in an event binding now resolves from `custom/`; it used to fall back to `tool_generic`.
- `build_state` carries `morph`, `per_sound_morph`, `assign` and the sound library, which fixes the Effects cards and gives My sounds its assignment chips.
- The pack snapshot carries each pack's WAV and custom names, so a cached state build still never globs.
- The Studio fetches events and alerts after the first state reply, so the sidebar counts are right on load.

## Under the hood

197 tests (up from 180), including the new Studio API surface: sound library and assignment, upload without a cue, trash delete with assignment pruning, audition restore, events validation and monitor, alerts merge into the active profile, export/import round-trip, diagnostics zip members, and the open-folder allow-list. The panel smokes and the doctor still run in the gate.

The site and the guide are on 0.28.2, with fresh screenshots of the menu bar, Effects, My sounds, Custom events and Alerts.

MIT. Source: https://github.com/ModdySwag/hermes-chirp
