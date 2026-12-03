"""chirp — sound effects for Hermes.  Loader contract: register(ctx)."""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import wave
from pathlib import Path

from .chirp import Chirp, CUSTOM_HOOKS, PLUGIN_DIR, list_packs, packs_roots, user_packs_dir

#: The settings schema module lives in app/ (shared with the panel).
_APP_DIR = Path(__file__).resolve().parent / "app"
if str(_APP_DIR) not in sys.path:
    sys.path.append(str(_APP_DIR))
import chirp_settings as cs  # noqa: E402
import chirp_diag  # noqa: E402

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

def _launch_ui(web: bool = True, tray: bool = False) -> None:
    """Open the Studio window by default; --tray opens the tray instead."""
    import subprocess

    from .chirp import PLUGIN_DIR

    app_dir = PLUGIN_DIR / "app"
    if os.name == "nt":
        venv_python = app_dir / ".venv" / "Scripts" / "pythonw.exe"
        python = venv_python if venv_python.is_file() else Path(sys.executable).with_name("pythonw.exe")
        flags = 0x08000000 | 0x00000008
    else:
        venv_python = app_dir / ".venv" / "bin" / "python"
        python = venv_python if venv_python.is_file() else Path(sys.executable)
        flags = 0
    if web and not tray:
        webpanel = app_dir / "chirp_webpanel.py"
        if venv_python.is_file() and webpanel.is_file():
            subprocess.Popen([str(python), str(webpanel)], cwd=str(app_dir),
                             creationflags=flags, close_fds=True)
            print("opened chirp_webpanel.py")
            return
        print("web panel needs the panel venv (app/.venv); opening the desktop surfaces")
    target = app_dir / ("chirp_tray.py" if venv_python.is_file() else "chirp_panel.py")
    if not target.is_file():
        print(f"control panel not installed: {target}")
        return
    subprocess.Popen([str(python), str(target)], cwd=str(app_dir),
                     creationflags=flags, close_fds=True)
    print(f"opened {target.name}")


def _studio_cmd(engine, args) -> None:
    """Serve the Studio UI locally and open it; blocks until Ctrl+C."""
    import chirp_studio

    ctx = chirp_studio.StudioContext(
        engine, _settings_path(), PLUGIN_DIR / "app" / "studio.html", _version(),
        list_packs=list_packs, user_packs_dir=user_packs_dir, packs_roots=packs_roots)
    chirp_studio.serve(ctx, port=getattr(args, "port", 0),
                       open_browser=not getattr(args, "no_open", False))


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
    ui = subs.add_parser("ui", help="Open the Studio window (or the tray).")
    ui.add_argument("--web", action="store_true",
                    help="Open the Studio window (the default).")
    ui.add_argument("--tray", action="store_true",
                    help="Open the tray instead of the Studio window.")
    studio = subs.add_parser("studio", help="Open the local web Studio (Phase 1).")
    studio.add_argument("--port", type=int, default=0)
    studio.add_argument("--no-open", action="store_true")
    subs.add_parser("stats", help="Play counts from the event log.")
    trace = subs.add_parser("trace", help="Turn hook tracing on or off.")
    trace.add_argument("state", choices=("on", "off"))
    diag = subs.add_parser("diagnostics", help="Print a diagnostic bundle (optionally as a zip).")
    diag.add_argument("--zip", dest="zip_path", nargs="?", const="", default=None,
                      help="Write a zip; no path means next to the plugin.")
    config = subs.add_parser("config", help="Read any settings key, or set one (dots allowed).")
    config_subs = config.add_subparsers(dest="config_command")
    config_get = config_subs.add_parser("get"); config_get.add_argument("key", nargs="?")
    config_set = config_subs.add_parser("set")
    config_set.add_argument("key")
    config_set.add_argument("value")
    config_unset = config_subs.add_parser("unset"); config_unset.add_argument("key")

    pet = subs.add_parser("pet", help="Resize, show or hide the chirp bird pet.")
    pet_subs = pet.add_subparsers(dest="pet_action")
    pet_size = pet_subs.add_parser("size")
    pet_size.add_argument("value", nargs="?", default="")
    pet_subs.add_parser("show")
    pet_subs.add_parser("hide")
    pet_subs.add_parser("status")
    pack = subs.add_parser("pack", help="List, switch, create or delete sound packs.")
    pack_subs = pack.add_subparsers(dest="pack_command")
    pack_subs.add_parser("list")
    pack_use = pack_subs.add_parser("use"); pack_use.add_argument("name")
    pack_new = pack_subs.add_parser("new"); pack_new.add_argument("name")
    pack_del = pack_subs.add_parser("delete"); pack_del.add_argument("name")
    pack_rotate = pack_subs.add_parser("rotate", help="Rotate sound sets on every new session.")
    pack_rotate.add_argument("state", nargs="?", default="show",
                             choices=("show", "on", "off", "set", "next"))
    pack_rotate.add_argument("names", nargs="*")

    profile = subs.add_parser("profile", help="List, switch, save or delete profiles.")
    profile_subs = profile.add_subparsers(dest="profile_command")
    profile_subs.add_parser("list")
    profile_use = profile_subs.add_parser("use"); profile_use.add_argument("name")
    profile_save = profile_subs.add_parser("save"); profile_save.add_argument("name")
    profile_del = profile_subs.add_parser("delete"); profile_del.add_argument("name")
    profile_dup = profile_subs.add_parser("duplicate")
    profile_dup.add_argument("source"); profile_dup.add_argument("target")
    profile_rename = profile_subs.add_parser("rename")
    profile_rename.add_argument("old"); profile_rename.add_argument("new")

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


