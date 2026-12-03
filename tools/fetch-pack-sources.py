"""Fetch the pack source WAVs that back the published library.

The 512 source cues are not carried in git: every clone would pay ~84 MB for
files the plugin never ships (the plugin ships sounds/default; the 32 genre
packs are release zips).  They live in the `packs-src-v2` release asset.

    app/.venv/Scripts/python.exe tools/fetch-pack-sources.py           # into packs/
    app/.venv/Scripts/python.exe tools/fetch-pack-sources.py --dir D:/work
"""

from __future__ import annotations

import argparse
import hashlib
import io
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
URL = ("https://github.com/ModdySwag/hermes-chirp/releases/download/"
       "packs-src-v2/chirp-packs-src-v2.zip")
SHA256 = "2eacc3ff0496a0d40569a0b4d9d3b59c45bbdb1d0e33fe71ae203e82981bd125"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default=str(ROOT / "packs"),
                        help="destination for the <pack>/<cue>.wav folders")
    parser.add_argument("--url", default=URL)
    parser.add_argument("--sha256", default=SHA256)
    args = parser.parse_args()

    print(f"downloading {args.url}")
    with urllib.request.urlopen(args.url, timeout=120) as response:
        blob = response.read()
    digest = hashlib.sha256(blob).hexdigest()
    if args.sha256 and digest != args.sha256:
        print(f"sha256 mismatch: {digest}")
        return 2
    target = Path(args.dir)
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        names = [name for name in archive.namelist() if name.endswith(".wav")]
        for name in names:
            archive.extract(name, target)
    print(f"extracted {len(names)} cues into {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
