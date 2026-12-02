# chirp — sound effects for Hermes

**A Hermes plugin that gives the CLI a voice: a chime on boot, a tick when a prompt is sent, a click for each tool, a sting when a turn lands, a buzz on errors, and a warp chirp when the model changes.**

chirp is an observer-only plugin: it listens to Hermes lifecycle hooks and plays a short WAV from a local pack. It never blocks a turn, never changes a tool result, and fails silent if there is no audio device.

## What it does

| Moment | Hook | Sound |
|---|---|---|
| Hermes starts (interactive CLI) | plugin load | `boot` |
| Session begins | `on_session_start` | `boot` |
| You send a prompt | `pre_llm_call` | `prompt` |
| A tool starts | `pre_tool_call` | `tool_term`, `tool_write`, `tool_read`, `tool_net`, `tool_browser`, `tool_generic` |
| A turn finishes | `post_llm_call` | `done` |
| A turn fails | `on_session_end` (failed) | `error` |
| A turn is interrupted | `on_session_end` (interrupted) | `stop` |
| `/model`, or the running model changes | `pre_command` / model tracking | `model` |
| `/new`, `/clear` | `pre_command` | `boot` |
| An approval is asked | `pre_approval_request` | `approval` |
| A subagent starts | `subagent_start` | `subagent` |
| Context is compacted | `post_compaction` | `compact` |

Surfaces default to `cli` and `tui`. Bots (Telegram, Discord, …) stay silent unless you add their platform name. `pre_tool_call` carries no platform, so chirp resolves it from the session that produced the call, and stays silent for a session it has not seen.

## Quick start

The plugin lives in the profile's plugins directory:

```
$HERMES_HOME/plugins/chirp/
```

Enable it once:

```bash
hermes plugins enable chirp
hermes chirp doctor          # winsound, pack, every expected WAV, config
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

## Configuration

Settings live under `plugins.entries.chirp.settings` (edit them with `hermes plugins config chirp`, or `/chirp` for the common ones):

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | master switch |
| `volume` | `0.6` | applied to the samples in memory |
| `surfaces` | `[cli, tui]` | platforms that get sound |
| `pack` | `default` | folder under `sounds/`, or under `$HERMES_HOME/chirp-packs/` |
| `session_sounds` | `true` | boot chime |
| `turn_sounds` | `true` | prompt, done, error, stop |
| `tool_sounds` | `true` | per-tool clicks |
| `model_sounds` | `true` | model-change warp |
| `ui_sounds` | `true` | approvals, subagents, compaction |
| `min_gap_ms` | `90` | global floor between sounds |

Hard kill switch: `HERMES_CHIRP=0` in the environment.

## Custom packs

A pack is a folder of mono 16-bit WAVs named after the sounds above. Drop one in either place:

```
$HERMES_HOME/plugins/chirp/sounds/<pack>/
$HERMES_HOME/chirp-packs/<pack>/
```

then set `pack: <pack>`. Missing files fall back to `tool_generic.wav`, and playback simply stays quiet when a file is absent.

## How the default pack was made

The 16 WAVs under `sounds/default/` were rendered with [earshot](https://github.com/Leonxlnx/earshot) — CPU-only, code-rendered from CC0/public-domain recordings — then converted to 44.1 kHz mono 16-bit. The masters (24-bit/48 kHz stereo) are in `sounds/_raw/` (not shipped). Everything earshot renders belongs to whoever rendered it, so this pack is yours to use.

## How it works (the short version)

- One daemon thread and a bounded queue; `winsound.PlaySound(SND_MEMORY)` plays from RAM, so no file I/O per event.
- Samples are scaled for volume once and cached per (sound, volume).
- A global `min_gap_ms` floor plus a 220 ms per-sound floor stop tool loops from machine-gunning.
- Every hook is wrapped: a raising or slow sound can never fail a turn.

**Privacy & safety:** everything is local. No network calls, no telemetry, no audio capture — the plugin only reads its own WAV files and writes an optional trace log when you ask it to.

Cheers Moddy !
