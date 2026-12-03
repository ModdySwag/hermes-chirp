# chirp 0.27.1 — release notes

A sound layer for Hermes. Sixteen cues across the session, turn and tool lifecycle, a control panel,
profiles that follow the day, and now a local web Studio. Everything is local, everything is optional,
and a sound never breaks a turn.

## What's new since 0.24.0

**The Studio.** `hermes chirp studio` serves a local page on `127.0.0.1` with a token generated for that
run. It reads and writes the same `settings.json` the panel and the CLI use, so a change lands in the
running gateway within a second.

- *Sounds* — master volume and mute, one row per cue with on/off, level, length, gap, morph presets,
  preview, reset, and Replace WAV (your own file lands in the pack's `custom/` folder and is assigned
  to that cue).
- *Profiles* — use, create, duplicate and delete profiles. A new profile snapshots the layer that is
  playing right now. Auto rules are edited in place, with a live day-plan summary.
- *Sound sets* — installed packs with cue counts and Use, a rotation switch with per-set checkboxes,
  and a library that reads any `packs.json` index (GitHub release or a local file), installs in the
  background with progress, verifies sha256 before unpacking, and deletes a set safely.
- *Settings* — thinking tick, minimum gap, surfaces, quiet hours, and the three alert thresholds.

**Under it.** The Studio API is token-gated and profile-aware: `GET /api/state`, `/api/pack/index`,
`/api/pack/job`; `POST /api/settings`, `/api/play`, `/api/profile`, `/api/auto_profile`,
`/api/pack/install`, `/api/pack/delete`, `/api/sound/file`. Sound ids are whitelisted and every number
is clamped.

**Desktop is on by default.** `surfaces` now ships as `cli,tui,desktop`. If a surface is
still silent, `/chirp status` names the one you are on and `hermes chirp doctor` names it;
`/chirp on desktop` (or `on telegram`) adds it without editing JSON.

**Fixed while proving it.** The app grid could grow past the viewport, which pushed controls out of
click range on short windows; the sidebar now scrolls instead of disappearing. Both were real layout
bugs, not cosmetic ones.

**Tests.** The gate now runs 86 tests (one skipped when numpy is absent), both panel smokes, plugin
validation and the doctor. `python tools/gate.py` is still the one command.

## Install (from source — no binary yet)

```powershell
# 1. copy the plugin into your Hermes profile
#    <profile>\plugins\chirp\  <-  __init__.py  chirp.py  chirp_dsp.py  plugin.yaml  app\
hermes plugins enable chirp

# 2. the optional panel/tray venv (pystray, pillow, tkinterdnd2)
powershell -ExecutionPolicy Bypass -File <plugin>\app\install_ui.ps1

# 3. check it
hermes chirp doctor
hermes chirp play boot

# 4. the Studio
hermes chirp studio
```

Requirements: Hermes with plugin support. Playback uses `winsound` on Windows, `paplay`/`pw-play`/`aplay`
(PulseAudio, PipeWire, ALSA) on Linux, and `afplay` on macOS. Python 3.11 for the panel venv. No network calls except the pack index and pack downloads.

## Honest limits

- Playback needs an audio backend: winsound on Windows, a PulseAudio/PipeWire/ALSA player on Linux,
  afplay on macOS. The doctor names the backend it found, or the packages to install.
- The default pack library URL points at the `packs-v1` GitHub release on `ModdySwag/hermes-chirp`;
  a local `file://` index works if you would rather keep the packs on disk.
- The thinking tick is opt-in and plays only when that group is enabled.
- The Studio is a localhost surface, not a remote control: it binds 127.0.0.1 and refuses requests
  without the run's token.

## Verified for this build

- `python tools/gate.py` — 86 tests, both smokes, validate, doctor.
- Studio proven in a real browser: volume, mute, per-cue toggles and levels, preview, profiles
  (duplicate/use/delete), auto rules, settings, a file:// library with two installs, rotation, WAV
  replace, and pack delete.
- The release checklist lives in `tools/RELEASE-CHECKLIST.md`; the full guide is `docs/guide/index.html`.
