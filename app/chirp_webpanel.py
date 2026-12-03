"""chirp web panel — the Studio in a native desktop window (WebView2).

The Tk panel and the Studio are two implementations of the same console; this
launcher makes the Studio *be* the desktop panel: it starts the token-gated
Studio server exactly like `hermes chirp studio`, then points a WebView2 window
at it.  No browser chrome, one stylesheet, one codebase.

Falls back to the Tk panel when pywebview/WebView2 is unavailable, so a machine
without the runtime still gets a working control panel.

    app/.venv/Scripts/pythonw.exe app/chirp_webpanel.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = APP_DIR.parent
sys.path[:0] = [str(PLUGIN_DIR), str(APP_DIR)]

import chirp as engine_mod  # noqa: E402
import chirp_studio  # noqa: E402


class Ctx:
    """The tiny host surface the engine reads outside Hermes."""

    def get_config(self, key, default=None):
        return default


def _version() -> str:
    try:
        text = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
        match = re.search(r"^version:\s*([^\s#]+)", text, re.MULTILINE)
        return match.group(1) if match else "?"
    except Exception:
        return "?"


def _open_tk_panel() -> int:
    panel = APP_DIR / "chirp_panel.py"
    if not panel.is_file():
        return 2
    subprocess.Popen([sys.executable, str(panel)], cwd=str(APP_DIR), close_fds=True)
    return 0


def main() -> int:
    try:
        import webview
    except Exception:
        # No pywebview in this venv: the Tk panel is the honest fallback.
        return _open_tk_panel()

    settings = Path(os.environ.get("CHIRP_SETTINGS") or (PLUGIN_DIR / "settings.json"))
    engine = engine_mod.Chirp(Ctx())
    ctx = chirp_studio.StudioContext(engine, settings, APP_DIR / "studio.html", _version())
    try:
        server = chirp_studio.make_server(ctx, 0)
    except Exception:
        return _open_tk_panel()

    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/?token={ctx.token}"
    try:
        webview.create_window("chirp studio", url, width=1180, height=780,
                              min_size=(1040, 660), text_select=True)
        webview.start()
    except Exception:
        # WebView2 runtime missing/broken: fall back rather than show nothing.
        return _open_tk_panel()
    finally:
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
