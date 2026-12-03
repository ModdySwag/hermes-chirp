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
import atexit
import json
import logging
import os
import queue
import re
import sys
import threading
import time
import wave
from collections import OrderedDict
from pathlib import Path

try:  # exact numpy fast path for sample scaling; the panel venv may lack numpy
    import numpy as _np
except Exception:
    _np = None

try:  # loaded as the `chirp` package by Hermes
    from . import chirp_dsp
    from . import chirp_lock
except ImportError:  # loaded as a top-level module by the control panel
    import chirp_dsp
    import chirp_lock

try:  # one clock implementation shared with app/chirp_settings.py
    from . import chirp_time
except ImportError:
    import chirp_time

logger = logging.getLogger("chirp")

PLUGIN_DIR = Path(__file__).resolve().parent
SOUNDS_DIR = PLUGIN_DIR / "sounds"

#: Bounds on engine memory: cached cue frames (pre-volume) and remembered session ids.
MAX_BUFFER_CACHE = 32
MAX_SESSION_MEMORY = 512
#: A cue longer than this is truncated; sounds are clicks, not music tracks.
MAX_CUE_SECONDS = 10.0
#: A cache entry older than this is re-read, so a same-size/same-mtime replace heals.
MAX_FRAME_AGE = 60.0
#: The event batcher never holds more than this many lines in memory.
MAX_PENDING_LINES = 400


def user_packs_dir() -> Path:
    """A user-writable packs root that survives plugin updates (the shipped sounds/ dir does not)."""
    home = os.environ.get("HERMES_HOME") or ""
    if home:
        return Path(home) / "chirp-packs"
    # No HERMES_HOME (tray autostart): the plugin sits at <profile>/plugins/chirp,
    # so use the profile root the gateway will use for the same setting.
    return PLUGIN_DIR.parents[1] / "chirp-packs"


def packs_roots() -> list[Path]:
    """Every folder that can hold packs, user-installed first."""
    return [user_packs_dir(), SOUNDS_DIR]


def list_packs() -> list[str]:
    """Pack folder names across every packs root, alphabetically."""
    names: set[str] = set()
    for root in packs_roots():
        try:
            if not root.is_dir():
                continue
            for path in root.iterdir():
                if path.is_dir() and not path.name.startswith("_") and any(path.glob("*.wav")):
                    names.add(path.name)
        except OSError:
            continue
    return sorted(names)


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

#: Observer hooks chirp listens to for user-defined bindings and the live event monitor.
#: They never change behaviour: every handler records and routes, nothing more.
CUSTOM_HOOKS = (
    "post_tool_call", "pre_verify", "pre_auxiliary_call", "post_auxiliary_call",
    "on_session_open", "on_session_reset", "on_session_finalize", "on_session_delete",
    "on_skill_lifecycle", "subagent_stop", "agent_loop_stopped",
    "post_approval_response", "on_human_input_request", "on_human_input_resolved",
    "kanban_task_completed", "kanban_task_blocked", "post_curator_run",
    "on_stream_start", "on_stream_end",
)

#: Scalar fields the event monitor records / bindings can match on.
EVENT_FIELDS = ("tool_name", "command", "aux_task", "model", "skill", "task_id",
                "status", "reason", "surface", "platform")

#: The plain-language WHEN presets shared by the Tk panel and the Studio.
#: (label, hook, field, hint, default detail)
EVENT_PRESETS = [
    ("a tool finishes", "post_tool_call", "", "", ""),
    ("a specific tool finishes", "post_tool_call", "tool_name", "tool name, e.g. terminal", "terminal"),
    ("a skill is used", "on_skill_lifecycle", "skill", "skill name", ""),
    ("a subagent finishes", "subagent_stop", "", "", ""),
    ("a reply starts streaming", "on_stream_start", "", "", ""),
    ("a reply finishes streaming", "on_stream_end", "", "", ""),
    ("a session opens", "on_session_open", "", "", ""),
    ("a session is reset", "on_session_reset", "", "", ""),
    ("a session is finalized", "on_session_finalize", "", "", ""),
    ("an approval is answered", "post_approval_response", "", "", ""),
    ("Hermes asks you a question", "on_human_input_request", "", "", ""),
    ("a kanban task completes", "kanban_task_completed", "", "", ""),
    ("a kanban task blocks", "kanban_task_blocked", "", "", ""),
    ("a curator run finishes", "post_curator_run", "", "", ""),
    ("a turn is interrupted", "agent_loop_stopped", "", "", ""),
]


def _truthy_env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip().lower()


