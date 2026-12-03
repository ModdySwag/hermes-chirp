# Third-party notices

chirp itself is MIT — see [`LICENSE`](LICENSE). This file lists the third-party code and assets that
ship with, or are installed for, the plugin.

## Python packages

| Package | Version | Licence | Notes |
|---|---|---|---|
| [pystray](https://pypi.org/project/pystray/) | 0.19.5 | LGPLv3 | Tray icon. Installed from PyPI by `app/install_ui.ps1`; not bundled in this repository or the plugin. |
| [Pillow](https://pypi.org/project/pillow/) | 13.0.0 | MIT-CMU | Image loading for the tray and panel; `pystray` requires it. |
| [tkinterdnd2](https://pypi.org/project/tkinterdnd2/) | 0.7.0 | MIT | Drag and drop for the Tk panel. Bundles the tkdnd Tcl extension; see the package for tkdnd's own licence. |
| [numpy](https://pypi.org/project/numpy/) | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | Optional fast path for sample scaling. Playback works without it. |
| [six](https://pypi.org/project/six/) | 1.17.0 | MIT | `pystray` requires it; chirp does not use `six` directly. |

The installer asks `uv` for `pystray`, `pillow`, `tkinterdnd2` and `numpy`; `six` is present in the
tray environment because `pystray` requires it.

## Fonts (site assets)

The product page and guide load two fonts when served from moddys.net:

- **IBM Plex Mono** — SIL Open Font License 1.1.
- **Archivo** — SIL Open Font License 1.1.

These fonts are site assets, not part of the plugin.

## Sound packs

The shipped WAVs were rendered with [earshot](https://github.com/Leonxlnx/earshot) from
CC0/public-domain recordings. Everything earshot renders belongs to whoever rendered it, so the
packs are yours to use.
