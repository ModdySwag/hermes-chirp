# chirp 0.28.0 — the tray becomes the everyday surface

**Tray menu, built out.** Right-clicking the bird now covers the common work
without opening the panel: a live status line, sounds on/off, profile, sound
set (with rotation), volume presets and nudges, every test cue plus a play-all
tour, silence windows, alert thresholds and kinds, sound-type groups, surfaces,
and an Advanced submenu (minimum gap, per-cue mutes, per-surface levels, morph
presets, autostart, folders, diagnostics, help). Items that need more open the
control panel on the matching tab.

**Writes can no longer revert other surfaces.** The tray used to save its
startup snapshot when it changed anything, which could undo edits made in the
Studio, panel or CLI while it sat idle. Every tray action now re-reads
`settings.json`, writes only the key it changed, and targets the profile that
is actually playing. The panel got the same treatment: its save-on-close path
merges its own edits onto a fresh read instead of writing the snapshot it
loaded at startup (CHIRP-06), and profile activation/deletion/import no longer
rebuild the whole file from stale state.

**The bird.** The app icon is now a chubby teal songbird drawn from primitives
at 4x and shipped as 16/24/32/48/64/128/256 px PNGs plus a multi-size `.ico`.
The panel uses it for the window and header; the Studio sidebar uses the same
mark; the tray loads the 64 px asset (with the old glyph as fallback). The same
bird is available as a Hermes pet (`hermes pets`) with a 9-state, 54-frame
sprite atlas: idle bob and blink, run both ways, wave, jump, failed, waiting,
review.

**Bird size controls.** Presets (tiny/small/medium/large/xl or 0.1–3.0) in tray > Bird, panel > View > Bird, `hermes chirp pet size …` and `/chirp pet size …`; `pet hide|show` toggles the pet.

**Docs.** The guide gained a tray-menu section and the surfaces default was
corrected to `cli,tui,desktop` in the README, guide intro and settings table.

**Faster where it matters.** The cue buffer now caches decoded PCM frames
instead of one scaled WAV per volume, so a volume sweep holds a single entry
(180 KiB) and each play costs about 0.5 ms. Hook firings batch their event-log
writes (one flush a second instead of an open/append/trim per hook), and the
Studio memoises the pack listing for two seconds, dropping it on install or
delete: `/api/state` went from 9.7 ms to 1.7 ms with 32 packs. The engine and
every app surface now share one clock implementation for auto profiles and
quiet hours (a malformed rule is skipped instead of raising), and every saved
profile is built by one deep-copying snapshot constructor.

**Fixes in the same build.** The tray honours `CHIRP_SETTINGS` (tests and
non-default homes), alert/cue-mute writes use flat dotted paths (they were
nesting `alerts.alerts` and `per_sound.per_sound`), and Volume's per-surface
entry no longer nests the whole Advanced menu. Windows toasts now say **chirp**
with the bird icon instead of **Python**: the installer registers a Start Menu
shortcut carrying `AppUserModelID=Moddy.Chirp`, and the tray sets the same ID
at startup.

Tests: 160 run, 0 skips with numpy 2.4.6; one numpy-conditional test skips when numpy is absent. Gate PASS.