def _coerce_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _trim_log(path: Path, max_bytes: int = 512_000, keep_lines: int = 400) -> None:
    """Keep an append-only log bounded; newest lines win."""
    try:
        if path.is_file() and path.stat().st_size > max_bytes:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-keep_lines:]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


class _LogBatch:
    """Append JSONL entries with one open/write per second instead of one per hook.

    The event monitor fires on every hook, so a synchronous append + trim costs
    0.25-0.35 ms on the hook thread each time.  Entries are held in memory and
    flushed by a lazily started daemon thread (every *interval* seconds, or as
    soon as *max_lines* are waiting), and synchronously at interpreter exit.
    The live monitor polls at 2.5 s, so a sub-second lag is invisible there.
    """

    def __init__(self, interval: float = 1.0, max_lines: int = 8) -> None:
        self.interval = interval
        self.max_lines = max_lines
        self._lock = threading.Lock()
        self._pending: dict[str, list[str]] = {}
        self._thread: threading.Thread | None = None

    def append(self, path: Path | str, entry: dict) -> None:
        line = json.dumps(entry) + "\n"
        key = str(path)
        with self._lock:
            lines = self._pending.setdefault(key, [])
            lines.append(line)
            if len(lines) > MAX_PENDING_LINES:
                del lines[: len(lines) - MAX_PENDING_LINES]
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="chirp-log-flush",
                                                daemon=True)
                self._thread.start()
            if len(lines) >= self.max_lines:
                self._flush_locked(key)

    def flush(self) -> None:
        with self._lock:
            for key in list(self._pending):
                self._flush_locked(key)

    def pending(self) -> int:
        with self._lock:
            return sum(len(lines) for lines in self._pending.values())

    def _flush_locked(self, key: str) -> None:
        lines = self._pending.get(key) or []
        if not lines:
            self._pending.pop(key, None)
            return
        try:
            path = Path(key)
            _trim_log(path)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write("".join(lines))
        except OSError:
            return  # keep the lines; the next flush retries
        self._pending.pop(key, None)

    def _run(self) -> None:
        while True:
            time.sleep(self.interval)
            self.flush()
            with self._lock:
                if not any(self._pending.values()):
                    self._pending.clear()
                    self._thread = None  # idle: exit; the next append restarts us
                    return


#: One process-wide batcher for the event monitor (and any future JSONL writer).
_EVENT_LOG = _LogBatch()
atexit.register(_EVENT_LOG.flush)


def flush_logs() -> None:
    """Flush buffered JSONL entries now (tests, diagnostics, orderly shutdown)."""
    _EVENT_LOG.flush()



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


