"""Pack library: read the remote index, download zips, verify, then install safely.

Kept free of Tkinter so the whole download/verify/extract path is testable offline.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

#: Where the published index lives once the owner uploads packs to a GitHub release.
DEFAULT_INDEX_URL = ("https://github.com/ModdySwag/hermes-chirp/releases/download/"
                     "packs-v1/packs.json")

#: Sanity ceiling for a single pack zip (the biggest shipped pack is ~1.8 MB).
MAX_PACK_BYTES = 64 * 1024 * 1024
#: Caps on what a zip may expand to, so a hostile archive cannot fill the disk.
MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_MEMBERS = 512
#: The index is a few KB; anything larger is hostile or broken.
MAX_INDEX_BYTES = 2 * 1024 * 1024
#: One download may not drip forever (per-socket timeouts do not bound the total).
MAX_DOWNLOAD_SECONDS = 180.0

#: Pack ids and zip names are plain file/folder names, never paths.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_CHUNK = 64 * 1024


def _check_local_url(url: str) -> None:
    """file:// is for local paths only.

    ``file://host/share`` and ``file:////host/share`` become UNC paths on
    Windows, so opening one makes the logged-in user's machine authenticate to
    an attacker-chosen SMB host (NetNTLMv2 leak). Only http(s) and local file
    paths are allowed.
    """
    parts = urllib.parse.urlsplit(str(url))
    if parts.scheme.lower() != "file":
        return
    if parts.netloc not in ("", "localhost") or parts.path.startswith("//"):
        raise PackError("file:// indexes and packs must be local — network shares are refused")


class PackError(Exception):
    """Anything that makes a pack unusable: bad index, hash mismatch, unsafe zip."""


def fetch_index(url: str, timeout: float = 15.0) -> dict:
    """Fetch and validate packs.json. Accepts http(s):// and local file:// URLs."""
    if not str(url).lower().startswith(("http://", "https://", "file://")):
        raise PackError(f"unsupported library URL: {url}")
    _check_local_url(str(url))
    try:
        with urllib.request.urlopen(str(url), timeout=timeout) as response:
            declared = (response.headers.get("Content-Length") or "").strip()
            if declared.isdigit() and int(declared) > MAX_INDEX_BYTES:
                raise PackError("pack library is too large")
            raw = response.read(MAX_INDEX_BYTES + 1)
            if len(raw) > MAX_INDEX_BYTES:
                raise PackError("pack library is too large")
    except PackError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise PackError(f"could not read the pack library: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackError(f"pack library is not valid JSON: {exc}") from exc
    return validate_index(data)


def validate_index(data) -> dict:
    """Check shape and normalise one index into {schema, base_url, packs: [...]}."""
    if not isinstance(data, dict):
        raise PackError("pack library must be a JSON object")
    if int(data.get("schema", 0) or 0) != 1:
        raise PackError(f"unsupported pack library schema: {data.get('schema')!r}")
    base_url = str(data.get("base_url") or "").strip()
    if not base_url:
        raise PackError("pack library has no base_url")
    if not base_url.lower().startswith(("http://", "https://", "file://")):
        raise PackError(f"unsupported library base_url: {base_url}")
    _check_local_url(base_url)
    packs = data.get("packs")
    if not isinstance(packs, list):
        raise PackError("pack library has no packs list")
    entries = []
    seen = set()
    for raw in packs:
        if not isinstance(raw, dict):
            continue
        pack_id = str(raw.get("id") or "").strip()
        if not _NAME_RE.match(pack_id) or pack_id in seen:
            continue
        seen.add(pack_id)
        try:
            size = int(raw.get("bytes") or 0)
        except (TypeError, ValueError):
            size = 0
        sha = str(raw.get("sha256") or "").strip().lower()
        zip_name = str(raw.get("zip") or f"{pack_id}.zip").strip()
        if not _NAME_RE.match(zip_name) or not zip_name.lower().endswith(".zip"):
            continue
        tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
        entries.append({
            "id": pack_id,
            "title": str(raw.get("title") or pack_id.replace("-", " ").title()),
            "description": str(raw.get("description") or ""),
            "tags": [str(tag) for tag in tags],
            "zip": zip_name,
            "bytes": max(0, size),
            "sha256": sha,
        })
    if not entries:
        raise PackError("pack library lists no usable packs")
    return {"schema": 1, "base_url": base_url.rstrip("/") + "/", "packs": entries}


def pack_url(base_url: str, entry: dict) -> str:
    return str(base_url).rstrip("/") + "/" + str(entry["zip"]).lstrip("/")


def download(entry: dict, base_url: str, dest: Path, progress=None,
             timeout: float = 30.0) -> Path:
    """Download one pack zip, checking size and sha256 as it lands."""
    url = pack_url(base_url, entry)
    if not url.lower().startswith(("http://", "https://", "file://")):
        raise PackError(f"unsupported pack URL: {url}")
    _check_local_url(url)
    expected_bytes = int(entry.get("bytes") or 0)
    if expected_bytes > MAX_PACK_BYTES:
        raise PackError(f"pack declares an implausible size ({expected_bytes} bytes)")
    digest = hashlib.sha256()
    written = 0
    deadline = time.monotonic() + MAX_DOWNLOAD_SECONDS
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response, open(dest, "wb") as handle:
            while True:
                if time.monotonic() > deadline:
                    raise PackError("pack download took too long")
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_PACK_BYTES:
                    raise PackError("pack download exceeded the size limit")
                digest.update(chunk)
                handle.write(chunk)
                if progress:
                    progress(written, expected_bytes)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        dest.unlink(missing_ok=True)
        raise PackError(f"download failed: {exc}") from exc
    if expected_bytes and written != expected_bytes:
        dest.unlink(missing_ok=True)
        raise PackError(f"size mismatch: expected {expected_bytes}, got {written}")
    expected_sha = str(entry.get("sha256") or "").lower()
    if not expected_sha:
        dest.unlink(missing_ok=True)
        raise PackError("index entry has no sha256; refusing an unverifiable pack")
    if digest.hexdigest() != expected_sha:
        dest.unlink(missing_ok=True)
        raise PackError("sha256 mismatch; the download was corrupted or tampered with")
    return dest


def _member_target(root: Path, member: str, pack_id: str) -> Path:
    """Resolve one zip member under root/pack_id, rejecting anything that escapes it."""
    name = member.replace("\\", "/")
    if name.startswith("/") or ":" in name.split("/")[0]:
        raise PackError(f"zip member has an absolute path: {member}")
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise PackError(f"zip member escapes the pack folder: {member}")
    if not parts or parts[0] != pack_id:
        raise PackError(f"zip member outside '{pack_id}/': {member}")
    target = root.joinpath(*parts)
    resolved = target.resolve()
    if root.resolve() != resolved and root.resolve() not in resolved.parents:
        raise PackError(f"zip member escapes the staging folder: {member}")
    return target


def extract(zip_path: Path, staging: Path, entry: dict) -> Path:
    """Extract a pack zip into staging/<id>, refusing traversal, bombs and junk archives."""
    pack_id = str(entry["id"])
    try:
        with zipfile.ZipFile(zip_path) as archive:
            # Caps first: testzip() decompresses everything, so a 600 MB bomb
            # tucked into a 0.6 MB zip must be refused before it runs.
            members = [info for info in archive.infolist() if not info.is_dir()]
            if len(members) > MAX_MEMBERS:
                raise PackError(f"zip has too many members ({len(members)} > {MAX_MEMBERS})")
            total = sum(max(0, info.file_size) for info in members)
            if total > MAX_UNCOMPRESSED_BYTES:
                raise PackError(f"zip expands to too much data ({total} bytes)")
            for info in members:
                if info.file_size > MAX_MEMBER_BYTES:
                    raise PackError(f"zip member is too large: {info.filename}")
            bad = archive.testzip()
            if bad:
                raise PackError(f"zip is corrupt at member {bad}")
            for info in members:
                target = _member_target(staging, info.filename, pack_id)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, open(target, "wb") as sink:
                    shutil.copyfileobj(source, sink)
    except zipfile.BadZipFile as exc:
        raise PackError(f"not a zip file: {exc}") from exc
    root = staging / pack_id
    wavs = list(root.glob("*.wav"))
    if not wavs:
        raise PackError(f"pack '{pack_id}' contains no WAV files")
    return root


def install(entry: dict, base_url: str, packs_root: Path, progress=None,
            replace: bool = False) -> Path:
    """Download, verify and install one pack under packs_root/<id>; returns its folder."""
    packs_root = Path(packs_root)
    pack_id = str(entry["id"])
    if not _NAME_RE.match(pack_id) or pack_id.casefold() == "default":
        raise PackError(f"bad pack id: {pack_id!r}")
    target = packs_root / pack_id
    if target.exists() and not replace:
        raise PackError(f"pack '{pack_id}' is already installed")
    packs_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="chirp-pack-") as tmp:
        tmp_path = Path(tmp)
        zip_path = download(entry, base_url, tmp_path / f"{pack_id}.zip", progress=progress)
        extracted = extract(zip_path, tmp_path / "unpacked", entry)
        backup = None
        if target.exists():
            backup = packs_root / f".{pack_id}.old-{os.getpid()}-{int(time.time() * 1000)}"
            try:
                os.replace(target, backup)
            except OSError:
                backup = None
        try:
            shutil.move(str(extracted), str(target))
        except Exception:
            if backup is not None and backup.exists() and not target.exists():
                os.replace(backup, target)
            raise
        if backup is not None and backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
    return target


def installed_ids(packs_root: Path) -> set[str]:
    """Pack folders currently present in a packs root."""
    root = Path(packs_root)
    if not root.is_dir():
        return set()
    return {path.name for path in root.iterdir()
            if path.is_dir() and not path.name.startswith("_") and any(path.glob("*.wav"))}


def read_pack_meta(folder: Path) -> dict:
    """pack.json beside a pack's WAVs, when present."""
    meta_path = Path(folder) / "pack.json"
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def human_size(num_bytes: int) -> str:
    size = float(num_bytes or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} GB" if size else "0 B"
