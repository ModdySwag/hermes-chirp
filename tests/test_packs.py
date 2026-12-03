"""Tests for the pack library (fetch → verify → safe extract → install). Stdlib only."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "app"
for _entry in (str(REPO_ROOT), str(APP_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import chirp  # noqa: E402
import chirp_packs  # noqa: E402


def _wav_bytes(frames: bytes = b"\x00\x01" * 64, rate: int = 44100) -> bytes:
    import io

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(frames)
    return buffer.getvalue()


class PackLibraryTests(unittest.TestCase):
    # ------------------------------------------------------------------ fixtures

    def _site(self, pack_id: str = "demo-pack", tamper_sha: bool = False,
              extra_members: dict[str, bytes] | None = None) -> tuple[Path, dict]:
        """A temp 'web root' with one zipped pack and a valid index; returns (root, index)."""
        tmp = tempfile.TemporaryDirectory(prefix="chirp-packs-test-")
        self.addCleanup(tmp.cleanup)
        site = Path(tmp.name)
        zip_path = site / f"{pack_id}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(f"{pack_id}/pack.json",
                             json.dumps({"title": "Demo Pack", "description": "test", "tags": ["demo"]}))
            archive.writestr(f"{pack_id}/boot.wav", _wav_bytes())
            archive.writestr(f"{pack_id}/prompt.wav", _wav_bytes())
            for name, payload in (extra_members or {}).items():
                archive.writestr(name, payload)
        data = zip_path.read_bytes()
        index = {
            "schema": 1,
            "base_url": site.as_uri() + "/",
            "packs": [{
                "id": pack_id,
                "title": "Demo Pack",
                "description": "test",
                "tags": ["demo"],
                "zip": zip_path.name,
                "bytes": len(data),
                "sha256": ("0" * 64) if tamper_sha else hashlib.sha256(data).hexdigest(),
            }],
        }
        (site / "packs.json").write_text(json.dumps(index), encoding="utf-8")
        return site, index

    # -------------------------------------------------------------------- index

    def test_fetch_index_reads_a_file_url_and_normalises_fields(self) -> None:
        site, _index = self._site()
        index = chirp_packs.fetch_index((site / "packs.json").as_uri())

        self.assertEqual(index["schema"], 1)
        self.assertEqual(len(index["packs"]), 1)
        entry = index["packs"][0]
        self.assertEqual(entry["id"], "demo-pack")
        self.assertEqual(entry["zip"], "demo-pack.zip")
        self.assertTrue(entry["sha256"])

    def test_validate_index_rejects_wrong_schema_and_empty_packs(self) -> None:
        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.validate_index({"schema": 99, "base_url": "https://x/", "packs": []})
        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.validate_index({"schema": 1, "base_url": "https://x/", "packs": []})
        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.validate_index({"schema": 1, "packs": [{"id": "a"}]})

    def test_validate_index_drops_duplicate_ids(self) -> None:
        index = chirp_packs.validate_index({
            "schema": 1, "base_url": "https://x/",
            "packs": [{"id": "a", "sha256": "x"}, {"id": "a", "sha256": "y"},
                      {"id": "b", "sha256": "z"}],
        })
        self.assertEqual([entry["id"] for entry in index["packs"]], ["a", "b"])

    # ----------------------------------------------------------------- install

    def test_install_downloads_verifies_and_unpacks(self) -> None:
        site, index = self._site()
        target_root = site / "installed"

        target = chirp_packs.install(index["packs"][0], index["base_url"], target_root)

        self.assertEqual(target, target_root / "demo-pack")
        self.assertTrue((target / "boot.wav").is_file())
        self.assertTrue((target / "pack.json").is_file())
        self.assertEqual(chirp_packs.installed_ids(target_root), {"demo-pack"})
        self.assertEqual(chirp_packs.read_pack_meta(target)["title"], "Demo Pack")

    def test_install_rejects_a_bad_sha_and_leaves_nothing_behind(self) -> None:
        site, index = self._site(tamper_sha=True)
        target_root = site / "installed"

        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.install(index["packs"][0], index["base_url"], target_root)
        self.assertFalse((target_root / "demo-pack").exists())

    def test_install_refuses_to_overwrite_without_replace(self) -> None:
        site, index = self._site()
        target_root = site / "installed"
        chirp_packs.install(index["packs"][0], index["base_url"], target_root)

        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.install(index["packs"][0], index["base_url"], target_root)
        replaced = chirp_packs.install(index["packs"][0], index["base_url"], target_root, replace=True)
        self.assertTrue((replaced / "boot.wav").is_file())

    # ------------------------------------------------------------------- safety

    def test_zip_traversal_members_are_rejected(self) -> None:
        site, index = self._site(extra_members={"../evil.wav": b"nope"})
        target_root = site / "installed"

        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.install(index["packs"][0], index["base_url"], target_root)
        self.assertFalse((site / "evil.wav").exists())
        self.assertFalse((target_root / "demo-pack").exists())

    def test_members_outside_the_pack_folder_are_rejected(self) -> None:
        site, index = self._site(extra_members={"other/boot.wav": b"nope"})
        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.install(index["packs"][0], index["base_url"], site / "installed")

    def test_absolute_path_members_are_rejected(self) -> None:
        site, index = self._site(extra_members={"/abs.wav": b"nope"})
        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.install(index["packs"][0], index["base_url"], site / "installed")

    def test_archive_without_wavs_is_rejected(self) -> None:
        site = Path(tempfile.mkdtemp(prefix="chirp-packs-test-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(site, ignore_errors=True))
        zip_path = site / "empty.zip"
        with zipfile.ZipFile(zip_path, "w") as archive:
            archive.writestr("empty/pack.json", "{}")
        data = zip_path.read_bytes()
        index = {"schema": 1, "base_url": site.as_uri() + "/",
                 "packs": [{"id": "empty", "zip": zip_path.name, "bytes": len(data),
                            "sha256": hashlib.sha256(data).hexdigest()}]}
        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.install(index["packs"][0], index["base_url"], site / "installed")

    def test_zip_expansion_bomb_is_rejected(self) -> None:
        site, index = self._site(extra_members={"demo-pack/big.wav": b"x" * 4096})
        with mock.patch.object(chirp_packs, "MAX_UNCOMPRESSED_BYTES", 1024):
            with self.assertRaises(chirp_packs.PackError):
                chirp_packs.install(index["packs"][0], index["base_url"], site / "installed")

    def test_index_drops_path_like_ids_and_zip_names(self) -> None:
        data = {"schema": 1, "base_url": "file:///tmp/", "packs": [
            {"id": "../evil", "zip": "evil.zip", "sha256": "0" * 64},
            {"id": "ok", "zip": "../../evil.zip", "sha256": "0" * 64},
        ]}
        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.validate_index(data)

    def test_index_rejects_a_non_http_base_url(self) -> None:
        data = {"schema": 1, "base_url": "ftp://example.invalid/packs/",
                "packs": [{"id": "ok", "zip": "ok.zip", "bytes": 1, "sha256": "0" * 64}]}
        with self.assertRaises(chirp_packs.PackError):
            chirp_packs.validate_index(data)

    # -------------------------------------------------------------- engine side

    def test_list_packs_merges_user_packs_and_the_shipped_default(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="chirp-home-test-")
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        user_pack = home / "chirp-packs" / "custom-pack"
        user_pack.mkdir(parents=True)
        (user_pack / "boot.wav").write_bytes(_wav_bytes())
        (home / "chirp-packs" / "not-a-pack").mkdir()  # no WAVs → ignored

        with mock.patch.dict(os.environ, {"HERMES_HOME": str(home)}):
            names = chirp.list_packs()

        self.assertIn("custom-pack", names)
        self.assertIn("default", names)
        self.assertNotIn("not-a-pack", names)

    def test_engine_prefers_the_user_packs_root(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="chirp-home-test-")
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        pack = home / "chirp-packs" / "default"
        pack.mkdir(parents=True)
        (pack / "boot.wav").write_bytes(_wav_bytes())

        with mock.patch.dict(os.environ, {"HERMES_HOME": str(home)}):
            engine = chirp.Chirp(type("Ctx", (), {"get_config": lambda self, key, default=None: default})())
            self.assertEqual(engine._pack_dir(), pack)

    def test_human_size(self) -> None:
        self.assertEqual(chirp_packs.human_size(512), "512 B")
        self.assertEqual(chirp_packs.human_size(2048), "2.0 KB")
        self.assertEqual(chirp_packs.human_size(3 * 1024 * 1024), "3.0 MB")


if __name__ == "__main__":
    unittest.main()
