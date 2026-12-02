"""chirp — sound effects for Hermes.  Loader contract: register(ctx)."""

from __future__ import annotations

import logging
import os
import sys
import time
import wave
from pathlib import Path

from .chirp import Chirp, CUSTOM_HOOKS

logger = logging.getLogger("chirp")

_ENGINE: Chirp | None = None


def register(ctx) -> None:
    global _ENGINE
    engine = Chirp(ctx)
    _ENGINE = engine

    for hook_name, callback in (
        ("on_session_start", engine.hook_session_start),
        ("pre_llm_call", engine.hook_pre_llm),
        ("post_llm_call", engine.hook_post_llm),
        ("on_session_end", engine.hook_session_end),
        ("pre_tool_call", engine.hook_pre_tool),
        ("api_request_error", engine.hook_api_error),
        ("post_api_request", engine.hook_post_api),
        ("pre_command", engine.hook_pre_command),
        ("pre_approval_request", engine.hook_approval),
        ("subagent_start", engine.hook_subagent),
        ("post_compaction", engine.hook_compact),
    ):
        ctx.register_hook(hook_name, engine.traced(hook_name, callback))

    for hook_name in CUSTOM_HOOKS:
        ctx.register_hook(hook_name, engine.custom_hook(hook_name))

    ctx.register_cli_command(
        "chirp",
        help="Play, list and test Hermes sound effects (the chirp plugin).",
        description="Sound-effect controls for the chirp plugin: list the pack, play one sound, test them all, set volume.",
        setup_fn=_setup,
        handler_fn=_handle,
    )
    ctx.register_command(
        "chirp",
        handler=_slash,
        description="Sound effects: /chirp [status|on|off|volume 0.5|test]",
        args_hint="[status|on|off|volume 0.5|test]",
    )

    engine.boot()
    logger.info("chirp: registered hooks (pack=%s, pid=%s)", engine._pack_dir().name, os.getpid())
    # Load-time breadcrumb (only when tracing) so `hermes chirp doctor` and a real turn can be
    # compared without guessing whether the plugin loaded in that process.
    if (os.environ.get("HERMES_CHIRP_TRACE") or "").strip().lower() in {"1", "on", "true", "yes"}:
        try:
            with open(engine._trace_path, "a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {'register':20s} -> {'-':14s} pid={os.getpid()} argv={' '.join(sys.argv[1:4])}\n")
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# `hermes chirp ...`
# --------------------------------------------------------------------------- #

_ACTIONS = ("list", "play", "test", "doctor", "volume", "pack", "ui")


def _launch_ui() -> None:
    """Open the control panel (or the tray, when its venv is installed) with no console window."""
    import subprocess

    from .chirp import PLUGIN_DIR

    app_dir = PLUGIN_DIR / "app"
    venv_pythonw = app_dir / ".venv" / "Scripts" / "pythonw.exe"
    if venv_pythonw.is_file():
        target = app_dir / "chirp_tray.py"
        pythonw = venv_pythonw
    else:
        target = app_dir / "chirp_panel.py"
        pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not target.is_file():
        print(f"control panel not installed: {target}")
        return
    subprocess.Popen([str(pythonw), str(target)], cwd=str(app_dir),
                     creationflags=0x08000000 | 0x00000008, close_fds=True)
    print(f"opened {target.name}")


def _setup(sub) -> None:
    sub.add_argument("action", nargs="?", default="test", choices=_ACTIONS,
                     help="list | play <name> | test [name] | doctor | volume <0-1> | pack")
    sub.add_argument("name", nargs="?", default=None, help="Sound name, or a 0-1 volume for `volume`.")


def _engine_or_none() -> Chirp | None:
    return _ENGINE


def _duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as reader:
            rate = reader.getframerate() or 44100
            return reader.getnframes() / float(rate)
    except Exception:
        return 0.3


def _print_pack(engine: Chirp) -> None:
    pack_dir = engine._pack_dir()
    names = engine.sound_names()
    print(f"chirp pack: {pack_dir}")
    print(f"{len(names)} sound(s): {', '.join(names) if names else '(none)'}")
    print()
    print("event map:")
    print("  session start      boot")
    print("  prompt sent        prompt")
    print("  turn finished      done")
    print("  turn failed        error")
    print("  model change       model")
    print("  tool calls         tool_term / tool_write / tool_read / tool_net / tool_browser / tool_generic")
    print("  approval asked     approval")
    print("  subagent started   subagent")
    print("  compaction         compact")
    print("  /new, /clear       boot")
    print("  /stop              stop")


