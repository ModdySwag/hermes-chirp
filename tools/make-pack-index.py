"""Build the downloadable pack index: zips + sha256 + packs.json for moddys.net/chirp/packs/.

Run:  python tools/make-pack-index.py [--base-url https://github.com/ModdySwag/hermes-chirp/releases/download/packs-v1/]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

STEMS = ["boot", "prompt", "think", "done", "error", "model", "tool_term", "tool_write",
         "tool_read", "tool_net", "tool_browser", "tool_generic", "approval", "subagent",
         "compact", "stop"]

ROOT = Path(__file__).resolve().parent.parent
PACKS = ROOT / "packs"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="https://github.com/ModdySwag/hermes-chirp/releases/download/packs-v1/")
    args = parser.parse_args()

    entries = []
    problems = []
    for folder in sorted(p for p in PACKS.iterdir() if p.is_dir()):
        missing = [s for s in STEMS if not (folder / f"{s}.wav").is_file()]
        if missing:
            problems.append(f"{folder.name}: missing {', '.join(missing)}")
            continue
        meta_path = folder / "pack.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {"title": folder.name.replace("-", " ").title(), "description": ""}
        zip_path = PACKS / f"{folder.name}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(meta_path, f"{folder.name}/pack.json")
            for stem in STEMS:
                archive.write(folder / f"{stem}.wav", f"{folder.name}/{stem}.wav")
            readme = folder / "README.md"
            if readme.is_file():
                archive.write(readme, f"{folder.name}/README.md")
        data = zip_path.read_bytes()
        entries.append({
            "id": folder.name,
            "title": meta.get("title") or folder.name,
            "description": meta.get("description", ""),
            "tags": meta.get("tags", []),
            "zip": zip_path.name,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })

    index = {"schema": 1, "base_url": args.base_url.rstrip("/") + "/", "packs": entries}
    (PACKS / "packs.json").write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    print(f"packs: {len(entries)} zipped, index at {PACKS / 'packs.json'}")
    if problems:
        print("PROBLEMS:")
        for line in problems:
            print("  " + line)


if __name__ == "__main__":
    main()
