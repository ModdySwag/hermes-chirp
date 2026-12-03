"""Smoke the real Tk panel's pack-library path end to end (index → install → switch).

Runs offscreen: builds the panel, opens the library against a local file:// index,
installs one pack, and checks the dropdown + settings actually changed.

    app/.venv/Scripts/python.exe tools/smoke-pack-ui.py
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import wave
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "app"
for entry in (str(REPO_ROOT), str(APP_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)


def wav_bytes() -> bytes:
    import io

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(44100)
        writer.writeframes(b"\x00\x01" * 64)
    return buffer.getvalue()


def build_site(site: Path) -> dict:
    zip_path = site / "demo-pack.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("demo-pack/pack.json", json.dumps({"title": "Demo Pack", "tags": ["demo"]}))
        for stem in ("boot", "prompt", "done", "error", "model", "tool_generic"):
            archive.writestr(f"demo-pack/{stem}.wav", wav_bytes())
    data = zip_path.read_bytes()
    index = {
        "schema": 1,
        "base_url": site.as_uri() + "/",
        "packs": [{
            "id": "demo-pack", "title": "Demo Pack", "description": "smoke test pack",
            "tags": ["demo"], "zip": zip_path.name, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }],
    }
    (site / "packs.json").write_text(json.dumps(index), encoding="utf-8")
    return index


def pump(root, predicate, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        root.update()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def main() -> int:
    tmp = tempfile.TemporaryDirectory(prefix="chirp-ui-smoke-")
    root_dir = Path(tmp.name)
    site = root_dir / "site"
    site.mkdir()
    home = root_dir / "home"
    home.mkdir()
    plugin = root_dir / "plugin"
    (plugin / "sounds").mkdir(parents=True)
    shutil.copytree(REPO_ROOT / "sounds" / "default", plugin / "sounds" / "default")
    settings_path = root_dir / "settings.json"

    os.environ["HERMES_HOME"] = str(home)
    os.environ["CHIRP_SETTINGS"] = str(settings_path)

    import chirp as engine_mod
    engine_mod.PLUGIN_DIR = plugin
    engine_mod.SOUNDS_DIR = plugin / "sounds"

    import tkinter as tk
    import chirp_panel

    index = build_site(site)
    root = tk.Tk()
    root.withdraw()
    panel = chirp_panel.Panel(root)
    panel.settings["pack_index_url"] = (site / "packs.json").as_uri()

    if "demo-pack" in engine_mod.list_packs():
        print("FAIL: demo-pack already present before install")
        return 1

    panel._open_pack_browser()
    panel._packs_win.withdraw()
    if not pump(root, lambda: bool(panel._pack_rows)):
        print(f"FAIL: index never loaded (status={panel._pack_status_label.cget('text')!r})")
        return 1
    if len(panel._pack_rows) != 1:
        print(f"FAIL: expected 1 row, got {len(panel._pack_rows)}")
        return 1
    row = panel._pack_tree.item("demo-pack")
    if "available" not in str(row["values"]):
        print(f"FAIL: row not marked available: {row['values']}")
        return 1

    panel._pack_tree.selection_set("demo-pack")
    panel._install_selected_packs()
    if not pump(root, lambda: "installed 1 pack" in panel._pack_status_label.cget("text")):
        print(f"FAIL: install never finished (status={panel._pack_status_label.cget('text')!r})")
        return 1

    target = home / "chirp-packs" / "demo-pack"
    if not (target / "boot.wav").is_file():
        print(f"FAIL: pack not on disk at {target}")
        return 1
    if panel.settings.get("pack") != "demo-pack":
        print(f"FAIL: settings pack is {panel.settings.get('pack')!r}")
        return 1
    menu_labels = [panel.cmb_pack["menu"].entrycget(i, "label")
                   for i in range(panel.cmb_pack["menu"].index("end") + 1)]
    if "demo-pack" not in menu_labels:
        print(f"FAIL: dropdown lacks demo-pack: {menu_labels}")
        return 1
    if panel.pack_dir != target:
        print(f"FAIL: panel pack_dir is {panel.pack_dir}, expected {target}")
        return 1
    row = panel._pack_tree.item("demo-pack")
    if "installed" not in str(row["values"]):
        print(f"FAIL: row not marked installed after install: {row['values']}")
        return 1

    print("PASS: index loaded, pack verified+installed, dropdown and settings updated")
    print(f"  site={site}")
    print(f"  installed={target}")
    print(f"  pack_dir={panel.pack_dir}")
    print(f"  menu={menu_labels}")
    root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
