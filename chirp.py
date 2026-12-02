"""chirp — sound effects for Hermes.

One background player thread, one small WAV pack, and a handful of observer
hooks.  Every hook returns immediately and never raises: sound is decoration,
never a failure mode.

Hooks used (all observer-only):

    on_session_start   boot chime
    pre_llm_call       prompt tick + model-change warp (tracks model per session)
    post_llm_call      completion sting
    on_session_end     error / stop sound when a turn failed or was interrupted
    pre_tool_call      per-tool click
    api_request_error  error buzz
    pre_command        /model, /new, /compact, /stop
    pre_approval_request  attention chime
    subagent_start     little droid chirp
    post_compaction    swoosh
"""

from __future__ import annotations

import array
import json
import logging
import os
import queue
import sys
import threading
import time
import wave
from pathlib import Path

logger = logging.getLogger("chirp")

PLUGIN_DIR = Path(__file__).resolve().parent
SOUNDS_DIR = PLUGIN_DIR / "sounds"

#: Exact tool-name -> sound stem.
TOOL_SOUNDS = {
    "terminal": "tool_term",
    "read_file": "tool_read",
    "search_files": "tool_read",
    "write_file": "tool_write",
    "patch": "tool_write",
    "web_search": "tool_net",
    "web_extract": "tool_net",
    "browser_exec": "tool_browser",
    "delegate_task": "subagent",
    "image_generate": "tool_net",
}

#: Prefix heuristics for tools not named above (including MCP tools).
TOOL_PREFIXES = (
    ("browser", "tool_browser"),
    ("web_", "tool_net"),
    ("read_", "tool_read"),
    ("list_", "tool_read"),
    ("get_", "tool_read"),
    ("recall", "tool_read"),
    ("write_", "tool_write"),
    ("remember", "tool_write"),
    ("terminal", "tool_term"),
    ("shell", "tool_term"),
    ("process", "tool_term"),
)

#: Slash commands worth a sound (pre_command fires before the handler runs).
COMMAND_SOUNDS = {
    "model": "model",
    "new": "boot",
    "clear": "boot",
    "compact": "compact",
    "stop": "stop",
}

#: Chat invocations that deserve a boot chime (argv is read before a session exists).
_CHAT_FLAGS = {"-c", "--continue", "-r", "--resume", "--tui", "--cli", "-w", "--worktree", "--new"}

_KILL_VALUES = {"0", "off", "false", "no", "none"}


def _truthy_env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip().lower()


def _coerce_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _coerce_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() not in _KILL_VALUES


def _argv_is_chat(argv: list[str]) -> bool:
    """True for `hermes`, `hermes chat ...`, `hermes -c`, `hermes --tui`; False for subcommands."""
    rest = list(argv[1:])
    if not rest:
        return True
    if any(a in _CHAT_FLAGS for a in rest):
        return True
    for token in rest:
        if token.startswith("-"):
            continue
        return token == "chat"
    return False