_SETTINGS_WRITERS = {"volume", "pack", "profile", "preset", "event", "config"}
_SLASH_WRITERS = {"on", "off", "volume", "profile", "preset", "pack", "morph", "mute", "unmute"}


def _dispatch(args) -> None:
    engine = _engine_or_none()
    if engine is None:
        print("chirp is not loaded in this process.")
        return
    command = getattr(args, "command", None) or "test"
    if command in _SETTINGS_WRITERS:
        # The read-modify-write spans the whole command: load at the top,
        # mutate, save at the bottom — one lock, no lost update.
        with cs.locked(_settings_path()):
            _dispatch_locked(engine, args, command)
    else:
        _dispatch_locked(engine, args, command)


def _dispatch_locked(engine: Chirp, args, command: str) -> None:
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
        _launch_ui(tray=getattr(args, "tray", False))
    elif command == "studio":
        _studio_cmd(engine, args)
    elif command == "pet":
        _pet_cmd(args)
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
    elif command == "config":
        _config_cmd(args)
    elif command == "trace":
        _trace_cmd(args.state)
    elif command == "stats":
        _stats_cmd()
    else:
        print(f"unknown command: {command}")


def _pet_cmd(args) -> None:
    import chirp_pet
    action = getattr(args, "pet_action", None) or "status"
    if action == "size":
        value = getattr(args, "value", "") or ""
        if not value:
            state = chirp_pet.state()
            print(f"bird size: {state['scale']:g} · {'shown' if state['enabled'] else 'hidden'}")
            return
        ok, message = chirp_pet.set_size(value)
        print(f"bird size: {message}" if ok else f"bird: {message}")
        return
    if action in {"show", "hide"}:
        ok, message = (chirp_pet.show() if action == "show" else chirp_pet.hide())
        print(("bird shown" if action == "show" else "bird hidden") if ok else f"bird: {message}")
        return
    state = chirp_pet.state()
    print(f"bird: size {state['scale']:g} ({state['preset']}) · "
          f"{'shown' if state['enabled'] else 'hidden'}")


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
    """The live settings, with the defaults filled and shapes normalised.

    Raises cs.SettingsReadError when the file exists but cannot be read; callers
    must refuse to write rather than replace the user's profiles with defaults.
    """
    return cs.load(_settings_path())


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


