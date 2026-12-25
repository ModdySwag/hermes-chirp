# chirp — sound effects for Hermes

**A Hermes plugin that gives the CLI a voice: a chime on boot, a tick when a prompt is sent, a click for each tool, a sting when a turn lands, a buzz on errors, and a warp chirp when the model changes.**

chirp is an observer-only plugin: it listens to Hermes lifecycle hooks and plays a short WAV from a local pack. It never blocks a turn, never changes a tool result, and fails silent if there is no audio device.

![chirp Studio — every cue, one console](docs/screenshots/studio-console.png)

## What it does

| Moment | Hook | Sound |
|---|---|---|
| Hermes starts (interactive CLI) | plugin load | `boot` |
| Session begins | `on_session_start` | `boot` |
| You send a prompt | `pre_llm_call` | `prompt` |
| A reply starts streaming (opt-in) | `on_stream_start` | `think` |
| A tool starts | `pre_tool_call` | `tool_term`, `tool_write`, `tool_read`, `tool_net`, `tool_browser`, `tool_generic` |
| A turn finishes | `post_llm_call` | `done` |
| A turn fails | `on_session_end` (failed) | `error` |
| A turn is interrupted | `on_session_end` (interrupted) | `stop` |
| `/model`, or the running model changes | `pre_command` / model tracking | `model` |
| `/new`, `/clear` | `pre_command` | `boot` |
| An approval is asked | `pre_approval_request` | `approval` |
| A subagent starts | `subagent_start` | `subagent` |
| Context is compacted | `post_compaction` | `compact` |

Surfaces default to `cli`, `tui` and `desktop`. Bots (Telegram, Discord, …) stay silent unless you add their platform name. `pre_tool_call` carries no platform, so chirp resolves it from the session that produced the call, and stays silent for a session it has not seen.

## Requirements

- Hermes 0.23 or newer.
- Python 3.11 or newer, with Tk, for the panel and tray. Hermes and Pillow 13 both require at least 3.11.
- `uv`, used by `app/install_ui.ps1` to build the panel and tray venv.
- The installer puts `pystray`, `pillow`, `tkinterdnd2`, `numpy` and `pywebview` (the WebView2 Studio window) in `app/.venv`. `numpy` is an optional fast path for sample scaling; playback works without it.
- Playback: `winsound` on Windows; `paplay`, `pw-play`, `aplay` or `ffplay` on Linux; `afplay` on macOS.
  Linux and macOS are implemented and exercised in CI, but the maintainer has not played them on physical
  audio hardware; the doctor names the package to install when no player is found.
- On Linux the panel also needs `python3-tk` and a pystray backend (XOrg or GTK).

## Quick start

The plugin lives in the profile's plugins directory:

```
$HERMES_HOME/plugins/chirp/
```

Enable it once:

```bash
hermes plugins enable chirp
hermes chirp doctor          # audio backend, pack, every expected WAV, config
hermes chirp test            # play the whole pack with labels
hermes chirp play model      # play one sound
```

In a session:

```
/chirp                  # status
/chirp off              # mute
/chirp on               # unmute
/chirp volume 0.4       # 0.0 - 1.0
/chirp test             # one tick
```

`hermes chirp volume 0.4` works from the shell too, and `hermes chirp list` prints the pack and the event map.

The common operations are also on the CLI:

```bash
hermes chirp profile list | use <name> | save <name> | delete <name> | duplicate <src> <dst> | rename <old> <new>
hermes chirp preset  list | install <name>
hermes chirp pack    list | use <name> | new <name> | delete <name>
hermes chirp pack    rotate [on|off|show|next|set <pack> ...]   # a new set each session
hermes chirp event   list | add <hook> <sound> [--field F] [--regex R] [--cooldown-ms N] | remove <n>
hermes chirp alert test
hermes chirp diagnostics [--zip PATH]     # redacted settings, doctor, logs, tails
hermes chirp config get [key] | set <key> <value> | unset <key>   # dotted keys work: alerts.context_pct
hermes chirp trace on | off               # hook tracing to logs/chirp-trace.log
hermes chirp stats                        # hook-firing counts from events.jsonl (not play counts)
```

Profile and pack commands edit the same `settings.json` the panel writes, so the two stay in sync.

Run every local gate in one command: `python tools/gate.py` (unit tests, both panel smokes, plugin validation and the doctor when `hermes` is on PATH).

