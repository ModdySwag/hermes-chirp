# chirp 0.28.1 — one lock, one loudness band, a keyboard-first Studio

**Every surface now shares one settings lock.** The panel, tray, Studio and CLI
each load `settings.json`, change a key and rewrite the file; when two writes
landed in the same few milliseconds one was silently lost (measured: a tray
volume edit against a Studio mute). `chirp_lock.py` holds an OS byte-range /
`flock` on a `<file>.lock` sibling — released by the operating system when a
holder dies, so a crash cannot wedge it — and every surface now runs its whole
read-modify-write under it. The rotation pointer steps inside the same lock and
re-reads the index there, so two engines starting together can no longer both
write `index + 1` and skip a set. While proving that, a second engine race
surfaced and is fixed: `_settings()` stamped its one-second cache before
filling it, so a thread arriving mid-read saw a completely empty settings dict.

**The panel got the hover and window behaviour its rules promised.** Tips now
walk the whole window instead of the notebook only, attach to real controls
rather than static labels, and cover the profile picker, master volume, gap,
surfaces, sound set, filter, search and sort (plus SAVE AS, DELETE, PRESETS,
ADVANCED and UNDO). Narrowing below 1100 px no longer dumps you on a tab of
ttk's choosing — the panel remembers the tab you were reading, selects the
nearest survivor and restores it when the window widens. The first-run
"press PLAY THE TOUR" cue survives the tab-changed handler.

**Studio: cues are selectable from the keyboard, and the palette is a real
dialog.** Rows are listbox options with a roving tabindex and `aria-selected`:
Tab reaches the selected cue, Enter/Space opens it, the arrows walk the list.
The command palette traps Tab inside its scrim, restores focus to whatever
opened it on Escape, keeps arrow keys working after tabbing onto an item and
announces the highlight (`role=listbox` + `aria-activedescendant`). At 428 px
the top bar wraps, the filters wrap and the cue grid drops to four columns:
no sideways scroll, every control on screen.

**The pack library is loudness-consistent.** Measured across 512 cues, pack
medians spanned 14.5 dB — asmr-soft sat 10.5 dB under heavy-metal — 79 cues
were more than 3 dB from their own pack median, and 13 files were byte-identical
across genres. The new `tools/normalize-pack-audio.py` (BS.1770 K-weighted,
gated) gives each pack one gain toward the −19.59 LUFS library median, clipped
to ±6 dB and by the pack's peak (never above −1 dBFS); cues outside ±3 dB are
nudged to the boundary, also peak-limited; shared cues get a small per-pack
pitch offset. asmr-soft keeps its soft character (+5 dB is its safe maximum),
3 peak-limited cues remain just outside the band, and no cue is shared any more.
The rebuilt zips ship as the **packs-v2** release; `DEFAULT_INDEX_URL` and
`packs.json` both name it.

**The 512 source WAVs left the clone.** They were 84 MB of PCM the plugin never
ships. They now live in the **packs-src-v2** release asset,
`tools/fetch-pack-sources.py` pulls them back (sha256 pinned) and
`tools/make-pack-index.py` rebuilds zips and the index. A fresh clone is 5.5 MB
instead of ~85 MB; history was rewritten before anyone depended on it.

**CI now matches the product.** The workflow runs on `windows-latest` and
`ubuntu-latest`, installs numpy 2.4.6 on both (the exact frame-scaling path was
otherwise always skipped) and runs all three panel smokes natively on Windows.

**Smaller correctness work.** `requires_hermes` is `>=0.23.5`, the version the
plugin is actually validated on. `tests/test_pack_audio.py` pins the stem set,
duplicate freedom, peak ceiling and cue lengths. `tests/test_settings_lock.py`
drives six separate processes through 120 locked increments, proves a crashed
holder releases the lock, and proves 80 concurrent rotation advances land
exactly on 80.

Tests: 180 run; 4 audio checks skip on a clone that has not fetched the pack
sources. `tools/gate.py` PASS; ruff F clean; CI green on Linux and Windows.
