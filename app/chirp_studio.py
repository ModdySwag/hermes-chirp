"""chirp studio — the local web surface (Phase 1).

Serves the Studio UI on 127.0.0.1 with a one-time token and exposes the small API
the page needs: read state, write a few settings, play a cue. No external deps.
"""

from __future__ import annotations

import json
import secrets
import urllib.parse
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import chirp as engine_mod
import chirp_settings as cs

GROUP = {
    "boot": "session", "prompt": "turn", "think": "turn", "done": "turn",
    "error": "turn", "stop": "turn", "model": "model", "approval": "approval",
    "subagent": "subagent", "compact": "compact",
}


def _duration(path: Path) -> int:
    try:
        with wave.open(str(path), "rb") as reader:
            return int(round(1000 * reader.getnframes() / (reader.getframerate() or 44100)))
    except Exception:
        return 0


def build_state(ctx: "StudioContext") -> dict:
    raw = cs.load(ctx.settings_path)
    state = dict(raw)
    name = str(raw.get("active_profile") or "default")
    profiles = raw.get("profiles") or {}
    if name != "default" and isinstance(profiles.get(name), dict):
        state.update(profiles[name])
    sounds = []
    for stem, label in cs.SOUNDS:
        cfg = cs.sound_cfg(state, stem)
        sounds.append({
            "id": stem,
            "label": label,
            "group": GROUP.get(stem, "tool" if stem.startswith("tool_") else "turn"),
            "ms": _duration(ctx.engine._stem_path(stem)),
            "enabled": cfg["enabled"],
            "level": cfg["volume"],
        })
    return {
        "version": ctx.version,
        "enabled": bool(state.get("enabled", True)),
        "volume": float(state.get("volume", 0.6) or 0.0),
        "profile": name,
        "profiles": sorted(profiles),
        "pack": str(state.get("pack") or "default"),
        "packs": engine_mod.list_packs(),
        "think": bool(state.get("think_sounds", False)),
        "surfaces": state.get("surfaces") or ["cli", "tui"],
        "sounds": sounds,
    }


def apply_settings(ctx: "StudioContext", body: dict) -> dict:
    """Apply the handful of Phase-1 updates, profile-aware, and bump the engine."""
    try:
        raw = json.loads(ctx.settings_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raw = {}
    except Exception:
        raw = {}
    name = str(raw.get("active_profile") or "default")
    profiles = raw.setdefault("profiles", {})
    target = profiles[name] if name != "default" and isinstance(profiles.get(name), dict) else raw
    if "volume" in body:
        target["volume"] = max(0.0, min(1.0, float(body["volume"])))
    if "enabled" in body:
        target["enabled"] = bool(body["enabled"])
    if "think" in body:
        target["think_sounds"] = bool(body["think"])
    sound = str(body.get("sound") or "")
    if sound and "sound_enabled" in body:
        target.setdefault("per_sound", {}).setdefault(sound, {})["enabled"] = bool(body["sound_enabled"])
    cs.save(ctx.settings_path, raw)
    try:
        ctx.engine._settings_at = -10.0
        ctx.engine._effective_at = -10.0
    except Exception:
        pass
    return build_state(ctx)


class StudioContext:
    def __init__(self, engine, settings_path: Path, html_path: Path, version: str):
        self.engine = engine
        self.settings_path = Path(settings_path)
        self.html_path = Path(html_path)
        self.version = version
        self.token = secrets.token_urlsafe(18)


class _Handler(BaseHTTPRequestHandler):
    ctx: StudioContext

    def log_message(self, *_args):  # keep the console quiet
        return

    def _send(self, code: int, payload, content_type="application/json"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self, token: str) -> bool:
        return bool(token) and secrets.compare_digest(str(token), self.ctx.token)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path in ("/", "/index.html"):
            try:
                html = self.ctx.html_path.read_text(encoding="utf-8")
            except OSError as exc:
                self._send(500, f"studio.html missing: {exc}".encode("utf-8"), "text/plain")
                return
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if parsed.path == "/api/state":
            if not self._authorized((query.get("token") or [""])[0]):
                self._send(403, {"error": "bad token"})
                return
            self._send(200, build_state(self.ctx))
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._send(400, {"error": "bad json"})
            return
        if not isinstance(body, dict) or not self._authorized(body.get("token", "")):
            self._send(403, {"error": "bad token"})
            return
        if parsed.path == "/api/settings":
            self._send(200, apply_settings(self.ctx, body))
            return
        if parsed.path == "/api/play":
            sound = str(body.get("sound") or "")
            ok = bool(sound) and self.ctx.engine.play(sound, force=True, event="studio")
            self._send(200, {"ok": ok})
            return
        self._send(404, {"error": "not found"})


def make_server(ctx: StudioContext, port: int = 0) -> ThreadingHTTPServer:
    handler = type("StudioHandler", (_Handler,), {"ctx": ctx})
    server = ThreadingHTTPServer(("127.0.0.1", int(port)), handler)
    server.daemon_threads = True
    return server


def serve(ctx: StudioContext, port: int = 0, open_browser: bool = True) -> None:
    server = make_server(ctx, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/?token={ctx.token}"
    print(f"chirp studio: {url}")
    if open_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