class Player:
    """A single daemon thread that plays WAVs in order, from memory."""

    def __init__(self, max_queue: int = 8) -> None:
        self._queue: queue.Queue[tuple[str, bytes | None]] = queue.Queue(maxsize=max_queue)
        self._alive = True
        self._thread = threading.Thread(target=self._run, name="chirp-player", daemon=True)
        self._thread.start()

    def submit(self, label: str, wav_bytes: bytes | None) -> None:
        try:
            self._queue.put_nowait((label, wav_bytes))
        except queue.Full:
            pass  # drop: a backlog means the UI is already noisy

    def _run(self) -> None:
        while self._alive:
            _label, buf = self._queue.get()
            if not buf:
                continue
            try:
                import winsound  # Windows-only; the manifest gates the plugin

                # Blocking on purpose: the worker thread is where waiting belongs.
                winsound.PlaySound(buf, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
            except Exception as exc:  # pragma: no cover - device/driver failures
                logger.debug("chirp: playback failed: %s", exc)


class Chirp:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._lock = threading.Lock()
        self._last_any = 0.0
        self._last_sound: dict[str, float] = {}
        self._cache: dict[tuple[str, int], bytes | None] = {}
        self._models: dict[str, str] = {}
        self._sessions: dict[str, str] = {}
        self._boot_played = False
        self._marker_checked = -10.0
        self._marker_on = False
        self._settings_at = -10.0
        self._settings_cache: dict = {}
        self._trace_path = self._resolve_trace_path()
        self._player = Player()

    # ------------------------------------------------------------------ config

    def _settings(self) -> dict:
        """settings.json next to the plugin, re-read at most once a second (the panel writes it)."""
        now = time.monotonic()
        if now - self._settings_at < 1.0:
            return self._settings_cache
        self._settings_at = now
        path = PLUGIN_DIR / "settings.json"
        try:
            self._settings_cache = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except Exception:
            self._settings_cache = {}
        return self._settings_cache

    def _cfg(self, key: str, default):
        overlay = self._settings()
        if key in overlay and overlay[key] is not None:
            return overlay[key]
        try:
            value = self.ctx.get_config(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _sound_cfg(self, sound: str) -> dict:
        per = self._settings().get("per_sound") or {}
        raw = per.get(sound) or {}
        return {
            "enabled": bool(raw.get("enabled", True)),
            "volume": max(0.0, min(1.0, _coerce_float(raw.get("volume", 1.0), 1.0))),
            "trim_ms": max(0, int(_coerce_float(raw.get("trim_ms", 0), 0))),
            "gap_ms": max(0, int(_coerce_float(raw.get("gap_ms", 220), 220))),
        }

    def _enabled(self) -> bool:
        if _truthy_env("HERMES_CHIRP") in _KILL_VALUES:
            return False
        return _coerce_bool(self._cfg("enabled", True), True)

    def _allow(self, platform: str | None, surface: str | None = None) -> bool:
        surfaces = self._cfg("surfaces", ["cli", "tui"])
        if isinstance(surfaces, str):
            surfaces = [part for part in surfaces.replace(";", ",").split(",")]
        if not isinstance(surfaces, (list, tuple, set)):
            surfaces = ["cli", "tui"]
        allowed = {str(s).strip().lower() for s in surfaces if str(s).strip()}
        if "all" in allowed:
            return True
        name = (platform or surface or "cli").strip().lower()
        return name in allowed

    # ------------------------------------------------------------------ engine

    def _pack_dir(self) -> Path:
        pack = str(self._cfg("pack", "default") or "default").strip()
        candidates: list[Path] = []
        home = os.environ.get("HERMES_HOME") or ""
        if home:
            candidates.append(Path(home) / "chirp-packs" / pack)
        candidates.append(SOUNDS_DIR / pack)
        for candidate in candidates:
            if candidate.is_dir():
                return candidate
        return SOUNDS_DIR / "default"

    def _volume(self) -> float:
        return max(0.0, min(1.0, _coerce_float(self._cfg("volume", 0.6), 0.6)))

    def _buffer(self, stem: str, volume: float, trim_ms: int = 0) -> bytes | None:
        volume = round(max(0.0, min(1.0, volume)), 2)
        key = (stem, int(volume * 100), int(trim_ms))
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        path = self._pack_dir() / f"{stem}.wav"
        if not path.is_file():
            path = self._pack_dir() / "tool_generic.wav"
        buf: bytes | None = None
        if path.is_file() and volume > 0:
            try:
                buf = _read_scaled_wav(path, volume, trim_ms)
            except Exception as exc:
                logger.debug("chirp: could not load %s: %s", path, exc)
        with self._lock:
            self._cache[key] = buf
        return buf

    def _trace(self, event: str, sound: str, platform: str | None, detail: str = "") -> None:
        if not self._trace_on() or not self._trace_path:
            return
        try:
            line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {event:20s} -> {sound:14s} platform={platform or '?'} {detail}\n"
            with open(self._trace_path, "a", encoding="utf-8") as handle:
                handle.write(line)
        except Exception:
            pass

    def _trace_on(self) -> bool:
        if _truthy_env("HERMES_CHIRP_TRACE") in {"1", "on", "true", "yes"}:
            return True
        marker = PLUGIN_DIR / "TRACE"
        now = time.monotonic()
        if now - self._marker_checked < 2.0:
            return self._marker_on
        self._marker_checked = now
        try:
            self._marker_on = marker.is_file()
        except Exception:
            self._marker_on = False
        return self._marker_on

    def _resolve_trace_path(self) -> Path | None:
        override = (os.environ.get("HERMES_CHIRP_TRACE_FILE") or "").strip()
        if override:
            return Path(override)
        try:
            from hermes_constants import get_hermes_home

            return Path(get_hermes_home()) / "logs" / "chirp-trace.log"
        except Exception:
            home = os.environ.get("HERMES_HOME") or ""
            if home:
                return Path(home) / "logs" / "chirp-trace.log"
            return PLUGIN_DIR / "chirp-trace.log"

    def play(self, sound: str, *, platform: str | None = None, force: bool = False,
             event: str = "manual", detail: str = "") -> bool:
        """Queue *sound* for playback.  Returns True when it was accepted."""
        try:
            sc = self._sound_cfg(sound)
            if not force:
                if not self._enabled() or not self._allow(platform) or not sc["enabled"]:
                    return False
                now = time.monotonic()
                gap = max(0, int(_coerce_float(self._cfg("min_gap_ms", 90), 90))) / 1000.0
                if now - self._last_any < gap:
                    return False
                if now - self._last_sound.get(sound, 0.0) < max(sc["gap_ms"], 0) / 1000.0:
                    return False
                self._last_any = now
                self._last_sound[sound] = now
            buf = self._buffer(sound, self._volume() * sc["volume"], sc["trim_ms"])
            if not buf:
                return False
            self._player.submit(sound, buf)
            self._trace(event, sound, platform, detail)
            return True
        except Exception as exc:
            logger.debug("chirp: play(%s) failed: %s", sound, exc)
            return False

    def group_enabled(self, group: str) -> bool:
        key = {
            "session": "session_sounds",
            "turn": "turn_sounds",
            "tool": "tool_sounds",
            "model": "model_sounds",
            "ui": "ui_sounds",
        }.get(group)
        return True if key is None else _coerce_bool(self._cfg(key, True), True)

    def traced(self, hook_name: str, callback):
        """Wrap a hook callback with a trace line (fires even when the surface filter blocks play)."""

        def wrapper(**kwargs):
            try:
                self._trace(f"hook:{hook_name}", "-",
                            kwargs.get("platform") or kwargs.get("surface"),
                            detail=",".join(sorted(kwargs.keys()))[:160])
            except Exception:
                pass
            return callback(**kwargs)

        wrapper.__name__ = f"chirp_{hook_name}"
        return wrapper

    # ------------------------------------------------------------------- hooks

    def hook_session_start(self, session_id=None, model=None, platform=None, **_kwargs) -> None:
        if model and session_id:
            self._models[str(session_id)] = str(model)
        if session_id and platform:
            self._sessions[str(session_id)] = str(platform)
        if self.group_enabled("session"):
            self.play("boot", platform=platform, event="session_start")

    def hook_pre_llm(self, session_id=None, model=None, platform=None,
                     is_first_turn=False, **_kwargs) -> None:
        sid = str(session_id or "")
        if sid and platform:
            self._sessions[sid] = str(platform)
        previous = ""
        changed = False
        if model and sid:
            previous = self._models.get(sid, "")
            if previous and previous != str(model):
                changed = True
            self._models[sid] = str(model)
        if changed and self.group_enabled("model"):
            self.play("model", platform=platform, event="model_changed",
                      detail=f"{previous} -> {model}")
            return
        if self.group_enabled("turn") and not is_first_turn:
            self.play("prompt", platform=platform, event="prompt")

    def hook_post_llm(self, model=None, platform=None, session_id=None, **_kwargs) -> None:
        if session_id and platform:
            self._sessions[str(session_id)] = str(platform)
        if self.group_enabled("turn"):
            self.play("done", platform=platform, event="turn_done")

    def hook_session_end(self, failed=False, interrupted=False, platform=None, session_id=None, **_kwargs) -> None:
        if session_id and platform:
            self._sessions[str(session_id)] = str(platform)
        if not self.group_enabled("turn"):
            return
        if failed:
            self.play("error", platform=platform, event="turn_failed")
        elif interrupted:
            self.play("stop", platform=platform, event="turn_stopped")

    def hook_pre_tool(self, tool_name=None, platform=None, session_id=None, **_kwargs) -> None:
        if not self.group_enabled("tool") or not tool_name:
            return
        # pre_tool_call carries no platform; resolve it from the session that produced it, and stay
        # silent for a session whose surface was never seen (better quiet than a bot's key clicks).
        platform = platform or self._sessions.get(str(session_id or ""))
        if not platform:
            return
        name = str(tool_name)
        sound = TOOL_SOUNDS.get(name)
        if sound is None:
            lowered = name.lower()
            for prefix, candidate in TOOL_PREFIXES:
                if lowered.startswith(prefix):
                    sound = candidate
                    break
        self.play(sound or "tool_generic", platform=platform, event="tool_start", detail=name)

    def hook_api_error(self, platform=None, retryable=None, reason=None, **_kwargs) -> None:
        if self.group_enabled("turn"):
            self.play("error", platform=platform, event="api_error",
                      detail=str(reason or ("retryable" if retryable else "")))

    def hook_pre_command(self, command=None, surface=None, platform=None, **_kwargs) -> None:
        name = str(command or "").lower()
        sound = COMMAND_SOUNDS.get(name)
        if not sound:
            return
        group = "model" if sound == "model" else "session" if sound == "boot" else "ui" if sound == "compact" else "turn"
        if self.group_enabled(group):
            self.play(sound, platform=platform, surface=surface, event="command", detail=name)

    def hook_approval(self, platform=None, surface=None, description=None, **_kwargs) -> None:
        if self.group_enabled("ui"):
            self.play("approval", platform=platform, surface=surface, event="approval")

    def hook_subagent(self, platform=None, **_kwargs) -> None:
        if self.group_enabled("ui"):
            self.play("subagent", platform=platform, event="subagent_start")

    def hook_compact(self, platform=None, **_kwargs) -> None:
        if self.group_enabled("ui"):
            self.play("compact", platform=platform, event="post_compaction")

    # -------------------------------------------------------------------- boot

    def boot(self, argv: list[str] | None = None) -> None:
        """Best-effort startup chime for an interactive CLI launch."""
        if self._boot_played or not self._enabled():
            return
        self._boot_played = True
        if not _argv_is_chat(argv if argv is not None else sys.argv):
            return

        def _fire() -> None:
            self.play("boot", platform="cli", event="boot")

        timer = threading.Timer(0.8, _fire)
        timer.daemon = True
        timer.start()

    # --------------------------------------------------------------------- cli

    def sound_names(self) -> list[str]:
        return sorted(path.stem for path in self._pack_dir().glob("*.wav"))


def _read_scaled_wav(path: Path, volume: float, trim_ms: int = 0) -> bytes | None:
    with wave.open(str(path), "rb") as reader:
        if reader.getnchannels() != 1 or reader.getsampwidth() != 2:
            # Not a mono 16-bit WAV: hand it over untouched, playback still works.
            return reader.readframes(reader.getnframes())
        rate = reader.getframerate() or 44100
        frames = reader.readframes(reader.getnframes())
        if trim_ms > 0:
            keep = int(rate * trim_ms / 1000.0) * 2  # 2 bytes per mono 16-bit sample
            frames = frames[:keep - (keep % 2)]
    if volume >= 0.995 or not frames:
        return frames
    samples = array.array("h")
    samples.frombytes(frames)
    if sys.byteorder == "big":
        samples.byteswap()
    scale = volume
    for index, value in enumerate(samples):
        samples[index] = int(value * scale)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()