## Install and uninstall

Install from the repository — Hermes clones it into `<HERMES_HOME>/plugins/chirp/` and enables it:

```bash
hermes plugins install ModdySwag/hermes-chirp --enable
```

From a folder instead: put it in `<HERMES_HOME>/plugins/chirp/`, then `hermes plugins enable chirp`. Restart
Hermes once after the first install (plugins are discovered once per process). In Hermes Desktop the same
controls live in **Capabilities ▸ Plugins**, including removing it.

```bash
hermes plugins remove chirp
```

That deletes the plugin folder, and with it chirp's own settings, logs and any WAV you replaced in place.
Sound packs installed from the library live in `<HERMES_HOME>/chirp-packs/` and are left alone; delete that
folder as well if you want them gone.

If you installed the tray, quit it from its menu, then remove its autostart value and the Start Menu
shortcut. `hermes plugins remove` leaves both behind:

```powershell
Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name ChirpTray -ErrorAction SilentlyContinue
Remove-Item (Join-Path ([Environment]::GetFolderPath('Programs')) 'chirp.lnk') -ErrorAction SilentlyContinue
```

## Control panel and tray

`hermes chirp ui` opens the Studio in a WebView2 window on the live settings; `hermes chirp ui --tray` opens the tray, and tray → Control panel… opens the native Tk console. The panel is a dark Tk window with every knob in one place:

