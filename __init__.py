"""chirp — sound effects for Hermes.  Loader contract: register(ctx)."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import wave
import zipfile
from pathlib import Path

from .chirp import Chirp, CUSTOM_HOOKS, PLUGIN_DIR, list_packs, user_packs_dir

#: The settings schema module lives in app/ (shared with the panel).
_APP_DIR = Path(__file__).resolve().parent / "app"
if str(_APP_DIR) not in sys.path:
    sys.path.append(str(_APP_DIR))
import chirp_settings as cs  # noqa: E402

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
        description=("Sound effects: /chirp [status|on|off|volume 0.5|test|profile <name>|"
                     "preset <name>|pack <name>|morph <preset>|mute tools]"),
        args_hint="[status|on|off|volume 0.5|test|profile <name>|preset <name>|pack <name>|morph <preset>|mute tools]",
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
    subs = sub.add_subparsers(dest="command", metavar="command")

    subs.add_parser("list", help="List the playing pack and the event map.")
    play = subs.add_parser("play", help="Play one sound by name.")
    play.add_argument("name")
    test = subs.add_parser("test", help="Play every sound in the pack (optionally one).")
    test.add_argument("name", nargs="?")
    subs.add_parser("doctor", help="Check winsound, the pack and the config.").add_argument(
        "--contrast", action="store_true", help="Print the panel palette contrast table.")
    volume = subs.add_parser("volume", help="Show or set master volume (0-1).")
    volume.add_argument("value", nargs="?")
    subs.add_parser("ui", help="Open the control panel or tray.")
    subs.add_parser("stats", help="Play counts from the event log.")
    trace = subs.add_parser("trace", help="Turn hook tracing on or off.")
    trace.add_argument("state", choices=("on", "off"))
    diag = subs.add_parser("diagnostics", help="Print a diagnostic bundle (optionally as a zip).")
    diag.add_argument("--zip", dest="zip_path", nargs="?", const="", default=None,
                      help="Write a zip; no path means next to the plugin.")

    pack = subs.add_parser("pack", help="List, switch, create or delete sound packs.")
    pack_subs = pack.add_subparsers(dest="pack_command")
    pack_subs.add_parser("list")
    pack_use = pack_subs.add_parser("use"); pack_use.add_argument("name")
    pack_new = pack_subs.add_parser("new"); pack_new.add_argument("name")
    pack_del = pack_subs.add_parser("delete"); pack_del.add_argument("name")
    pack_rotate = pack_subs.add_parser("rotate", help="Rotate sound sets on every new session.")
    pack_rotate.add_argument("state", nargs="?", default="show",
                             choices=("show", "on", "off", "set"))
    pack_rotate.add_argument("names", nargs="*")

    profile = subs.add_parser("profile", help="List, switch, save or delete profiles.")
    profile_subs = profile.add_subparsers(dest="profile_command")
    profile_subs.add_parser("list")
    profile_use = profile_subs.add_parser("use"); profile_use.add_argument("name")
    profile_save = profile_subs.add_parser("save"); profile_save.add_argument("name")
    profile_del = profile_subs.add_parser("delete"); profile_del.add_argument("name")

    preset = subs.add_parser("preset", help="List or install ready-made profiles.")
    preset_subs = preset.add_subparsers(dest="preset_command")
    preset_subs.add_parser("list")
    preset_install = preset_subs.add_parser("install"); preset_install.add_argument("name")

    event = subs.add_parser("event", help="List, add or remove custom event bindings.")
    event_subs = event.add_subparsers(dest="event_command")
    event_subs.add_parser("list")
    event_add = event_subs.add_parser("add")
    event_add.add_argument("hook")
    event_add.add_argument("sound")
    event_add.add_argument("--field", default="")
    event_add.add_argument("--regex", default="")
    event_add.add_argument("--cooldown-ms", type=int, default=500)
    event_add.add_argument("--label", default="")
    event_remove = event_subs.add_parser("remove"); event_remove.add_argument("index", type=int)

    alert = subs.add_parser("alert", help="Alert tools.")
    alert_subs = alert.add_subparsers(dest="alert_command")
    alert_subs.add_parser("test")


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

    command = getattr(args, "command", None) or "test"
    if command == "list":
        _print_pack(engine)
    elif command == "play":
        ok = engine.play(args.name, force=True, event="cli_play")
        print(f"played {args.name}" if ok else f"could not play {args.name!r} (missing file or no audio device)")
    elif command == "test":
        _test_all(engine, getattr(args, "name", None))
    elif command == "doctor":
        _doctor(engine, getattr(args, "contrast", False))
    elif command == "volume":
        _volume_cmd(engine, getattr(args, "value", None))
    elif command == "ui":
        _launch_ui()
    elif command == "pack":
        _pack_cmd(engine, args)
    elif command == "profile":
        _profile_cmd(args)
    elif command == "preset":
        _preset_cmd(args)
    elif command == "event":
        _event_cmd(args)
    elif command == "alert":
        _alert_cmd(engine, args)
    elif command == "diagnostics":
        _diagnostics_cmd(engine, getattr(args, "zip_path", None))
    elif command == "trace":
        _trace_cmd(args.state)
    elif command == "stats":
        _stats_cmd()
    else:
        print(f"unknown command: {command}")


def _test_all(engine: Chirp, only: str | None = None) -> None:
    names = [only] if only else engine.sound_names()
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


# --------------------------------------------------------------------------- #
# settings helpers (the CLI edits the same settings.json the panel writes)
# --------------------------------------------------------------------------- #

def _settings_path() -> Path:
    return Path(os.environ.get("CHIRP_SETTINGS") or (PLUGIN_DIR / "settings.json"))


def _load_settings() -> dict:
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_settings(data: dict) -> Path:
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".chirp-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return path


def _active_name(settings: dict) -> str:
    auto = cs.auto_profile_for(settings)
    if auto and auto in (settings.get("profiles") or {}):
        return auto
    return str(settings.get("active_profile") or "default")


def _effective_settings(settings: dict) -> dict:
    merged = dict(settings)
    name = _active_name(settings)
    profile = (settings.get("profiles") or {}).get(name)
    if name != "default" and isinstance(profile, dict):
        merged.update(profile)
    return merged


def _put_effective(settings: dict, key: str, value) -> None:
    """Write a profile-scoped key into the active profile, or into the base layer."""
    name = _active_name(settings)
    profiles = settings.setdefault("profiles", {})
    if name != "default" and isinstance(profiles.get(name), dict):
        profiles[name][key] = value
    else:
        settings[key] = value


def _version() -> str:
    try:
        text = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
        match = re.search(r"^version:\s*([^\s#]+)", text, re.MULTILINE)
        return match.group(1) if match else "?"
    except Exception:
        return "?"


def _volume_cmd(engine: Chirp, value: str | None) -> None:
    if value is None:
        print(f"volume: {engine._volume():.2f}")
        return
    try:
        level = max(0.0, min(1.0, float(value)))
    except ValueError:
        print(f"not a number: {value!r}")
        return
    settings = _load_settings()
    _put_effective(settings, "volume", level)
    _save_settings(settings)
    engine._settings_at = -10.0
    engine._effective_at = -10.0
    engine.play("prompt", force=True, event="cli_volume")
    print(f"volume set to {level:.2f}")


def _pack_cmd(engine: Chirp, args) -> None:
    sub = getattr(args, "pack_command", None)
    settings = _load_settings()
    if sub is None:
        print(engine._pack_dir())
        return
    packs = list_packs()
    if sub == "list":
        active = str(_effective_settings(settings).get("pack") or "default")
        for name in packs:
            marker = "*" if name == active else " "
            where = "user" if (user_packs_dir() / name).is_dir() else "plugin"
            print(f" {marker} {name:24s} {where}")
        if not packs:
            print("no packs found")
        return
    if sub == "use":
        if args.name not in packs:
            print(f"no such pack: {args.name}. Try: hermes chirp pack list")
            return
        _put_effective(settings, "pack", args.name)
        _save_settings(settings)
        print(f"pack set to {args.name}")
        return
    if sub == "new":
        target = user_packs_dir() / args.name
        if not args.name or target.exists():
            print(f"pack already exists: {target}")
            return
        shutil.copytree(engine._pack_dir(), target)
        _put_effective(settings, "pack", args.name)
        _save_settings(settings)
        print(f"created pack {target} (now playing)")
        return
    if sub == "rotate":
        rotation = settings.get("pack_rotation")
        if not isinstance(rotation, dict):
            rotation = {"enabled": False, "packs": []}
        rotor = str(getattr(args, "state", "show") or "show")
        names = [str(name) for name in (getattr(args, "names", None) or [])]
        if rotor == "set":
            unknown = [name for name in names if name not in packs]
            chosen = [name for name in names if name in packs]
            if not chosen:
                print("usage: hermes chirp pack rotate set <pack> [pack ...]")
                return
            rotation["packs"] = chosen
            rotation["enabled"] = True
            settings["pack_rotation"] = rotation
            _save_settings(settings)
            print("rotation set to: " + ", ".join(chosen) + " (on)")
            if unknown:
                print("ignored (not installed): " + ", ".join(unknown))
            return
        if rotor == "on":
            rotation["enabled"] = True
        elif rotor == "off":
            rotation["enabled"] = False
        settings["pack_rotation"] = rotation
        if rotor in ("on", "off"):
            _save_settings(settings)
        chosen = [name for name in (rotation.get("packs") or []) if name in packs]
        upcoming = engine.rotation_next_pack(raw=settings) if rotation.get("enabled") else None
        print(f"rotation: {'on' if rotation.get('enabled') else 'off'} — {len(chosen)} set(s)"
              + (f", next session: {upcoming}" if upcoming else ""))
        return
    if sub == "delete":
        target = user_packs_dir() / args.name
        if args.name == "default" or not target.is_dir():
            print(f"only packs under {user_packs_dir()} can be deleted: {args.name}")
            return
        shutil.rmtree(target)
        if str(_effective_settings(settings).get("pack") or "default") == args.name:
            _put_effective(settings, "pack", "default")
            _save_settings(settings)
        print(f"deleted pack {args.name}")


def _profile_cmd(args) -> None:
    sub = getattr(args, "profile_command", None)
    settings = _load_settings()
    profiles = settings.setdefault("profiles", {})
    if sub in (None, "list"):
        active = _active_name(settings)
        print(f" {'*' if active == 'default' else ' '} default (base settings)")
        for name in sorted(profiles):
            print(f" {'*' if name == active else ' '} {name}")
        if not profiles:
            print("  (no saved profiles; preset list shows ready-made ones)")
        return
    name = args.name
    if sub == "use":
        if name != "default" and name not in profiles:
            print(f"no such profile: {name}. Try: hermes chirp profile list")
            return
        settings["active_profile"] = name
        _save_settings(settings)
        print(f"profile: {name}")
        return
    if sub == "save":
        effective = _effective_settings(settings)
        profiles[name] = {key: effective.get(key, cs.DEFAULTS.get(key)) for key in cs.PROFILE_KEYS}
        settings["active_profile"] = name
        _save_settings(settings)
        print(f"saved profile: {name}")
        return
    if sub == "delete":
        if name == "default" or name not in profiles:
            print(f"no such profile: {name}")
            return
        profiles.pop(name, None)
        if settings.get("active_profile") == name:
            settings["active_profile"] = "default"
        _save_settings(settings)
        print(f"deleted profile: {name}")


def _preset_cmd(args) -> None:
    sub = getattr(args, "preset_command", None)
    if sub in (None, "list"):
        for name in cs.PROFILE_PRESETS:
            print(name)
        return
    if sub == "install":
        if args.name not in cs.PROFILE_PRESETS:
            print(f"no such preset: {args.name}. Try: hermes chirp preset list")
            return
        settings = _load_settings()
        settings.setdefault("profiles", {})[args.name] = cs.build_profile(args.name)
        settings["active_profile"] = args.name
        _save_settings(settings)
        print(f"installed and now playing preset: {args.name}")


def _event_cmd(args) -> None:
    sub = getattr(args, "event_command", None)
    settings = _load_settings()
    events = settings.get("events") or []
    if sub in (None, "list"):
        if not events:
            print("no custom bindings")
            return
        for index, binding in enumerate(events, start=1):
            label = binding.get("label") or binding.get("hook")
            match = ""
            if binding.get("field"):
                match = f" [{binding['field']} ~ {binding.get('regex') or '*'}]"
            print(f"{index}. when {label}{match} -> {binding.get('sound')} "
                  f"(cooldown {int(binding.get('cooldown_ms', 0))} ms)")
        return
    if sub == "add":
        known = set(CUSTOM_HOOKS) | {
            "on_session_start", "pre_llm_call", "post_llm_call", "on_session_end",
            "pre_tool_call", "api_request_error", "post_api_request", "pre_command",
            "pre_approval_request", "subagent_start", "post_compaction"}
        if args.hook not in known:
            print(f"unknown hook: {args.hook}")
            print("known: " + ", ".join(sorted(known)))
            return
        binding = {"hook": args.hook, "field": args.field, "regex": args.regex,
                   "sound": args.sound, "cooldown_ms": max(0, args.cooldown_ms), "enabled": True}
        if args.label:
            binding["label"] = args.label
        settings.setdefault("events", []).append(binding)
        _save_settings(settings)
        match = f" [{args.field} ~ {args.regex}]" if args.field else ""
        print(f"bound: when {args.hook}{match} -> {args.sound}")
        return
    if sub == "remove":
        if not 1 <= args.index <= len(events):
            print(f"index out of range (1-{len(events)})")
            return
        removed = events.pop(args.index - 1)
        _save_settings(settings)
        print(f"removed: when {removed.get('hook')} -> {removed.get('sound')}")


def _alert_cmd(engine: Chirp, args) -> None:
    if getattr(args, "alert_command", None) != "test":
        print("usage: hermes chirp alert test")
        return
    engine._alert_at.pop("turn_failed", None)  # a manual test is never rate-limited
    ok = engine.alert("turn_failed", "test alert from the command line",
                      "info", detail="hermes chirp alert test")
    print("test alert written and played" if ok else "alert did not fire (alerts disabled?)")


def _redacted_settings() -> dict:
    secret = re.compile(r"key|token|secret|password", re.IGNORECASE)

    def scrub(value):
        if isinstance(value, dict):
            return {str(k): ("***" if secret.search(str(k)) else scrub(v)) for k, v in value.items()}
        if isinstance(value, list):
            return [scrub(item) for item in value]
        return value

    return scrub(_load_settings())


def _tail(path: Path, lines: int) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except Exception as exc:
        return f"(no {path.name}: {exc})"


def _diagnostics_text(engine: Chirp) -> str:
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        _doctor(engine)
    parts = [
        f"chirp {_version()}  python {sys.version.split()[0]}",
        f"plugin:   {PLUGIN_DIR}",
        f"settings: {_settings_path()}",
        "",
        "== doctor ==",
        buffer.getvalue().strip(),
        "",
        "== last alerts (10) ==",
        _tail(PLUGIN_DIR / "alerts.jsonl", 10),
        "",
        "== last events (10) ==",
        _tail(PLUGIN_DIR / "events.jsonl", 10),
        "",
        "== panel.log (40) ==",
        _tail(PLUGIN_DIR / "panel.log", 40),
        "",
        "== tray.log (40) ==",
        _tail(PLUGIN_DIR / "tray.log", 40),
    ]
    return "\n".join(parts)


def _diagnostics_cmd(engine: Chirp, zip_path: str | None) -> None:
    text = _diagnostics_text(engine)
    print(text)
    if zip_path is None:
        return
    target = Path(zip_path) if zip_path else PLUGIN_DIR / f"chirp-diagnostics-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("diagnostics.txt", text + "\n")
        archive.writestr("settings-redacted.json", json.dumps(_redacted_settings(), indent=2) + "\n")
        archive.writestr("alerts-tail.txt", _tail(PLUGIN_DIR / "alerts.jsonl", 50) + "\n")
        archive.writestr("events-tail.txt", _tail(PLUGIN_DIR / "events.jsonl", 50) + "\n")
        archive.writestr("panel-log.txt", _tail(PLUGIN_DIR / "panel.log", 200) + "\n")
        archive.writestr("tray-log.txt", _tail(PLUGIN_DIR / "tray.log", 200) + "\n")
    print(f"\ndiagnostics zip: {target}")


def _trace_cmd(state: str) -> None:
    marker = PLUGIN_DIR / "TRACE"
    if state == "on":
        marker.write_text(f"created {time.strftime('%Y-%m-%d %H:%M:%S')}\n", encoding="utf-8")
        print(f"trace on — hooks append to {PLUGIN_DIR / 'logs' / 'chirp-trace.log'}")
    else:
        marker.unlink(missing_ok=True)
        print("trace off")


def _stats_cmd() -> None:
    path = PLUGIN_DIR / "events.jsonl"
    counts: dict[str, int] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        print("no events recorded yet (RECORD EVENTS is off or Hermes has not fired hooks)")
        return
    for line in lines[-5000:]:
        try:
            entry = json.loads(line)
        except Exception:
            continue
        hook = str(entry.get("hook") or entry.get("event") or "?")
        counts[hook] = counts.get(hook, 0) + 1
    if not counts:
        print("no events recorded yet")
        return
    print(f"{len(lines)} logged event(s); counts by hook (last 5000):")
    for hook, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:15]:
        print(f"  {count:6d}  {hook}")


def _bump(engine: Chirp) -> None:
    """Force the engine to re-read settings.json on the next access."""
    engine._settings_at = -10.0
    engine._effective_at = -10.0


def _slash(raw_args: str) -> str:
    engine = _engine_or_none()
    if engine is None:
        return "chirp is not loaded in this process."
    argv = (raw_args or "").split()
    command = argv[0].lower() if argv else "status"

    if command in {"status", "help", "?"}:
        active = _active_name(_load_settings())
        return (f"chirp: {'on' if engine._enabled() else 'off'} · volume {engine._volume():.2f} · "
                f"pack {engine._pack_dir().name} · profile {active} · {len(engine.sound_names())} sounds")
    if command in {"on", "off"}:
        settings = _load_settings()
        _put_effective(settings, "enabled", command == "on")
        _save_settings(settings)
        _bump(engine)
        return f"chirp {'on' if command == 'on' else 'off'}."
    if command == "volume":
        if len(argv) < 2:
            return f"chirp volume is {engine._volume():.2f}"
        try:
            value = max(0.0, min(1.0, float(argv[1])))
        except ValueError:
            return f"chirp: not a number: {argv[1]!r}"
        settings = _load_settings()
        _put_effective(settings, "volume", value)
        _save_settings(settings)
        _bump(engine)
        engine.play("prompt", force=True, event="slash_volume")
        return f"chirp volume set to {value:.2f}"
    if command == "test":
        engine.play("prompt", force=True, event="slash_test")
        return "played prompt"
    if command == "profile":
        if len(argv) < 2:
            return "usage: /chirp profile <name>   (hermes chirp profile list shows them)"
        name = argv[1]
        settings = _load_settings()
        if name != "default" and name not in (settings.get("profiles") or {}):
            return f"chirp: no such profile: {name}"
        settings["active_profile"] = name
        _save_settings(settings)
        _bump(engine)
        return f"chirp profile: {name}"
    if command == "preset":
        if len(argv) < 2:
            return "usage: /chirp preset <name>   (hermes chirp preset list shows them)"
        name = argv[1]
        if name not in cs.PROFILE_PRESETS:
            return f"chirp: no such preset: {name}"
        settings = _load_settings()
        settings.setdefault("profiles", {})[name] = cs.build_profile(name)
        settings["active_profile"] = name
        _save_settings(settings)
        _bump(engine)
        return f"chirp preset installed and playing: {name}"
    if command == "pack":
        if len(argv) < 2:
            return "usage: /chirp pack <name|rotate on|off>   (hermes chirp pack list shows them)"
        name = argv[1]
        if name == "rotate":
            action = argv[2].lower() if len(argv) > 2 else "show"
            settings = _load_settings()
            rotation = settings.get("pack_rotation")
            if not isinstance(rotation, dict):
                rotation = {"enabled": False, "packs": []}
            if action in ("on", "off"):
                rotation["enabled"] = action == "on"
                settings["pack_rotation"] = rotation
                _save_settings(settings)
                _bump(engine)
                return f"chirp rotation: {action}"
            upcoming = engine.rotation_next_pack(raw=settings)
            return (f"chirp rotation: {'on' if rotation.get('enabled') else 'off'} — "
                    f"next: {upcoming or '(no sets chosen)'}")
        if name not in list_packs():
            return f"chirp: no such pack: {name}"
        settings = _load_settings()
        _put_effective(settings, "pack", name)
        _save_settings(settings)
        _bump(engine)
        return f"chirp pack: {name}"
    if command == "morph":
        if len(argv) < 2:
            return "usage: /chirp morph <clean|chipmunk|demon|ghost|lofi|radio|robot>"
        name = argv[1].lower()
        preset = cs.MORPH_PRESETS.get(name)
        if not preset:
            return "chirp morph presets: " + ", ".join(cs.MORPH_PRESETS)
        settings = _load_settings()
        _put_effective(settings, "morph", dict(preset))
        _save_settings(settings)
        _bump(engine)
        return f"chirp morph: {name}"
    if command in {"mute", "unmute"}:
        topic = argv[1].lower() if len(argv) > 1 else "all"
        flags = {"tools": "tool_sounds", "turn": "turn_sounds", "session": "session_sounds",
                 "ui": "ui_sounds", "model": "model_sounds", "think": "think_sounds"}
        on = command == "unmute"
        settings = _load_settings()
        if topic == "all":
            _put_effective(settings, "enabled", on)
        elif topic in flags:
            _put_effective(settings, flags[topic], on)
        else:
            return "usage: /chirp mute|unmute [tools|turn|session|ui|model|think|all]"
        _save_settings(settings)
        _bump(engine)
        return f"chirp {'unmuted' if on else 'muted'}: {topic}"
    return ("usage: /chirp [status|on|off|volume 0.5|test|profile <name>|preset <name>|"
            "pack <name>|morph <preset>|mute tools]")


def _doctor(engine: Chirp, contrast: bool = False) -> None:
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

    expected = ["boot", "prompt", "think", "done", "error", "model", "approval", "subagent",
                "compact", "stop", "tool_term", "tool_write", "tool_read", "tool_net",
                "tool_browser", "tool_generic"]
    for stem in expected:
        path = pack_dir / f"{stem}.wav"
        if path.is_file():
            print(f"  [ok] {stem}.wav ({_duration(path):.2f}s)")
        else:
            problems += 1
            print(f"  [!!] missing {stem}.wav")

    rows = cs.contrast_report()
    failing = [row for row in rows if not row[3]]
    for label, ratio, floor, _ok in failing:
        problems += 1
        print(f"  [!!] contrast {label}: {ratio:.2f}:1 (needs {floor:.1f}:1)")
    if contrast:
        print("  palette contrast (WCAG AA):")
        for label, ratio, floor, ok in rows:
            print(f"  [{'ok' if ok else '!!'}] {label}: {ratio:.2f}:1 (needs {floor:.1f}:1)")
    elif not failing:
        print(f"  [ok] palette contrast: {len(rows)}/{len(rows)} text pairs pass AA")

    print(f"  config: enabled={engine._enabled()} volume={engine._volume():.2f} "
          f"pack={engine._cfg('pack', 'default')!r} surfaces={engine._cfg('surfaces', ['cli', 'tui'])!r}")
    print(f"  env kill switch: HERMES_CHIRP={os.environ.get('HERMES_CHIRP', '(unset)')}")
    print("All good." if not problems else f"{problems} problem(s) found.")
