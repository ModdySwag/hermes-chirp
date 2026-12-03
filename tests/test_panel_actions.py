"""Destructive panel actions must be undoable and layer-aware.

Covers the paths the smoke scripts skip: deleting/restoring a profile, deleting a
custom WAV into `<plugin>/trash` and undoing it, installing a WAV into the pack's
custom folder, duplicating a profile, and hiding tabs.

Everything runs offscreen against a scratch settings file, a scratch HERMES_HOME
with a temporary pack, and a scratch plugin dir (so the real `sounds/default` and
the real plugin `trash/` are never touched).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

import chirp_settings as cs  # noqa: E402

try:
    import tkinter as tk
except Exception:  # pragma: no cover - no tkinter
    tk = None


def _tcl_available() -> bool:
    if tk is None:
        return False
    try:
        root = tk.Tk()
        root.destroy()
        return True
    except Exception:
        return False


TCL = _tcl_available()


def write_wav(path: Path) -> Path:
    """A tiny valid RIFF/WAVE fixture."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(44100)
        writer.writeframes(b"\x00\x01" * 64)
    return path


@unittest.skipUnless(TCL, "Tk display not available")
class PanelActionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base_dir = Path(self.temp.name)
        self.home = self.base_dir / "home"
        self.pack = self.home / "chirp-packs" / "testpack"
        # A real pack (all cues) so the panel's duration/row build is realistic.
        shutil.copytree(ROOT / "sounds" / "default", self.pack)
        self.plugin = self.base_dir / "plugin"
        self.plugin.mkdir()
        self.path = self.base_dir / "settings.json"
        self.write_settings(active_profile="night")
        self._old_env = {key: os.environ.get(key) for key in ("HERMES_HOME", "CHIRP_SETTINGS")}
        os.environ["HERMES_HOME"] = str(self.home)
        os.environ["CHIRP_SETTINGS"] = str(self.path)
        import chirp_panel
        self.chirp_panel = chirp_panel
        self._plugin_patch = mock.patch.object(chirp_panel, "PLUGIN_DIR", self.plugin)
        self._plugin_patch.start()
        self.roots: list = []

    def tearDown(self) -> None:
        for root in self.roots:
            try:
                root.destroy()
            except Exception:
                pass
        self._plugin_patch.stop()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    # ------------------------------------------------------------------ helpers

    def profile(self, **values) -> dict:
        profile = {"volume": 0.25, "tool_sounds": False}
        profile.update(values)
        return profile

    def write_settings(self, **overrides) -> None:
        data = cs.load(self.path)
        data.update({
            "enabled": True, "volume": 0.6, "min_gap_ms": 90,
            "surfaces": ["cli", "tui", "desktop"], "pack": "testpack",
            "active_profile": "default",
            "quiet_hours": {"from": "", "to": ""},
            "profiles": {"night": self.profile()},
            "assign": {},
        })
        data.update(overrides)
        cs.save(self.path, data)

    def new_panel(self):
        root = tk.Tk()
        root.withdraw()
        panel = self.chirp_panel.Panel(root)
        panel.engine.play = lambda *args, **kwargs: True
        self.roots.append(root)
        return panel

    def disk(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def custom_file(self, name: str = "night_extra.wav") -> Path:
        return write_wav(self.pack / "custom" / name)

    def select_file(self, panel, name: str) -> None:
        names = list(panel.lst_files.get(0, "end"))
        panel.lst_files.selection_clear(0, "end")
        panel.lst_files.selection_set(names.index(name))

    def select_profile(self, panel, name: str) -> None:
        names = list(panel.lst_profiles.get(0, "end"))
        if name not in names:
            panel.lst_profiles.insert("end", name)
            names = list(panel.lst_profiles.get(0, "end"))
        panel.lst_profiles.selection_clear(0, "end")
        panel.lst_profiles.selection_set(names.index(name))

    # -------------------------------------------------------------------- tests

    def test_delete_profile_then_undo_restores_values(self):
        panel = self.new_panel()
        self.assertEqual(panel.settings["profiles"]["night"]["volume"], 0.25)
        panel.v_profile.set("night")
        with mock.patch.object(self.chirp_panel.messagebox, "askyesno", return_value=True):
            panel._delete_profile()
        panel._flush_save()

        data = self.disk()
        self.assertNotIn("night", data["profiles"])
        self.assertEqual(data["active_profile"], "default")
        self.assertEqual(panel._undo["kind"], "profile")
        self.assertTrue(panel.btn_undo.winfo_manager())  # undo affordance is visible

        panel._undo_last()

        restored = self.disk()["profiles"]["night"]
        self.assertEqual(restored["volume"], 0.25)
        self.assertIs(restored["tool_sounds"], False)
        self.assertIsNone(panel._undo)
        self.assertIsNone(panel._undo_timer)
        self.assertEqual(panel.btn_undo.winfo_manager(), "")  # affordance cleared

    def test_delete_profile_refused_by_dialog_changes_nothing(self):
        panel = self.new_panel()
        panel.v_profile.set("night")
        with mock.patch.object(self.chirp_panel.messagebox, "askyesno", return_value=False):
            panel._delete_profile()
        self.assertIn("night", self.disk()["profiles"])
        self.assertIsNone(panel._undo)

    def test_delete_custom_file_moves_to_trash_and_undo_restores(self):
        self.custom_file()
        self.write_settings(active_profile="default",
                            assign={"boot": "custom/night_extra.wav",
                                    "done": "night_extra.wav",
                                    "keepme": "custom/other.wav"})
        panel = self.new_panel()
        self.select_file(panel, "night_extra.wav")

        with mock.patch.object(self.chirp_panel.messagebox, "askyesno", return_value=True):
            panel._delete_file()
        panel._flush_save()

        self.assertFalse((self.pack / "custom" / "night_extra.wav").exists())
        trashed = list((self.plugin / "trash").glob("*_night_extra.wav"))
        self.assertEqual(len(trashed), 1)
        assign = self.disk()["assign"]
        self.assertNotIn("boot", assign)
        self.assertNotIn("done", assign)
        self.assertEqual(assign["keepme"], "custom/other.wav")
        self.assertEqual(panel._undo["kind"], "sound")

        panel._undo_last()
        panel._flush_save()

        self.assertTrue((self.pack / "custom" / "night_extra.wav").is_file())
        assign = self.disk()["assign"]
        self.assertEqual(assign["boot"], "custom/night_extra.wav")
        self.assertEqual(assign["done"], "night_extra.wav")
        self.assertIsNone(panel._undo)

    def test_install_wav_copies_and_assigns(self):
        self.write_settings(active_profile="default")
        source = write_wav(self.base_dir / "incoming" / "whoosh.wav")
        panel = self.new_panel()

        target = panel._install_wav(source, sound="boot")

        self.assertIsNotNone(target)
        self.assertEqual(target, self.pack / "custom" / "boot_whoosh.wav")
        self.assertTrue(target.is_file())
        self.assertEqual(panel.settings["assign"]["boot"], "custom/boot_whoosh.wav")
        self.assertEqual(self.disk()["assign"]["boot"], "custom/boot_whoosh.wav")

        second = panel._install_wav(source, sound="boot")
        self.assertEqual(second.name, "boot_whoosh-1.wav")
        self.assertTrue(second.is_file())
        self.assertEqual(self.disk()["assign"]["boot"], "custom/boot_whoosh-1.wav")

        library = panel._install_wav(source)
        self.assertEqual(library.name, "whoosh.wav")
        self.assertTrue(library.is_file())

    def test_duplicate_default_profile_is_a_full_independent_snapshot(self):
        self.write_settings(active_profile="default")
        panel = self.new_panel()
        self.select_profile(panel, "default")
        with mock.patch.object(self.chirp_panel, "_ask", return_value="copy"):
            panel._duplicate_profile()
        panel._flush_save()

        copied = self.disk()["profiles"]["copy"]
        self.assertEqual(set(copied), set(cs.PROFILE_KEYS))
        self.assertAlmostEqual(float(copied["volume"]), 0.6, 6)

        # Mutating the copy (nested dicts included) must not touch the base layer.
        panel.settings["profiles"]["copy"]["morph"]["pitch"] = -12
        panel.settings["profiles"]["copy"]["per_sound"].setdefault("boot", {})["enabled"] = False
        self.assertNotEqual(panel.settings["morph"]["pitch"], -12)
        self.assertNotEqual(
            (panel.settings.get("per_sound") or {}).get("boot", {}).get("enabled"), False)

    def test_duplicate_named_profile_is_a_deep_copy(self):
        self.write_settings(
            active_profile="default",
            profiles={"night": self.profile(morph={"pitch": 0, "echo": 0.0})})
        panel = self.new_panel()
        self.select_profile(panel, "night")
        with mock.patch.object(self.chirp_panel, "_ask", return_value="night-copy"):
            panel._duplicate_profile()

        copied = panel.settings["profiles"]["night-copy"]
        self.assertEqual(copied, panel.settings["profiles"]["night"])
        self.assertIsNot(copied, panel.settings["profiles"]["night"])
        copied["morph"]["pitch"] = -5
        self.assertNotEqual(panel.settings["profiles"]["night"]["morph"]["pitch"], -5)

        before = len(panel.settings["profiles"])
        self.select_profile(panel, "night")
        with mock.patch.object(self.chirp_panel, "_ask", return_value="night"):
            panel._duplicate_profile()
        self.assertEqual(len(panel.settings["profiles"]), before)
        self.assertIn("already exists", panel.status.cget("text"))

    def test_save_as_preset_and_day_plan_build_full_profiles(self):
        self.write_settings(active_profile="default")
        panel = self.new_panel()
        panel.settings["volume"] = 0.42
        with mock.patch.object(self.chirp_panel, "_ask", return_value="custom-focus"):
            panel._save_as()
        panel._flush_save()
        saved = self.disk()["profiles"]["custom-focus"]
        self.assertEqual(set(saved), set(cs.PROFILE_KEYS))
        self.assertAlmostEqual(float(saved["volume"]), 0.42, 6)
        self.assertEqual(self.disk()["active_profile"], "custom-focus")

        panel.v_preset_name.set("focus")
        panel._install_profile_preset()
        panel._install_day_plan()
        panel._flush_save()
        data = self.disk()
        self.assertIn("focus", data["profiles"])
        self.assertEqual(len(data["auto_profiles"]), 4)
        for rule in data["auto_profiles"]:
            self.assertIn(rule["profile"], data["profiles"])

    def test_auto_profile_rule_add_edit_remove(self):
        panel = self.new_panel()
        panel._add_auto_rule()
        panel._flush_save()
        self.assertEqual(len(self.disk()["auto_profiles"]), 1)

        rule = panel.settings["auto_profiles"][0]
        var = tk.StringVar(master=panel.root, value="21:30")
        panel._auto_rule_changed(rule, "from", var)
        panel._flush_save()
        self.assertEqual(self.disk()["auto_profiles"][0]["from"], "21:30")

        panel._remove_auto_rule(rule)
        panel._flush_save()
        self.assertEqual(self.disk()["auto_profiles"], [])

    def test_library_add_audition_assign_and_clear(self):
        self.write_settings(active_profile="default")
        source = write_wav(self.base_dir / "incoming" / "whoosh.wav")
        panel = self.new_panel()
        with mock.patch.object(self.chirp_panel.filedialog, "askopenfilename",
                               return_value=str(source)):
            panel._add_wav()
        self.assertTrue((self.pack / "custom" / "whoosh.wav").is_file())
        self.assertIn("added whoosh.wav", panel.status.cget("text"))

        self.select_file(panel, "whoosh.wav")
        played = []
        panel.engine.play = lambda name, **kwargs: played.append(name) or True
        panel._audition_file()
        self.assertEqual(played, ["__audition__"])
        panel._flush_save()
        self.assertNotIn("__audition__", self.disk()["assign"])

        panel.v_assign_sound.set("boot")
        panel.v_assign_file.set("whoosh.wav")
        panel._assign()
        panel._flush_save()
        self.assertEqual(self.disk()["assign"]["boot"], "whoosh.wav")

        panel._clear_assign()
        panel._flush_save()
        self.assertNotIn("boot", self.disk()["assign"])

    def test_export_then_import_round_trip(self):
        self.write_settings(active_profile="default")
        panel = self.new_panel()
        panel.settings["volume"] = 0.33
        panel._flush_save()
        panel._apply_to_ui()
        target = self.base_dir / "export.json"
        with mock.patch.object(self.chirp_panel.filedialog, "asksaveasfilename",
                               return_value=str(target)):
            panel._export()
        self.assertIn("chirp-export", json.loads(target.read_text(encoding="utf-8")))

        panel.settings["volume"] = 0.9
        with mock.patch.object(self.chirp_panel.filedialog, "askopenfilename",
                               return_value=str(target)):
            panel._import()
        self.assertAlmostEqual(float(panel.settings["volume"]), 0.33, 6)
        self.assertIn("imported", panel.status.cget("text"))

    def test_delete_file_cancel_and_missing_source(self):
        self.write_settings(active_profile="default")
        custom = self.custom_file()
        panel = self.new_panel()
        panel._delete_file()  # no selection
        self.assertTrue(custom.is_file())

        self.select_file(panel, "night_extra.wav")
        with mock.patch.object(self.chirp_panel.messagebox, "askyesno", return_value=False):
            panel._delete_file()
        self.assertTrue(custom.is_file())

        custom.unlink()
        with mock.patch.object(self.chirp_panel.messagebox, "askyesno", return_value=True):
            panel._delete_file()
        self.assertIn("delete failed", panel.status.cget("text"))
        self.assertIsNone(panel._undo)

    def test_undo_sound_failure_reports_and_clears(self):
        panel = self.new_panel()
        panel._undo_last()  # nothing pending: no-op
        panel._undo = {"kind": "sound", "name": "gone.wav",
                       "trashed": str(self.base_dir / "missing"),
                       "custom_dir": str(self.pack / "custom"),
                       "assign": {"boot": "custom/gone.wav"}}
        panel._undo_last()
        self.assertIn("undo failed", panel.status.cget("text"))
        self.assertIsNone(panel._undo)

    def test_duplicate_requires_selection_and_a_name(self):
        panel = self.new_panel()
        panel._duplicate_profile()
        self.assertIn("select a profile first", panel.status.cget("text"))
        self.select_profile(panel, "night")
        with mock.patch.object(self.chirp_panel, "_ask", return_value="   "):
            panel._duplicate_profile()
        self.assertEqual(list(panel.settings["profiles"]), ["night"])

    def test_install_wav_copy_failure_reports(self):
        panel = self.new_panel()
        with mock.patch.object(self.chirp_panel.shutil, "copy2",
                               side_effect=OSError("disk full")):
            self.assertIsNone(panel._install_wav(self.base_dir / "x.wav"))
        self.assertIn("copy failed", panel.status.cget("text"))

    def test_toggle_tab_hidden_persists_and_refuses_to_hide_everything(self):
        panel = self.new_panel()
        help_index = len(panel._tab_meta) - 1
        help_frame, help_title = panel._tab_meta[help_index]
        self.assertEqual(help_title, "Help")

        panel._toggle_tab_hidden(help_index)
        panel._flush_save()

        self.assertIn(help_title, self.disk()["hidden_tabs"])
        self.assertEqual(panel.tabs.tab(help_frame, "state"), "hidden")

        panel._toggle_tab_hidden(help_index)
        panel._flush_save()
        self.assertNotIn(help_title, self.disk()["hidden_tabs"])
        self.assertEqual(panel.tabs.tab(help_frame, "state"), "normal")

        for index in range(len(panel._tab_meta) - 1):
            panel._toggle_tab_hidden(index)
        self.assertEqual(len(panel.settings["hidden_tabs"]), len(panel._tab_meta) - 1)

        panel._toggle_tab_hidden(help_index)  # would hide everything: refused
        self.assertEqual(len(panel.settings["hidden_tabs"]), len(panel._tab_meta) - 1)
        self.assertIn("keep at least one section visible", panel.status.cget("text"))
        self.assertTrue(panel.tab_visible_vars[help_index].get())

    def test_apply_ui_mode_hides_advanced_tabs_in_a_narrow_window(self):
        self.write_settings(active_profile="default", ui_mode="advanced")
        panel = self.new_panel()
        advanced = (1, 3, 4, 5)

        with mock.patch.object(panel.root, "winfo_width", return_value=900):
            panel._apply_ui_mode()
        for index in advanced:
            self.assertEqual(panel.tabs.tab(panel._tab_meta[index][0], "state"), "hidden")
        self.assertEqual(panel.tabs.tab(panel._tab_meta[0][0], "state"), "normal")
        self.assertIn("narrow", panel.lbl_mode_help.cget("text"))

        with mock.patch.object(panel.root, "winfo_width", return_value=1300):
            panel._apply_ui_mode()
        for index in advanced:
            self.assertEqual(panel.tabs.tab(panel._tab_meta[index][0], "state"), "normal")
        self.assertIn("All sections visible", panel.lbl_mode_help.cget("text"))


if __name__ == "__main__":
    unittest.main()