![chirp's native control panel](docs/screenshots/panel-sounds.png)

- master on/off, master volume, minimum gap between sounds, surfaces, pack
- THINKING TICK (opt-in): a soft tick when a reply starts streaming
- collapsible sections (▾/▸) that remember their state — MASTER, PREFERENCES, ASSIGN A SOUND, SWITCH BY TIME OF DAY, LIVE MONITOR, ALERT SETTINGS — and View → Sections hides/shows whole tabs
- one row per sound: on/off, level (a share of master), length (trim the WAV in milliseconds), gap (cooldown before that sound can repeat), and a play button
- TEST ALL walks the pack; RESET returns to defaults
- COPY DIAGNOSTICS puts a support summary on the clipboard; SAVE DIAGNOSTICS ZIP writes the same bundle as a file (`chirp-diagnostics-<time>.zip` next to the plugin)

Every change is written to `settings.json` beside the plugin and picked up by the running gateway within a second — no restart.

`hermes chirp studio` serves the same settings as a local web console on `127.0.0.1` (an unguessable token in the URL gates the API). It hydrates live from the engine: master volume, mute, per-cue on/off, level, length, gap, morph and preview all write straight to `settings.json`. Opened from disk (`app/studio.html`) it falls back to demo data.

The full guide — every command, every setting, the Studio API, the pack format and the troubleshooting table — lives in [`docs/guide/index.html`](docs/guide/index.html). Release notes for this build are in [`docs/RELEASE-0.28.4.md`](docs/RELEASE-0.28.4.md); the publish order is in [`tools/RELEASE-CHECKLIST.md`](tools/RELEASE-CHECKLIST.md).

The tray icon (right-click) is the everyday control surface. It carries: a live status line; sounds on/off; Profile; Sound set (incl. rotation and install); Volume presets plus ±10%; Test sound (every cue, a play-all tour, per-cue mutes); Silence windows (15 min → rest of day, until 08:00, clear); Alerts (master, balloons, thresholds, kinds); Sound types; Surfaces; and an Advanced submenu (minimum gap, per-cue mutes, per-surface levels, morph presets, Start with Windows, open settings/folders, copy diagnostics, help, about). Items that need deep configuration open the panel straight on the right tab. Every write re-reads settings.json first, so the tray can never revert an edit made in the Studio, panel or CLI. The bird also lives in the Hermes prompt as a pet; resize it from tray > Bird, panel > View > Bird, or `hermes chirp pet size tiny|small|medium|large|xl|<0.1-3>` (`/chirp pet size …`), and `hermes chirp pet hide|show` toggles it. To install the tray's little venv and register it at login:

```powershell
powershell -ExecutionPolicy Bypass -File <plugin>\app\install_ui.ps1
```

That creates `<plugin>\app\.venv` with `uv` (Python 3.11), installs `pystray`, `pillow`, `tkinterdnd2` and
`numpy`, writes `HKCU\...\Run\ChirpTray`, and starts it hidden. `-NoAutostart` or `-NoStart` skip either half.

Settings file: `<plugin>\settings.json`. Shape:

```json
{
  "enabled": true, "volume": 0.6, "min_gap_ms": 90,
  "surfaces": ["cli", "tui", "desktop"], "pack": "default",
  "per_sound": {
    "boot":  {"enabled": true, "volume": 1.0, "trim_ms": 0, "gap_ms": 220},
    "done":  {"enabled": true, "volume": 0.8, "trim_ms": 1400, "gap_ms": 400}
  }
}
```

`trim_ms: 0` means full length; `volume` on a sound is a multiplier of the master.

## Profiles, morpher, library, alerts

**Profiles** snapshot everything (levels, morph, assignments, quiet hours, surface volumes) under a name. The header dropdown loads one; SAVE AS… creates one; DELETE removes it. Profiles are **overlays**: the default layer underneath is never overwritten, and edits made while a profile is active save into that profile. **Auto profiles** switch by the clock: add a rule like `22:00 → 07:00 = night`, and that profile applies without touching anything (windows wrap past midnight, first match wins). Export/Import move a whole setup as JSON.

**Morpher** — PITCH (±12 semitones), TAPE (0.5×–2× speed/pitch), CRUSH (16→3 bits), ECHO, WOBBLE and REVERSE are applied when the sound is loaded, so playback stays instant. HUMANISE picks a fresh random pitch offset in cents at each play, so repeats never sound identical. RANDOMIZE rolls a new character; RESET MORPH clears it. Per-sound overrides sit on the right of the MORPH tab — pick a sound, dial it in, CLEAR OVERRIDE to fall back to global. SAVE AS NEW SOUND… writes the morphed result into the pack and assigns it to that event.

**Library** — ADD WAV… copies a file into the pack's `custom/` folder, AUDITION plays it, DELETE removes it. ASSIGN TO EVENT swaps any event's sound for a custom or pack file; CLEAR restores the default.

**Alerts** — the ALERTS tab lists everything worth intervening on: model dropouts / API errors, the context window filling past a threshold (settable %), turns that stall past N minutes, approvals and human-input requests, and failed turns. Each kind can be toggled; alerts are rate-limited per kind (REPEAT MIN) and written to `alerts.jsonl`, and the tray raises a balloon for warnings/errors. Alert sounds use `error`/`approval` and deliberately ignore quiet hours.

**Options** — quiet hours (mute window; empty disables), per-surface volume (`cli=1.0, tui=0.8`), open-folder, reload, DUPLICATE SOUND SET (copies the current pack so you can edit it), GET MORE PACKS (browse and download genre packs), and **ROTATE SOUND SETS** — tick it and choose a list; each new session plays the next set in turn. Rotation state lives in `rotation.json` beside the settings file, so a restart does not reset the order.

**Events — bind anything Hermes emits.** The EVENTS tab lists observer hooks chirp listens to but does not act on by itself: `post_tool_call`, `pre_verify`, `pre/post_auxiliary_call`, `on_session_open/reset/finalize/delete`, `on_skill_lifecycle`, `subagent_stop`, `agent_loop_stopped`, `post_approval_response`, `on_human_input_request/resolved`, `kanban_task_completed/blocked`, `post_curator_run`, `on_stream_start/end`. Add a binding: pick a hook, a field (`tool_name`, `command`, `aux_task`, `model`, `skill`, `task_id`, `status`, `reason`, `surface`, `platform`, or any), an optional regex, a sound, and a cooldown. The right-hand **live monitor** records every firing (hook + scalar fields) to `events.jsonl`, so you can watch what your setup actually emits and then bind what you want.

**Drag and drop.** Drop a `.wav` on any sound row to replace that sound (it lands in `custom/` and is assigned). Drop files on the LIBRARY list to add them, on the EVENTS list to point a binding at them, on the PROFILES list to import a settings JSON, or drop a folder on OPTIONS to install it as a pack. Inside the panel, drag a library item onto a sound row or onto a binding to assign it.

## Configuration

Settings live in `<plugin>\settings.json` (edit them with `hermes chirp config ...`, or `/chirp` for the common ones):

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | master switch |
| `volume` | `0.6` | applied to the samples in memory |
| `surfaces` | `[cli, tui, desktop]` | platforms that get sound |
| `pack` | `default` | folder under `sounds/`, or under `$HERMES_HOME/chirp-packs/` |
| `pack_index_url` | `""` | pack library index for GET MORE PACKS; empty uses the GitHub `packs-v2` release index |
| `session_sounds` | `true` | boot chime |
| `turn_sounds` | `true` | prompt, done, error, stop |
| `tool_sounds` | `true` | per-tool clicks |
| `model_sounds` | `true` | model-change warp |
| `ui_sounds` | `true` | approvals, subagents, compaction |
| `think_sounds` | `false` | opt-in tick when a reply starts streaming |
| `pack_rotation` | `{enabled: false, packs: []}` | `{enabled, packs}` — rotate sound sets per session |
| `min_gap_ms` | `90` | global floor between sounds |

Sound plays on the machine running the gateway. A Desktop app pointed at a remote gateway plays there,
not on the laptop in front of you.

Hard kill switch: `HERMES_CHIRP=0` in the environment.

## Custom packs

A pack is a folder of mono 16-bit WAVs named after the sounds above. Drop one in either place:

```
$HERMES_HOME/plugins/chirp/sounds/<pack>/
$HERMES_HOME/chirp-packs/<pack>/
```

then set `pack: <pack>`. Missing files fall back to `tool_generic.wav`, and playback simply stays quiet when a file is absent.

### Get more packs

OPTIONS → **GET MORE PACKS** reads a `packs.json` index, lists every pack with its size and installed state, and installs the ones you select:

1. Download to a temp file, checking the declared size as it lands.
2. Verify the SHA-256 from the index; a mismatch deletes the download and says so.
3. Extract only members under `<pack-id>/` (anything with `..`, an absolute path or a different root is refused).
4. Move the finished folder into `$HERMES_HOME/chirp-packs/<pack-id>/`, which survives plugin updates, then switch the panel to it (and save `pack` for Hermes).

The default index is the `packs-v2` GitHub release asset (`https://github.com/ModdySwag/hermes-chirp/releases/download/packs-v2/packs.json`); type any other `packs.json` URL (a local `file://` path or a dev server works) in the PACK LIBRARY field. Publishing instructions: `tools/RELEASE-PACKS.md`. The 512 source WAVs are not in the clone (they would add ~84 MB); fetch them with `tools/fetch-pack-sources.py` from the `packs-src-v2` release, then rebuild with `tools/make-pack-index.py`. The index shape is:

```json
{"schema": 1, "base_url": "https://github.com/ModdySwag/hermes-chirp/releases/download/packs-v2/",
 "packs": [{"id": "lofi-study", "title": "Lofi Study", "description": "...",
            "tags": ["lofi"], "zip": "lofi-study.zip", "bytes": 1304764, "sha256": "..."}]}
```

Build or refresh it with `python tools/make-pack-index.py --base-url <url>`; the zips sit next to it.

## How the default pack was made

The 16 WAVs under `sounds/default/` were rendered with [earshot](https://github.com/Leonxlnx/earshot) — CPU-only, code-rendered from CC0/public-domain recordings — then converted to 44.1 kHz mono 16-bit. The masters (24-bit/48 kHz stereo) are in `sounds/_raw/` (not shipped). Everything earshot renders belongs to whoever rendered it, so this pack is yours to use.

## How it works (the short version)

- One daemon thread and a bounded queue; Windows plays from RAM via `winsound.PlaySound(SND_MEMORY)`,
  Linux runs `paplay`/`pw-play`/`aplay`/`ffplay`, and macOS runs `afplay`, each on one temp WAV.
- Decoded PCM frames are cached per sound — at most 32 entries, least-recently-used first. Volume is applied
  on each play, and a settings change does not clear the cache.
- A global `min_gap_ms` floor plus a 220 ms per-sound floor stop tool loops from machine-gunning.
- Every hook is wrapped: a raising or slow sound can never fail a turn.

**Privacy & safety:** local by default. The plugin reads its own WAV files and writes an optional trace log
when you ask it to. It has no telemetry and captures no audio. The one network path is the pack library:
opening it or installing a pack fetches the `packs.json` index and the pack zips over HTTP(S), by design.

## Licence

MIT — see [`LICENSE`](LICENSE). Third-party packages, fonts and the sound packs' provenance are listed in
[`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md).

Cheers Moddy !

---

**More from Moddy:** [the whole portfolio — every project and page in one place →](https://moddys.net/portfolio/)
