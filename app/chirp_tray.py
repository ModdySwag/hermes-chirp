"""chirp tray — a menubar icon for the Hermes sound layer.

Right-click: toggle sounds, pick a volume, audition a few sounds, open the control panel.
Runs on pythonw (no console). Single instance, guarded by a loopback socket.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE.parent
sys.path.insert(0, str(PLUGIN_DIR))

import chirp as engine_mod  # noqa: E402
import chirp_settings as cs  # noqa: E402

try:
    import pystray
    from PIL import Image, ImageDraw
except Exception as exc:  # pragma: no cover - the tray is optional
    (PLUGIN_DIR / "tray.log").open("a", encoding="utf-8").write(f"imports failed: {exc}\n")
    raise SystemExit(1)

LOCK_PORT = 57321
LOG = PLUGIN_DIR / "tray.log"
TITLE = "chirp — Hermes sounds"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008


def _log(message: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
        cs.rotate_log(LOG)
    except Exception:
        pass


class Ctx:
    def get_config(self, key, default=None):
        return default


class Tray:
    def __init__(self) -> None:
        self.path = PLUGIN_DIR / "settings.json"
        self.settings = cs.load(self.path)
        self.engine = engine_mod.Chirp(Ctx())
        self._title_timer: threading.Timer | None = None
        self.icon = pystray.Icon("chirp", self._image(), TITLE, self._menu())

    # ------------------------------------------------------------------ assets

    def _image(self) -> "Image.Image":
        size = 64
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((2, 2, 61, 61), fill=(10, 20, 24, 255), outline=(47, 212, 200, 255), width=3)
        for i, height in enumerate((10, 22, 34, 22, 10)):
            x = 16 + i * 7
            draw.rounded_rectangle((x, 32 - height // 2, x + 4, 32 + height // 2),
                                   radius=2, fill=(47, 212, 200, 255))
        return img

    # ------------------------------------------------------------------- menu

    def _menu(self) -> "pystray.Menu":
        sounds = [name for name, _ in cs.SOUNDS][:6]
        test_items = [pystray.MenuItem(name, self._play_action(name)) for name in sounds]
        return pystray.Menu(
            pystray.MenuItem("chirp: on", self._toggle,
                             checked=lambda _i: bool(self.settings.get("enabled", True))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Profile", self._profile_menu()),
            pystray.MenuItem("Volume", pystray.Menu(
                *[pystray.MenuItem(f"{pct}%", self._volume_action(pct),
                                   checked=self._is_volume(pct))
                  for pct in (25, 50, 75, 100)]
            )),
            pystray.MenuItem("Test sound", pystray.Menu(*test_items)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Silence for 1 hour", self._panic_hour),
            pystray.MenuItem("Control panel…", self._panel),
            pystray.MenuItem("Quit tray", self._quit),
        )

    def _profile_menu(self) -> "pystray.Menu":
        items = []
        auto = cs.auto_profile_for(self.settings)
        if auto and auto in (self.settings.get("profiles") or {}):
            items.append(pystray.MenuItem(f"auto: {auto}", None, enabled=False))
            items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("default", self._profile_action("default"),
                                      checked=self._is_profile("default")))
        for name in sorted(self.settings.get("profiles") or {}):
            items.append(pystray.MenuItem(name, self._profile_action(name),
                                          checked=self._is_profile(name)))
        return pystray.Menu(*items)

    # pystray rejects actions with more than two parameters, so bind data in closures.
    def _play_action(self, name: str):
        def play(_icon, _item):
            self._play(name)
        return play

    def _volume_action(self, pct: int):
        def set_volume(_icon, _item):
            self._volume(pct)
        return set_volume

    def _profile_action(self, name: str):
        def choose(_icon, _item):
            self._profile(name)
        return choose

    def _active_profile(self) -> str:
        auto = cs.auto_profile_for(self.settings)
        if auto and auto in (self.settings.get("profiles") or {}):
            return auto
        return str(self.settings.get("active_profile") or "default")

    def _is_profile(self, name: str):
        return lambda _i: self._active_profile() == name

    def _effective_alerts(self, settings: dict) -> dict:
        """Alerts from the profile that is actually playing, not just the base layer."""
        merged = dict(settings)
        name = cs.auto_profile_for(settings) or str(settings.get("active_profile") or "default")
        profile = (settings.get("profiles") or {}).get(name)
        if name != "default" and isinstance(profile, dict):
            merged.update(profile)
        return merged.get("alerts") or {}

    def _profile_signature(self, settings: dict | None = None):
        data = settings if settings is not None else self.settings
        return (tuple(sorted((data.get("profiles") or {}))),
                str(data.get("active_profile") or "default"),
                str(cs.auto_profile_for(data) or ""))

    def _is_volume(self, pct: int):
        return lambda _i: int(round(float(self.engine._volume()) * 100)) == pct

    # ---------------------------------------------------------------- actions

    def _persist(self) -> None:
        cs.save(self.path, self.settings)
        self.engine._settings_at = -10.0
        self.engine._effective_at = -10.0

    def _set(self, key: str, value) -> None:
        """Write into the layer that is actually playing: a profile overlay wins over the base."""
        name = str(self.settings.get("active_profile") or "default")
        profiles = self.settings.get("profiles")
        if name != "default" and isinstance(profiles, dict) and isinstance(profiles.get(name), dict):
            profiles[name][key] = value
        else:
            self.settings[key] = value

    def _profile(self, name: str) -> None:
        profiles = self.settings.get("profiles") or {}
        if name != "default" and name not in profiles:
            return
        self.settings["active_profile"] = name
        self._persist()
        self.icon.update_menu()
        _log(f"profile via tray: {name}")

    def _toggle(self, _icon, _item) -> None:
        self._set("enabled", not bool(self.engine._enabled()))
        self._persist()
        self.icon.update_menu()

    def _volume(self, pct: int) -> None:
        self._set("volume", pct / 100.0)
        self._persist()
        self._play("prompt")
        self.icon.update_menu()

    def _play(self, name: str) -> None:
        self.engine._settings_at = -10.0
        self.engine.play(name, force=True, event="tray")

    def _panic_hour(self, _icon=None, _item=None) -> None:
        """Silence everything for the next hour (quiet hours from now to now+1h)."""
        from datetime import datetime, timedelta

        now = datetime.now()
        end = now + timedelta(hours=1)
        self._set("quiet_hours", {"from": now.strftime("%H:%M"), "to": end.strftime("%H:%M")})
        self._persist()
        self._notify("Sounds are off for one hour", "chirp — panic")
        self.icon.update_menu()

    # ------------------------------------------------------------- notifications

    def _toasts_allowed(self) -> bool:
        """False when Windows notifications are off (Focus Assist / notification setting)."""
        if os.name != "nt":
            return True
        try:
            import winreg

            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"SOFTWARE\Microsoft\Windows\CurrentVersion\Notifications\Settings")
            try:
                value, _kind = winreg.QueryValueEx(key, "NOC_GLOBAL_SETTING_TOASTS_ENABLED")
                return bool(value)
            finally:
                winreg.CloseKey(key)
        except FileNotFoundError:
            return True
        except Exception:
            return True

    def _notify(self, message: str, title: str) -> bool:
        """Balloon when Windows allows it; otherwise flash the message in the tray tooltip."""
        if self._toasts_allowed():
            try:
                self.icon.notify(message, title)
                return True
            except Exception as exc:
                _log(f"balloon failed: {exc}")
        _log(f"balloon suppressed; tray flash: {message}")
        self._flash(message)
        return False

    def _flash(self, message: str) -> None:
        if self._title_timer is not None:
            try:
                self._title_timer.cancel()
            except Exception:
                pass
        try:
            self.icon.title = f"chirp — {message}"
        except Exception:
            return
        self._title_timer = threading.Timer(8.0, self._restore_title)
        self._title_timer.daemon = True
        self._title_timer.start()

    def _restore_title(self) -> None:
        try:
            self.icon.title = TITLE
        except Exception:
            pass

    def _panel(self, _icon=None, _item=None) -> None:
        pythonw = Path(sys.executable)
        if pythonw.name.lower() == "python.exe":
            pythonw = pythonw.with_name("pythonw.exe")
        try:
            subprocess.Popen([str(pythonw), str(HERE / "chirp_panel.py")],
                             cwd=str(HERE), creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS,
                             close_fds=True)
        except Exception as exc:
            _log(f"panel launch failed: {exc}")

    def _quit(self, icon, _item) -> None:
        icon.stop()

    def run(self) -> None:
        threading.Thread(target=self._watch_alerts, name="chirp-alerts", daemon=True).start()
        self.icon.run()

    def _watch_alerts(self) -> None:
        path = PLUGIN_DIR / "alerts.jsonl"
        try:
            offset = path.stat().st_size if path.exists() else 0
        except OSError:
            offset = 0
        while True:
            time.sleep(5)
            try:
                if not path.exists():
                    continue
                size = path.stat().st_size
                if size < offset:
                    offset = size
                if size == offset:
                    continue
                with open(path, "rb") as handle:
                    handle.seek(offset)
                    data = handle.read()
                    offset = handle.tell()
                fresh = cs.load(self.path)
                cfg = self._effective_alerts(fresh)
                if self._profile_signature(fresh) != self._profile_signature(self.settings):
                    self.settings = fresh
                    try:
                        self.icon.menu = self._menu()
                        self.icon.update_menu()
                    except Exception as exc:
                        _log(f"menu refresh: {exc}")
                if not cfg.get("enabled", True) or not cfg.get("balloon", True):
                    continue
                for line in data.decode("utf-8", "replace").splitlines():
                    try:
                        entry = json.loads(line)
                    except Exception:
                        continue
                    if entry.get("severity") not in ("warning", "error"):
                        continue
                    if not (cfg.get("kinds") or {}).get(entry.get("kind", ""), True):
                        continue
                    self._notify(str(entry.get("message") or "alert"),
                                 f"chirp — {entry.get('kind', 'alert')}")
            except Exception as exc:
                _log(f"alert watcher: {exc}")


def main() -> None:
    guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        guard.bind(("127.0.0.1", LOCK_PORT))
        guard.listen(1)
    except OSError:
        _log("already running; exiting")
        return
    try:
        Tray().run()
    except Exception:
        _log(traceback.format_exc())


if __name__ == "__main__":
    main()