def _coerce_value(text: str):
    """Parse a CLI value: booleans in plain words, JSON, else the raw string."""
    lowered = str(text).strip().lower()
    if lowered in {"on", "yes"}:
        return True
    if lowered in {"off", "no"}:
        return False
    try:
        return json.loads(text)
    except Exception:
        return text


def _put_path(settings: dict, key: str, value) -> str:
    """Write a dotted key into the right layer; returns the layer name."""
    root = str(key).split(".", 1)[0]
    if root in cs.PROFILE_KEYS:
        name = _active_name(settings)
        profiles = settings.setdefault("profiles", {})
        if name != "default" and isinstance(profiles.get(name), dict):
            cs.set_path(profiles[name], key, value)
            return name
    cs.set_path(settings, key, value)
    return "default"


def _unset_path(settings: dict, key: str) -> str:
    """Remove a dotted key from the right layer; returns the layer name or ''."""
    root = str(key).split(".", 1)[0]
    if root in cs.PROFILE_KEYS:
        name = _active_name(settings)
        profiles = settings.setdefault("profiles", {})
        if name != "default" and isinstance(profiles.get(name), dict):
            return name if cs.unset_path(profiles[name], key) else ""
    return "default" if cs.unset_path(settings, key) else ""


def _config_cmd(args) -> None:
    sub = getattr(args, "config_command", None)
    settings = _load_settings()
    effective = cs.with_defaults(_effective_settings(settings))
    if sub in (None, "get"):
        key = getattr(args, "key", None)
        if not key:
            print(json.dumps(chirp_diag.redact(effective), indent=2, sort_keys=True))
            return
        if chirp_diag.SECRET.search(str(key)):
            print("***")
            return
        value = cs.get_path(effective, key, None)
        if value is None:
            print(f"(unset) {key}")
        else:
            print(json.dumps(value, indent=2, sort_keys=True))
        return
    if sub == "set":
        value = _coerce_value(args.value)
        layer = _put_path(settings, args.key, value)
        _save_settings(settings)
        where = "active profile" if layer != "default" else "base"
        print(f"{args.key} = {json.dumps(value)} ({where})")
        return
    if sub == "unset":
        layer = _unset_path(settings, args.key)
        if not layer:
            print(f"(not set) {args.key}")
            return
        _save_settings(settings)
        where = "active profile" if layer != "default" else "base"
        print(f"{args.key} unset ({where})")
        return
    print("usage: hermes chirp config get [key] | set <key> <value> | unset <key>")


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


def _pack_name_problem(name: str) -> str | None:
    """Reject anything that could escape the user packs root or shadow the base set."""
    if str(name).casefold() == "default":
        return "the default pack is the base library and cannot be created or deleted"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", str(name or "")):
        return f"bad pack name: {name!r}"
    return None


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
        problem = _pack_name_problem(args.name)
        if problem:
            print(problem)
            return
        target = user_packs_dir() / args.name
        if target.exists():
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
        if rotor == "next":
            pick = engine.rotation_advance()
            if pick:
                print(f"rotated to {pick} (this process plays it now; the next session moves on)")
            else:
                print("rotation is off or no chosen set is installed")
            return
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
        problem = _pack_name_problem(args.name)
        if problem:
            print(problem)
            return
        for profile_name, profile in (settings.get("profiles") or {}).items():
            if isinstance(profile, dict) and str(profile.get("pack") or "") == args.name:
                print(f"profile {profile_name!r} uses this set; switch that profile first")
                return
        target = user_packs_dir() / args.name
        if not target.is_dir():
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
    name = getattr(args, "name", None)
    if sub == "duplicate":
        source, target = args.source, args.target
        if source not in profiles:
            print(f"no such profile: {source}")
            return
        if target == "default" or target in profiles:
            print(f"profile already exists: {target}")
            return
        profiles[target] = copy.deepcopy(profiles[source])
        _save_settings(settings)
        print(f"duplicated profile: {source} -> {target}")
        return
    if sub == "rename":
        old, new = args.old, args.new
        if old == "default" or old not in profiles:
            print(f"no such profile: {old}")
            return
        if new == "default" or new in profiles:
            print(f"profile already exists: {new}")
            return
        profiles[new] = profiles.pop(old)
        if settings.get("active_profile") == old:
            settings["active_profile"] = new
        for rule in settings.get("auto_profiles") or []:
            if isinstance(rule, dict) and rule.get("profile") == old:
                rule["profile"] = new
        _save_settings(settings)
        print(f"renamed profile: {old} -> {new}")
        return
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
        profiles[name] = cs.snapshot(effective)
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
        settings["auto_profiles"] = [rule for rule in (settings.get("auto_profiles") or [])
                                     if not (isinstance(rule, dict)
                                             and str(rule.get("profile") or "") == name)]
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