def _handle(args) -> None:
    engine = _engine_or_none()
    if engine is None:
        print("chirp is not loaded in this process.")
        return

    action = getattr(args, "action", "test") or "test"
    name = getattr(args, "name", None)

    if action == "list":
        _print_pack(engine)
        return

    if action == "pack":
        print(engine._pack_dir())
        return

    if action == "ui":
        _launch_ui()
        return

    if action == "doctor":
        _doctor(engine)
        return

    if action == "volume":
        if name is None:
            print(f"volume: {engine._volume():.2f}")
            return
        try:
            value = max(0.0, min(1.0, float(name)))
        except ValueError:
            print(f"not a number: {name!r}")
            return
        engine.ctx.set_config("volume", value)
        engine._cache.clear()
        print(f"volume set to {value:.2f}")
        engine.play("prompt", force=True, event="volume_test")
        return

    if action == "play":
        if not name:
            print("usage: hermes chirp play <sound>")
            return
        ok = engine.play(name, force=True, event="cli_play")
        print(f"played {name}" if ok else f"could not play {name!r} (missing file or no audio device)")
        return

    # test (default), optionally a single sound
    names = [name] if name else engine.sound_names()
    if not names:
        print(f"no sounds in {engine._pack_dir()}")
        return
    pack_dir = engine._pack_dir()
    for stem in names:
        path = pack_dir / f"{stem}.wav"
        print(f"  {stem:16s} {_duration(path):.2f}s")
        engine.play(stem, force=True, event="cli_test")
        time.sleep(min(_duration(path) + 0.18, 3.0))
    print("done.")


def _slash(raw_args: str) -> str:
    engine = _engine_or_none()
    if engine is None:
        return "chirp is not loaded in this process."
    argv = (raw_args or "").split()
    if not argv or argv[0].lower() in {"status", "help", "?"}:
        return (f"chirp: {'on' if engine._enabled() else 'off'} · volume {engine._volume():.2f} · "
                f"pack {engine._pack_dir().name} · {len(engine.sound_names())} sounds")
    command = argv[0].lower()
    if command in {"on", "off"}:
        engine.ctx.set_config("enabled", command == "on")
        return f"chirp {'on' if command == 'on' else 'off'}."
    if command == "volume":
        if len(argv) < 2:
            return f"chirp volume is {engine._volume():.2f}"
        try:
            value = max(0.0, min(1.0, float(argv[1])))
        except ValueError:
            return f"chirp: not a number: {argv[1]!r}"
        engine.ctx.set_config("volume", value)
        engine._cache.clear()
        engine.play("prompt", force=True, event="slash_volume")
        return f"chirp volume set to {value:.2f}"
    if command == "test":
        engine.play("prompt", force=True, event="slash_test")
        return "played prompt"
    return "usage: /chirp [status|on|off|volume 0.5|test]"


def _doctor(engine: Chirp) -> None:
    problems = 0
    try:
        import winsound  # noqa: F401
        print("  [ok] winsound available")
    except Exception as exc:
        problems += 1
        print(f"  [!!] winsound unavailable: {exc}")

    pack_dir = engine._pack_dir()
    if pack_dir.is_dir():
        print(f"  [ok] pack dir: {pack_dir}")
    else:
        problems += 1
        print(f"  [!!] pack dir missing: {pack_dir}")

    expected = ["boot", "prompt", "done", "error", "model", "approval", "subagent",
                "compact", "stop", "tool_term", "tool_write", "tool_read", "tool_net",
                "tool_browser", "tool_generic"]
    for stem in expected:
        path = pack_dir / f"{stem}.wav"
        if path.is_file():
            print(f"  [ok] {stem}.wav ({_duration(path):.2f}s)")
        else:
            problems += 1
            print(f"  [!!] missing {stem}.wav")

    print(f"  config: enabled={engine._enabled()} volume={engine._volume():.2f} "
          f"pack={engine._cfg('pack', 'default')!r} surfaces={engine._cfg('surfaces', ['cli', 'tui'])!r}")
    print(f"  env kill switch: HERMES_CHIRP={os.environ.get('HERMES_CHIRP', '(unset)')}")
    print("All good." if not problems else f"{problems} problem(s) found.")