def _posix_players() -> list[list[str]]:
    """POSIX players that accept a WAV path, best first. Empty when none is installed."""
    import shutil
    import sys as _sys

    if _sys.platform == "darwin":
        return [["afplay"]] if shutil.which("afplay") else []
    found: list[list[str]] = []
    for name, args in (("pw-play", []), ("paplay", []), ("aplay", ["-q"]),
                       ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet"])):
        if shutil.which(name):
            found.append([name] + args)
    return found


def _play_posix(buf: bytes) -> None:
    """Play a WAV on Linux/macOS: write it once, hand the file to the first available player."""
    import os
    import subprocess
    import tempfile

    cmd = _posix_players()
    if not cmd:
        raise RuntimeError(
            "no audio player found: install pulseaudio-utils (paplay), pipewire-bin (pw-play) "
            "or alsa-utils (aplay)")
    cmd = cmd[0]
    fd, path = tempfile.mkstemp(prefix="chirp-", suffix=".wav")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(buf)
        subprocess.run(cmd + [path], check=True, timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


class Player:
    """A single daemon thread that plays WAVs in order, from memory."""

    def __init__(self, max_queue: int = 8) -> None:
        self._queue: queue.Queue[tuple[str, bytes | None]] = queue.Queue(maxsize=max_queue)
        self._alive = True
        self.last_error = ""
        self._thread = threading.Thread(target=self._run, name="chirp-player", daemon=True)
        self._thread.start()

    def submit(self, label: str, wav_bytes: bytes | None) -> None:
        try:
            self._queue.put_nowait((label, wav_bytes))
        except queue.Full:
            pass  # drop: a backlog means the UI is already noisy

    def alive(self) -> bool:
        return self._thread.is_alive()

    def _play_file(self, buf: bytes) -> None:
        """Fallback path: SND_FILENAME needs a real file, so write one and play it blocking."""
        import os
        import tempfile

        import winsound

        fd, path = tempfile.mkstemp(prefix="chirp-", suffix=".wav")
        try:
            with os.fdopen(fd, "wb") as handle:  # closes fd even if the write raises
                handle.write(buf)
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_NODEFAULT)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def backend(self) -> str:
        """Which player this process would use: winsound, a POSIX command, or none."""
        import os

        if os.name == "nt":
            try:
                import winsound  # noqa: F401

                return "winsound"
            except Exception:
                return "none"
        found = _posix_players()
        return found[0][0] if found else "none"

    def _run(self) -> None:
        while self._alive:
            _label, buf = self._queue.get()
            if not buf:
                continue
            try:
                import os

                if os.name == "nt":
                    import winsound  # Windows-only
                    # Blocking on purpose: the worker thread is where waiting belongs.
                    winsound.PlaySound(buf, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
                else:
                    _play_posix(buf)
                self.last_error = ""
            except Exception as exc:
                logger.debug("chirp: playback failed: %s", exc)
                try:
                    if os.name == "nt":
                        self._play_file(buf)
                        self.last_error = ""
                    else:
                        raise
                except Exception as exc2:
                    self.last_error = f"{time.strftime('%H:%M:%S')} playback failed: {exc2}"
                    logger.debug("chirp: playback fallback failed: %s", exc2)


class Chirp:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._lock = threading.Lock()
        self._last_any = 0.0
        self._last_sound: dict[str, float] = {}
        self._cache: OrderedDict[tuple, tuple[bytes, int, float]] = OrderedDict()
        self._models: dict[str, str] = {}
        self._sessions: dict[str, str] = {}
        self._boot_played = False
        self._marker_checked = -10.0
        self._marker_on = False
        self._settings_at = -10.0
        self._settings_cache: dict = {}
        self._effective_at = -10.0
        self._effective_cache: dict = {}
        self._alert_at: dict[str, float] = {}
        self._stall_timer: threading.Timer | None = None
        self._binding_at: dict[str, float] = {}
        self._rotation_pack = ""
        self._trace_path = self._resolve_trace_path()
        self._player = Player()

    # ------------------------------------------------------------------ config

    def _settings(self) -> dict:
        """settings.json next to the plugin, re-read at most once a second (the panel writes it)."""
        now = time.monotonic()
        if now - self._settings_at < 1.0:
            return self._settings_cache
        # Publish the payload and the stamp together: stamping first let a second
        # thread return the still-empty cache and play with every setting missing.
        path = Path(os.environ.get("CHIRP_SETTINGS") or (PLUGIN_DIR / "settings.json"))
        try:
            raw = path.read_text(encoding="utf-8-sig") if path.is_file() else "{}"
            data = json.loads(raw or "{}")
            if not isinstance(data, dict):
                data = {}
            # a wrong-shaped key must not crash a hook later: drop anything of the wrong type
            for key in ("profiles", "alerts", "per_sound", "per_sound_morph", "morph",
                        "surface_volume"):
                if key in data and not isinstance(data[key], dict):
                    data.pop(key, None)
            for key in ("auto_profiles", "events"):
                if key in data and not isinstance(data[key], list):
                    data.pop(key, None)
            self._settings_cache = data
        except (json.JSONDecodeError, UnicodeDecodeError):
            # a genuinely broken document is kept aside; a transient read error is not
            try:
                stamp = time.strftime("%Y%m%d-%H%M%S")
                path.replace(path.with_suffix(path.suffix + f".corrupt-{stamp}"))
            except OSError:
                pass
            self._settings_cache = {}
        except OSError:
            return self._settings_cache or {}
        self._settings_at = now
        return self._settings_cache

    def _effective(self) -> dict:
        """settings.json with the active (or time-activated) profile laid over it."""
        now = time.monotonic()
        if now - self._effective_at < 1.0 and self._effective_cache:
            return self._effective_cache
        self._effective_at = now
        raw = self._settings()
        merged = dict(raw)
        profiles = raw.get("profiles") or {}
        name = str(raw.get("active_profile") or "default")
        auto = self._auto_profile(raw)
        if auto:
            name = auto
        if name != "default" and isinstance(profiles.get(name), dict):
            merged.update(profiles[name])
        # No cache flush here: the frame cache is keyed by resolved path, trim,
        # morph and file stamp, so a settings edit can never serve stale audio.
        self._effective_cache = merged
        return merged

    def _auto_profile(self, raw: dict) -> str | None:
        """Resolve the clock rule. One implementation: chirp_time.auto_profile_for."""
        return chirp_time.auto_profile_for(raw)

    def _quiet_now(self, raw: dict | None = None) -> bool:
        return chirp_time.in_quiet_hours(raw or self._effective())

    def _morph_for(self, sound: str) -> tuple:
        eff = self._effective()
        base = dict(eff.get("morph") or {})
        base.update((eff.get("per_sound_morph") or {}).get(sound) or {})
        return (
            float(base.get("pitch", 0.0) or 0.0),
            float(base.get("tape", 1.0) or 1.0),
            bool(base.get("reverse", False)),
            int(base.get("crush", 16) or 16),
            float(base.get("echo", 0.0) or 0.0),
            float(base.get("wobble", 0.0) or 0.0),
            float(base.get("humanise", 0.0) or 0.0),
        )

    def _stem_path(self, sound: str) -> Path:
        eff = self._effective()
        pack = self._pack_dir()
        assigned = (eff.get("assign") or {}).get(sound)
        if assigned:
            for candidate in (pack / str(assigned), pack / "custom" / str(assigned)):
                if candidate.is_file():
                    return candidate
        path = pack / f"{sound}.wav"
        if path.is_file():
            return path
        # a custom WAV named directly (event bindings, CLI) plays from the library
        name = sound if sound.lower().endswith(".wav") else f"{sound}.wav"
        custom = pack / "custom" / name
        return custom if custom.is_file() else pack / "tool_generic.wav"

    def _cfg(self, key: str, default):
        overlay = self._effective()
        if key in overlay and overlay[key] is not None:
            return overlay[key]
        try:
            value = self.ctx.get_config(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _sound_cfg(self, sound: str) -> dict:
        per = self._effective().get("per_sound") or {}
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
        surfaces = self._cfg("surfaces", ["cli", "tui", "desktop"])
        if isinstance(surfaces, str):
            surfaces = [part for part in surfaces.replace(";", ",").split(",")]
        if not isinstance(surfaces, (list, tuple, set)):
            surfaces = ["cli", "tui", "desktop"]
        allowed = {str(s).strip().lower() for s in surfaces if str(s).strip()}
        if "all" in allowed:
            return True
        name = (platform or surface or "cli").strip().lower()
        return name in allowed

    # ------------------------------------------------------------------ engine

    def _pack_dir(self) -> Path:
        if self._rotation_pack:
            rotation = self.rotation_cfg(self._settings())
            chosen = [str(name) for name in (rotation.get("packs") or [])]
            if not rotation.get("enabled") or self._rotation_pack not in chosen:
                # Rotation was turned off (or its sets changed): stop pinning the old pick.
                self._rotation_pack = ""
        if self._rotation_pack:
            for root in packs_roots():
                candidate = root / self._rotation_pack
                if candidate.is_dir():
                    return candidate
        pack = str(self._cfg("pack", "default") or "default").strip()
        for root in packs_roots():
            candidate = root / pack
            if candidate.is_dir():
                return candidate
        return SOUNDS_DIR / "default"

    # ------------------------------------------------------------------ rotation

    def _settings_file(self) -> Path:
        return Path(os.environ.get("CHIRP_SETTINGS") or (PLUGIN_DIR / "settings.json"))

    def rotation_state_path(self) -> Path:
        """Where the rotation pointer lives — beside the settings file being used."""
        return self._settings_file().with_name("rotation.json")

    def rotation_cfg(self, raw: dict | None = None) -> dict:
        data = (raw if raw is not None else self._settings()).get("pack_rotation") or {}
        if not isinstance(data, dict):
            data = {}
        packs = [str(pack) for pack in (data.get("packs") or []) if str(pack).strip()]
        return {"enabled": _coerce_bool(data.get("enabled", False), False), "packs": packs}

    def _rotation_index(self) -> int:
        try:
            data = json.loads(self.rotation_state_path().read_text(encoding="utf-8"))
            return max(0, int(data.get("next", 0) or 0))
        except Exception:
            return 0

    def _installed_rotation_packs(self, raw: dict | None = None) -> list[str]:
        cfg = self.rotation_cfg(raw)
        if not cfg["enabled"]:
            return []
        installed = set(list_packs())
        return [pack for pack in cfg["packs"] if pack in installed]

    def rotation_next_pack(self, raw: dict | None = None) -> str | None:
        """Peek at the pack the next session would play (None when rotation is off)."""
        packs = self._installed_rotation_packs(raw)
        if not packs:
            return None
        return packs[self._rotation_index() % len(packs)]

    def rotation_advance(self) -> str | None:
        """Step the rotation pointer and make the chosen pack the one this engine plays.

        The pointer is read again *inside* the cross-process lock: two engines
        (a gateway and a tray, say) starting together used to read the same
        index and both write ``index + 1``, silently skipping a set.
        """
        packs = self._installed_rotation_packs()
        if not packs:
            return None
        path = self.rotation_state_path()
        pick: str | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with chirp_lock.locked(path):
                index = self._rotation_index()
                pick = packs[index % len(packs)]
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(json.dumps({"next": index + 1}) + "\n", encoding="utf-8")
                os.replace(tmp, path)
        except (OSError, TimeoutError):
            if pick is None:
                pick = packs[self._rotation_index() % len(packs)]
        self._rotation_pack = pick
        return pick

    def _maybe_rotate(self) -> None:
        pick = self.rotation_advance()
        if pick:
            logger.info("chirp: rotated to pack %s", pick)

    def _volume(self) -> float:
        return max(0.0, min(1.0, _coerce_float(self._cfg("volume", 0.6), 0.6)))

    def _buffer(self, sound: str, volume: float, trim_ms: int = 0,
                morph: tuple | None = None, extra_pitch: float = 0.0) -> bytes | None:
        """Return a ready-to-play WAV for *sound* at *volume*.

        Cached: the decoded (and morphed) PCM frames, keyed WITHOUT volume, so a
        volume sweep re-uses one entry per cue instead of one WAV per volume
        step.  The volume multiply runs per play (numpy fast path) and the RIFF
        image is rebuilt around the scaled frames; winsound needs the full WAV.
        """
        volume = round(max(0.0, min(1.0, volume)), 2)
        if volume <= 0:
            return None
        morph = morph or (0.0, 1.0, False, 16, 0.0, 0.0, 0.0)
        path = self._stem_path(sound)
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = (0, 0)
        key = (str(path), int(trim_ms), morph, round(extra_pitch, 2), stamp)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                if time.monotonic() - hit[2] < MAX_FRAME_AGE:
                    self._cache.move_to_end(key)
                else:
                    hit = None  # stale: a same-stamp replace heals within a minute
        if hit is None:
            frames, rate = b"", 0
            if path.is_file():
                try:
                    frames, rate = _read_trimmed(path, trim_ms)
                    pitch, tape, reverse, crush, echo, wobble, _humanise = morph
                    pitch += extra_pitch
                    if (abs(pitch) > 0.01 or abs(tape - 1.0) > 0.001 or reverse
                            or crush < 16 or echo > 0.001 or wobble > 0.001):
                        frames = chirp_dsp.morph(frames, rate, pitch=pitch, tape=tape,
                                                 reverse=reverse, crush=crush,
                                                 echo=echo, wobble=wobble)
                except Exception as exc:
                    logger.debug("chirp: could not load %s: %s", path, exc)
                    frames, rate = b"", 0
            hit = (frames, rate, time.monotonic())
            with self._lock:
                if len(self._cache) >= MAX_BUFFER_CACHE:
                    # Least-recently-used first: hits are refreshed with move_to_end, so a
                    # volume sweep reuses the hot cue instead of evicting it in FIFO order.
                    self._cache.popitem(last=False)
                self._cache[key] = hit
        frames, rate = hit[0], hit[1]
        if not frames or not rate:
            return None
        scaled = _scale_frames(frames, volume)
        return _wrap_wav(scaled, rate) if scaled else None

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

    def play(self, sound: str, *, platform: str | None = None,
             surface: str | None = None, force: bool = False,
             event: str = "manual", detail: str = "", ignore_quiet: bool = False) -> bool:
        """Queue *sound* for playback.  Returns True when it was accepted."""
        platform = platform or surface
        try:
            sc = self._sound_cfg(sound)
            if not force:
                if not self._enabled() or not self._allow(platform) or not sc["enabled"]:
                    return False
                if not ignore_quiet and self._quiet_now():
                    return False
                now = time.monotonic()
                gap = max(0, int(_coerce_float(self._cfg("min_gap_ms", 90), 90))) / 1000.0
                if now - self._last_any < gap:
                    return False
                if now - self._last_sound.get(sound, 0.0) < max(sc["gap_ms"], 0) / 1000.0:
                    return False
                self._last_any = now
                self._last_sound[sound] = now
            morph = self._morph_for(sound)
            humanise = morph[6]
            extra_pitch = chirp_dsp.random_offset(humanise) if humanise > 0 else 0.0
            surface_gain = _coerce_float(
                (self._effective().get("surface_volume") or {}).get((platform or "cli").strip().lower(), 1.0), 1.0)
            volume = self._volume() * sc["volume"] * max(0.0, min(2.0, surface_gain))
            buf = self._buffer(sound, volume, sc["trim_ms"], morph, extra_pitch)
            if not buf:
                return False
            if not self._player.alive():
                # Self-heal: a dead player thread would otherwise silence the plugin for good.
                logger.warning("chirp: player thread was dead; restarting it")
                self._player = Player()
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
            "think": "think_sounds",
        }.get(group)
        if key is None:
            return True
        default = group != "think"  # the streaming tick is opt-in
        return _coerce_bool(self._cfg(key, default), default)

    def alert(self, kind: str, message: str, severity: str = "warning", detail: str = "") -> bool:
        """Record one alert (JSONL next to the plugin) and play its sound. Rate-limited per kind."""
        cfg = self._effective().get("alerts") or {}
        if not isinstance(cfg, dict) or not _coerce_bool(cfg.get("enabled", True), True):
            return False
        kinds = cfg.get("kinds")
        kinds = kinds if isinstance(kinds, dict) else {}
        if not _coerce_bool(kinds.get(kind, True), True):
            return False
        repeat = max(0, int(_coerce_float(cfg.get("repeat_min", 10), 10))) * 60
        now = time.monotonic()
        if now - self._alert_at.get(kind, 0.0) < repeat:
            return False
        self._alert_at[kind] = now
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind,
                 "severity": severity, "message": message, "detail": detail}
        try:
            alerts_path = PLUGIN_DIR / "alerts.jsonl"
            _trim_log(alerts_path, 256_000, 400)
            with open(alerts_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
        except Exception:
            pass
        sound = {"model_dropout": "error", "context": "approval", "stall": "approval",
                 "intervention": "approval", "turn_failed": "error"}.get(kind, "approval")
        self.play(sound, platform="cli", event=f"alert:{kind}", detail=message, ignore_quiet=True)
        return True

    def _alert_cfg(self) -> dict:
        return self._effective().get("alerts") or {}

    def _start_stall_timer(self) -> None:
        cfg = self._alert_cfg()
        self._cancel_stall_timer()
        minutes = int(_coerce_float(cfg.get("stall_min", 0), 0))
        if minutes <= 0 or not cfg.get("enabled", True):
            return

        def _fire() -> None:
            try:
                self.alert("stall",
                           f"still thinking — this turn has been going {minutes} min. No rush.",
                           "warning")
            except Exception:
                pass  # a timer thread must never raise

        timer = threading.Timer(minutes * 60, _fire)
        timer.daemon = True
        timer.start()
        self._stall_timer = timer

    def _cancel_stall_timer(self) -> None:
        if self._stall_timer is not None:
            self._stall_timer.cancel()
            self._stall_timer = None

    # ------------------------------------------------------------- custom events

    def _event_summary(self, kwargs: dict) -> dict:
        return {field: str(kwargs.get(field)) for field in EVENT_FIELDS
                if kwargs.get(field) not in (None, "")}

    def _record_event(self, hook_name: str, kwargs: dict) -> None:
        """Queue one firing for events.jsonl so the panel can show what Hermes emits.

        Batched: the hook thread only serialises and appends to memory; a tiny
        daemon flusher writes them out within a second (see _LogBatch).
        """
        if not _coerce_bool(self._effective().get("monitor", True), True):
            return
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "hook": hook_name,
                 "fields": self._event_summary(kwargs)}
        try:
            _EVENT_LOG.append(PLUGIN_DIR / "events.jsonl", entry)
        except Exception:
            pass

    def _dispatch_bindings(self, hook_name: str, kwargs: dict) -> None:
        bindings = self._effective().get("events") or []
        if not bindings:
            return
        platform = kwargs.get("platform") or self._sessions.get(str(kwargs.get("session_id") or "")) or ""
        values = {field: str(kwargs.get(field) or "") for field in EVENT_FIELDS}
        joined = " ".join(value for value in values.values() if value)
        for binding in bindings:
            if not isinstance(binding, dict) or not binding.get("enabled", True):
                continue
            if binding.get("hook") != hook_name:
                continue
            field = str(binding.get("field") or "")
            value = values.get(field, "") if field else joined
            pattern = str(binding.get("regex") or "")
            if pattern:
                try:
                    if not re.search(pattern, value, re.IGNORECASE):
                        continue
                except re.error:
                    continue
            if not platform:
                continue  # unknown surface: better silent than a bot's key clicks
            key = self._binding_key(binding)
            now = time.monotonic()
            gap = max(0.0, _coerce_float(binding.get("cooldown_ms", 0), 0.0)) / 1000.0
            if now - self._binding_at.get(key, 0.0) < gap:
                continue
            self._binding_at[key] = now
            self.play(str(binding.get("sound") or "tool_generic"), platform=platform,
                      event=f"event:{hook_name}", detail=value[:100])

    @staticmethod
    def _binding_key(binding: dict) -> str:
        """Cooldown identity by content, so reordering bindings cannot reset it."""
        return "|".join(str(binding.get(part) or "") for part in ("hook", "field", "regex", "sound"))

    def custom_hook(self, hook_name: str):
        """Factory: an observer callback for a user-bindable hook."""

        def handler(**kwargs):
            try:
                if hook_name == "on_stream_start" and self.group_enabled("think"):
                    session_id = str(kwargs.get("session_id") or "")
                    platform = (kwargs.get("platform") or self._sessions.get(session_id)
                                or kwargs.get("surface"))
                    if platform:
                        self.play("think", platform=platform, event="stream_start")
                self._record_event(hook_name, kwargs)
                self._dispatch_bindings(hook_name, kwargs)
            except Exception:
                pass

        handler.__name__ = f"chirp_custom_{hook_name}"
        return handler

    def traced(self, hook_name: str, callback):
        """Wrap a hook callback with a trace line (fires even when the surface filter blocks play)."""

        def wrapper(**kwargs):
            try:
                self._trace(f"hook:{hook_name}", "-",
                            kwargs.get("platform") or kwargs.get("surface"),
                            detail=",".join(sorted(kwargs.keys()))[:160])
            except Exception:
                pass
            try:
                return callback(**kwargs)
            except Exception as exc:  # a hook must never raise into Hermes
                logger.debug("chirp: hook %s failed: %s", hook_name, exc)
                return None

        wrapper.__name__ = f"chirp_{hook_name}"
        return wrapper

    # ------------------------------------------------------------------- hooks

    @staticmethod
    def _remember(mapping: dict, key, value) -> None:
        """Bound per-session maps — a long-lived gateway sees thousands of session ids."""
        key = str(key or "")
        if not key:
            return
        mapping[key] = value
        if len(mapping) > MAX_SESSION_MEMORY:
            mapping.pop(next(iter(mapping)), None)

    def hook_session_start(self, session_id=None, model=None, platform=None, **_kwargs) -> None:
        if model and session_id:
            self._remember(self._models, session_id, str(model))
        if session_id and platform:
            self._remember(self._sessions, session_id, str(platform))
        # Rotate before the boot chime so the new session starts on its own set.
        try:
            if self._enabled() and self._allow(platform):
                self._maybe_rotate()
        except Exception:
            pass
        if self.group_enabled("session"):
            self.play("boot", platform=platform, event="session_start")

    def hook_pre_llm(self, session_id=None, model=None, platform=None,
                     is_first_turn=False, **_kwargs) -> None:
        sid = str(session_id or "")
        if sid and platform:
            self._remember(self._sessions, sid, str(platform))
        previous = ""
        changed = False
        if model and sid:
            previous = self._models.get(sid, "")
            if previous and previous != str(model):
                changed = True
            self._remember(self._models, sid, str(model))
        if changed and self.group_enabled("model"):
            self.play("model", platform=platform, event="model_changed",
                      detail=f"{previous} -> {model}")
            return
        if self.group_enabled("turn") and not is_first_turn:
            self.play("prompt", platform=platform, event="prompt")
        self._start_stall_timer()

    def hook_post_llm(self, model=None, platform=None, session_id=None, **_kwargs) -> None:
        self._cancel_stall_timer()
        if session_id and platform:
            self._remember(self._sessions, session_id, str(platform))
        if self.group_enabled("turn"):
            self.play("done", platform=platform, event="turn_done")

    def hook_session_end(self, failed=False, interrupted=False, platform=None, session_id=None, **_kwargs) -> None:
        self._cancel_stall_timer()
        if session_id and platform:
            self._remember(self._sessions, session_id, str(platform))
        if failed:
            self.alert("turn_failed", "turn ended with an error", "error")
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

    def hook_api_error(self, platform=None, retryable=None, reason=None, model=None, **_kwargs) -> None:
        self.alert("model_dropout", f"API error: {reason or 'unknown'}", "warning",
                   detail=f"model={model or '?'} retryable={retryable}")
        if self.group_enabled("turn"):
            self.play("error", platform=platform, event="api_error",
                      detail=str(reason or ("retryable" if retryable else "")))

    def hook_post_api(self, usage=None, context_length=None, model=None, platform=None, **_kwargs) -> None:
        """Context-pressure alert: warn once the prompt fills the configured share of the window."""
        try:
            if not usage or not context_length:
                return
            used = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
            pct = 100.0 * used / max(1, int(context_length))
            threshold = float(self._alert_cfg().get("context_pct", 80) or 0)
            if threshold and pct >= threshold:
                self.alert("context", f"context at {pct:.0f}% of the window", "warning",
                           detail=f"{used}/{context_length} tokens")
        except Exception:
            pass

    def hook_pre_command(self, command=None, surface=None, platform=None, **_kwargs) -> None:
        name = str(command or "").lower()
        sound = COMMAND_SOUNDS.get(name)
        if not sound:
            return
        group = "model" if sound == "model" else "session" if sound == "boot" else "ui" if sound == "compact" else "turn"
        if self.group_enabled(group):
            self.play(sound, platform=platform, surface=surface, event="command", detail=name)

    def hook_approval(self, platform=None, surface=None, description=None, **_kwargs) -> None:
        self.alert("intervention", "approval requested", "warning", detail=str(description or ""))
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
        names = {path.stem for path in self._pack_dir().glob("*.wav")}
        custom = self._pack_dir() / "custom"
        if custom.is_dir():
            names |= {path.stem for path in custom.glob("*.wav")}
        return sorted(names)


def _read_trimmed(path: Path, trim_ms: int = 0) -> tuple[bytes, int]:
    """Read a WAV body as mono 16-bit, optionally trimmed, plus its rate.

    8-bit unsigned and 24-bit PCM are converted to 16-bit; other widths are
    refused. The read is capped at MAX_CUE_SECONDS so a huge file cannot stall
    a hook or fill the cache.
    """
    with wave.open(str(path), "rb") as reader:
        rate = reader.getframerate() or 44100
        channels = max(1, reader.getnchannels())
        width = reader.getsampwidth()
        if width not in (1, 2, 3):
            return b"", rate
        # a crafted WAV can declare a 4 GiB data chunk in a 100-byte file; bound by the
        # real payload so readframes cannot allocate it, and by the cue length cap
        try:
            payload = max(0, path.stat().st_size - 44)
        except OSError:
            payload = 0
        limit = min(payload // max(1, channels * width), int(rate * MAX_CUE_SECONDS))
        raw = reader.readframes(min(reader.getnframes(), limit))
    if width == 1:
        converted = array.array("h", bytes(len(raw) * 2))
        for index, value in enumerate(raw):
            converted[index] = (value - 128) * 256
        frames = converted.tobytes()
    elif width == 3:
        count = len(raw) // 3
        converted = array.array("h", bytes(count * 2))
        for index in range(count):
            base = index * 3
            value = raw[base] | (raw[base + 1] << 8) | (raw[base + 2] << 16)
            if value & 0x800000:
                value -= 0x1000000
            converted[index] = value >> 8
        frames = converted.tobytes()
    else:
        frames = raw[: len(raw) - (len(raw) % 2)]
    if channels > 1 and frames:
        samples = array.array("h")
        samples.frombytes(frames[: len(frames) - (len(frames) % (2 * channels))])
        mono = array.array("h", bytes((len(samples) // channels) * 2))
        for index in range(len(mono)):
            base = index * channels
            mono[index] = int(sum(samples[base:base + channels]) / channels)
        frames = mono.tobytes()
    keep = int(rate * MAX_CUE_SECONDS) * 2  # 2 bytes per mono 16-bit sample
    if len(frames) > keep:
        frames = frames[: keep - (keep % 2)]
    if trim_ms > 0:
        keep_trim = int(rate * trim_ms / 1000.0) * 2
        frames = frames[: keep_trim - (keep_trim % 2)]
    return frames, rate


def _wrap_wav(frames: bytes, rate: int) -> bytes:
    """A complete in-memory WAV image — SND_MEMORY needs a RIFF file, not raw PCM."""
    import io

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(frames)
    return buffer.getvalue()


def _scale_frames(frames: bytes, volume: float) -> bytes | None:
    if volume >= 0.995 or not frames:
        return frames
    if _np is not None:
        try:
            usable = frames[: len(frames) - (len(frames) % 2)]
            samples = _np.frombuffer(usable, dtype="<i2").astype(_np.float32)
            scaled = _np.clip(samples * volume, -32768, 32767).astype("<i2")
            return scaled.tobytes()
        except Exception:
            pass  # fall through to the stdlib oracle
    return _scale_frames_python(frames, volume)


def _scale_frames_python(frames: bytes, volume: float) -> bytes | None:
    samples = array.array("h")
    samples.frombytes(frames[: len(frames) - (len(frames) % 2)])
    if sys.byteorder == "big":
        samples.byteswap()
    for index, value in enumerate(samples):
        samples[index] = int(value * volume)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()