def _diagnostics_cmd(engine: Chirp, zip_path: str | None) -> None:
    settings = _load_settings()
    text = chirp_diag.build_text(engine, PLUGIN_DIR, _settings_path(), _version(),
                                 settings=settings)
    print(text)
    if zip_path is None:
        return
    target = Path(zip_path) if zip_path else chirp_diag.default_zip_name(PLUGIN_DIR)
    chirp_diag.write_zip(target, engine, PLUGIN_DIR, _settings_path(), _version(),
                         settings=settings)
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


# ------------------------------------------------------------------ slash surface
#
# /chirp keeps one public entry point (_slash); each command is a small handler
# so the router stays a readable table instead of a 150-line if/elif ladder.
# Every handler returns the exact reply string the old branches returned.

_SLASH_USAGE = ("usage: /chirp [status|on|off|volume 0.5|test|profile <name>|preset <name>|"
                "pack <name>|morph <preset>|mute tools]")


def _slash_status(engine: Chirp, platform: str | None) -> str:
    active = _active_name(_load_settings())
    line = (f"chirp: {'on' if engine._enabled() else 'off'} · volume {engine._volume():.2f} · "
            f"pack {engine._pack_dir().name} · profile {active} · {len(engine.sound_names())} sounds")
    if platform and not engine._allow(platform):
        line += f"\nthis surface ({platform}) is silent — type /chirp on {platform} to hear it here"
    return line


def _slash_switch(engine: Chirp, argv: list[str], command: str) -> str:
    """`/chirp on|off [surface]`: master switch without a surface, list edit with one."""
    settings = _load_settings()
    target = argv[1].strip().lower() if len(argv) > 1 else ""
    if target:
        raw = settings.get("surfaces") or []
        if isinstance(raw, str):
            raw = [p for p in raw.replace(";", ",").split(",") if p.strip()]
        current = [str(s).strip().lower() for s in raw if str(s).strip()]
        if command == "on" and target not in current:
            current.append(target)
        if command == "off":
            current = [s for s in current if s != target]
        if not current:
            return "chirp: refusing to leave surfaces empty — /chirp on all enables every surface"
        _put_effective(settings, "surfaces", current)
        _save_settings(settings)
        _bump(engine)
        return (f"chirp: {target} {'added to' if command == 'on' else 'removed from'} surfaces "
                f"({', '.join(current)})")
    _put_effective(settings, "enabled", command == "on")
    _save_settings(settings)
    _bump(engine)
    return f"chirp {'on' if command == 'on' else 'off'}."


def _slash_pet(argv: list[str]) -> str:
    import chirp_pet
    action = argv[1].lower() if len(argv) > 1 else "status"
    if action == "size":
        value = argv[2] if len(argv) > 2 else ""
        if not value:
            state = chirp_pet.state()
            return (f"bird size: {state['scale']:g} ({state['preset']}) · "
                    f"{'shown' if state['enabled'] else 'hidden'}")
        ok, message = chirp_pet.set_size(value)
        return f"bird size: {message}" if ok else f"bird: {message}"
    if action in {"show", "on"}:
        ok, message = chirp_pet.show()
        return "bird shown" if ok else f"bird: {message}"
    if action in {"hide", "off"}:
        ok, message = chirp_pet.hide()
        return "bird hidden" if ok else f"bird: {message}"
    ok, message = chirp_pet.set_size(action)
    return f"bird size: {message}" if ok else f"bird: {message}"


