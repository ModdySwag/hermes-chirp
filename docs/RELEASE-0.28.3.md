# chirp 0.28.3: the last two morph controls, and a copy pass

A small release after 0.28.2.

## Per-cue humanise and reverse

The per-cue override card now carries all seven morph fields. `humanise` adds a random pitch offset in cents at play time, which is what makes repeat cues sound slightly different; `reverse` plays that one cue backwards. Both clamp server-side like the rest, and both survive a reload.

## The override cue list follows the pack

The cue dropdown in that card was filled once at boot. It now rebuilds when the sound list changes, keeping the selected cue if it still exists, so switching sound sets no longer leaves a stale list.

## Copy

The Studio headings, the product page and this guide had a pass with a humanizer's eye: headings name the feature ("Sixteen cues, from boot to done", "One cue can sound different from the rest") instead of selling it, the section tags are concrete, and the taglines and clipped fragments are gone. No behaviour changed in that pass.

## Tests

197 tests. The per-cue morph test now pins `humanise` and `reverse` alongside `pitch`.

MIT. Source: https://github.com/ModdySwag/hermes-chirp
