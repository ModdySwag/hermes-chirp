# Contributing

Thanks for looking. chirp is small on purpose: a sound layer for Hermes, a control panel, a local
Studio, and packs of WAVs. Keep changes in that shape.

## Before you send a change

```powershell
python tools/gate.py
py -3.11 -m ruff check __init__.py chirp.py chirp_dsp.py app tests tools --select F
```

`tools/gate.py` is the one command: unit tests, the two panel smokes (they need Tk), plugin
validation and the doctor. It must pass. The gate falls back to the interpreter running it, so
`python tools/gate.py` works from a fresh clone. If you add a feature, add the test that would have
caught it missing. On Windows, `app\install_ui.ps1` creates `app\.venv` with `uv`
(Python 3.11) and installs `pystray`, `pillow`, `tkinterdnd2` and `numpy`.

## What belongs where

- `__init__.py` — CLI, slash commands, and the hook registration Hermes calls.
- `chirp.py` — the engine: hook handlers, the player thread and its buffer cache, profiles and
  rotation.
- `chirp_dsp.py` — the morphers (reverse, tape, pitch, crush, echo, wobble). `humanise` is a per-play
  pitch offset, not a stage. Pure functions over a buffer.
- `app/` — the Tk panel, the Studio server and page, settings, packs, diagnostics.
- `sounds/` — the default pack, rendered from a recipe (see `docs/` and the README).
- `packs/` — one folder per set: `pack.json` plus the sixteen cue WAVs. `tools/make-pack-index.py`
  rebuilds the zips and the index.

## Sound packs

A pack is a folder with `pack.json` (title, description, tags) and the sixteen stems listed in
`tools/make-pack-index.py`. WAV, mono or stereo, 16-bit PCM. Keep peaks under -1 dBFS; the engine
applies the user's volume after your file. Send a pack as a pull request with the folder only — the
zips are generated.

## House rules

- No new dependencies in the plugin itself. The panel's venv extras (`pystray`, `pillow`,
  `tkinterdnd2`, plus the optional `numpy` fast path) are optional and must stay optional.
- Windows plays through `winsound`; Linux and macOS are supported through `paplay`/`pw-play`/`aplay`/`ffplay`
  and `afplay`. Everything must still import and run on every platform.
- No network calls outside the pack index and pack downloads.
- Settings stay in one `settings.json`; the panel, the CLI and the Studio all read and write the same
  keys, and a profile is an overlay that never copies itself into the base layer.
- Match the existing voice in docs and messages: dry, specific, no sales words.

## Reporting instead of coding

Bugs and ideas are welcome as issues. For security, see `SECURITY.md` — mail `admin@moddys.net`
rather than opening a public issue.