def _slash_volume(engine: Chirp, argv: list[str]) -> str:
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


def _slash_test(engine: Chirp) -> str:
    engine.play("prompt", force=True, event="slash_test")
    return "played prompt"


def _slash_profile(engine: Chirp, argv: list[str]) -> str:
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


def _slash_preset(engine: Chirp, argv: list[str]) -> str:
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


def _slash_pack_rotate(engine: Chirp, argv: list[str]) -> str:
    action = argv[2].lower() if len(argv) > 2 else "show"
    settings = _load_settings()
    rotation = settings.get("pack_rotation")
    if not isinstance(rotation, dict):
        rotation = {"enabled": False, "packs": []}
    if action == "next":
        pick = engine.rotation_advance()
        _bump(engine)
        return (f"chirp rotated to {pick}" if pick
                else "chirp rotation is off or no chosen set is installed")
    if action in ("on", "off"):
        rotation["enabled"] = action == "on"
        settings["pack_rotation"] = rotation
        _save_settings(settings)
        _bump(engine)
        return f"chirp rotation: {action}"
    upcoming = engine.rotation_next_pack(raw=settings)
    return (f"chirp rotation: {'on' if rotation.get('enabled') else 'off'} — "
            f"next: {upcoming or '(no sets chosen)'}")


def _slash_pack(engine: Chirp, argv: list[str]) -> str:
    if len(argv) < 2:
        return "usage: /chirp pack <name|rotate on|off>   (hermes chirp pack list shows them)"
    name = argv[1]
    if name == "rotate":
        return _slash_pack_rotate(engine, argv)
    if name not in list_packs():
        return f"chirp: no such pack: {name}"
    settings = _load_settings()
    _put_effective(settings, "pack", name)
    _save_settings(settings)
    _bump(engine)
    return f"chirp pack: {name}"


def _slash_morph(engine: Chirp, argv: list[str]) -> str:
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


def _slash_mute(engine: Chirp, argv: list[str], command: str) -> str:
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


def _slash_impl(raw_args: str, platform: str | None = None, **_kwargs) -> str:
    engine = _engine_or_none()
    if engine is None:
        return "chirp is not loaded in this process."
    argv = (raw_args or "").split()
    command = argv[0].lower() if argv else "status"

    if command in {"status", "help", "?"}:
        return _slash_status(engine, platform)
    if command in {"on", "off"}:
        return _slash_switch(engine, argv, command)
    if command == "pet":
        return _slash_pet(argv)
    if command == "volume":
        return _slash_volume(engine, argv)
    if command == "test":
        return _slash_test(engine)
    if command == "profile":
        return _slash_profile(engine, argv)
    if command == "preset":
        return _slash_preset(engine, argv)
    if command == "pack":
        return _slash_pack(engine, argv)
    if command == "morph":
        return _slash_morph(engine, argv)
    if command in {"mute", "unmute"}:
        return _slash_mute(engine, argv, command)
    return _SLASH_USAGE


def _slash(raw_args: str, platform: str | None = None, **_kwargs) -> str:
    command = ((raw_args or "").split() or ["status"])[0].lower()
    try:
        if command in _SLASH_WRITERS:
            with cs.locked(_settings_path()):
                return _slash_impl(raw_args, platform=platform, **_kwargs)
        return _slash_impl(raw_args, platform=platform, **_kwargs)
    except cs.SettingsReadError as exc:
        return f"chirp: settings file is unreadable — not changing anything ({exc})"


def _handle(args) -> None:
    try:
        _dispatch(args)
    except cs.SettingsReadError as exc:
        print(f"chirp: {exc}")
        print("Fix or remove the settings file and retry; nothing was written.")


def _doctor(engine: Chirp, contrast: bool = False) -> None:
    for line in chirp_diag.doctor_lines(engine, contrast):
        print(line)
