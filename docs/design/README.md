# chirp Studio — design direction (2026-12-03)

Status: **concept prototype**, not wired to the engine. `studio.html` is the visual target.

## The honest scope

chirp's shipped panel is Tkinter. Tk can be made calmer, denser and better typeset, but it cannot
reach a current high-end standard: no real corner radii, shadows, transforms, page transitions,
variable fonts, or responsive CSS. That ceiling is structural, not a matter of more polish.

There are three real routes:

1. **Tk evolution** — tokens, spacing, Segoe UI Variable + Cascadia, better hierarchy, hover cues.
   Safe, ships inside the existing window, 1–2 days. Ceiling: still visibly a Tk app.
2. **Web Studio (recommended)** — a self-contained HTML/CSS/JS surface served by a stdlib
   `http.server` on `127.0.0.1`, with a one-time token, reading/writing the same settings.json and
   calling the same engine for playback. `hermes chirp studio` opens it. No new dependencies.
   This is the only route that can look and behave like a modern product while staying a plugin.
3. **Native shell / WebView2** — not viable for a catalog plugin (installer, runtime, signing,
   dual codebase). Out of scope.

Keep Tk as the tray/fallback surface either way; never make the web surface mandatory.

## Design system (prototype)

- Surface archetype: **Operate** (cues, toggles, levels) with a **Monitor** inspector.
- Palette: graphite ink, warm **brass/sodium** accent (`#e7a54f` dark, `#8c5a12` light), amber
  warning, green success, red danger. Deliberately no teal, no blue/violet gradients.
- Type: Segoe UI Variable Text for UI, Cascadia Code for values; tabular numerics.
- Spacing 4/8/12/16/22; radii 10/14; one elevation level; hairline borders instead of glow.
- Motion: 160–220 ms fades/slides, hover colour, command palette; `prefers-reduced-motion` kills it.
- Components: sidebar nav, profile capsule, master card, segmented filters, sound rows with
  switches/sliders, sticky inspector, profile cards, settings rows, command palette, toast.

## What the prototype proves

- Full console composition at 1440×900: sidebar, top bar, master, 16-cue list, inspector.
- Working interactions: nav pages, filters, toggles, master mute, preview feedback, morph chips,
  theme switch, Ctrl/Cmd+K command palette with keyboard navigation, responsive rail at 900 px.
- Accessibility: semantic buttons, ARIA switches/pressed states, focus-visible rings, 44 px rows,
  reduced-motion support.

## Build phases if approved

1. **Studio shell + Sounds** — local server, token, `/api/state`, `/api/settings`, `/api/play`;
   wire the prototype to live settings. (2–3 days)
2. **Profiles + Settings + Packs** — rotation, presets, alerts, pack browsing/install progress.
3. **Polish** — tray/Studio parity, startup path, single-instance guard, packaged screenshots,
   optional PWA offline shell. Keep Tk panel as fallback throughout.

## Constraints to respect

- Stdlib-first; no Electron/WebView dependency. Playback: winsound (Windows), paplay/pw-play/aplay (Linux), afplay (macOS).
- One settings.json, profile overlay rules unchanged; engine stays the only player.
- Bind 127.0.0.1 only; random token in the URL; no settings/secrets in HTML.
- The prototype uses inline stroke icons; `C:\Program Files\Iconset` is a packaged Electron app,
  not a loose SVG library, so it is not a drop-in icon source.
