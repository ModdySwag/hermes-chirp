"""One clock implementation: the engine and every app surface share chirp_time.

The engine used to carry its own auto-profile and quiet-hours matchers next to
app/chirp_settings.py's copies. They now delegate to chirp_time.py at the plugin
root; these tests pin the window maths, the midnight wrap, malformed input and
the delegation itself (with the clock frozen, no sleeping).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(REPO_ROOT), str(REPO_ROOT / "app")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import chirp  # noqa: E402
import chirp_settings as cs  # noqa: E402
import chirp_time  # noqa: E402


class _Frozen(datetime):
    fixed = datetime(2026, 12, 3, 23, 30)

    @classmethod
    def now(cls, tz=None):
        return cls.fixed


def _at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 3, hour, minute)


class TimeWindowTests(unittest.TestCase):
    def test_auto_profile_wraps_midnight(self) -> None:
        settings = {"auto_profiles": [{"from": "22:00", "to": "07:00", "profile": "night"}]}
        self.assertEqual(chirp_time.auto_profile_for(settings, _at(22, 0)), "night")
        self.assertEqual(chirp_time.auto_profile_for(settings, _at(23, 30)), "night")
        self.assertEqual(chirp_time.auto_profile_for(settings, _at(6, 59)), "night")
        self.assertIsNone(chirp_time.auto_profile_for(settings, _at(7, 0)))
        self.assertIsNone(chirp_time.auto_profile_for(settings, _at(12, 0)))

    def test_auto_profile_uses_the_first_matching_rule(self) -> None:
        settings = {"auto_profiles": [
            {"from": "08:00", "to": "18:00", "profile": "work"},
            {"from": "12:00", "to": "13:00", "profile": "lunch"},
        ]}
        self.assertEqual(chirp_time.auto_profile_for(settings, _at(12, 30)), "work")

    def test_bad_rules_are_skipped_not_raised(self) -> None:
        settings = {"auto_profiles": [
            "nonsense",
            {"from": "x", "to": "y", "profile": "p"},
            {"from": "01:00", "to": "02:00", "profile": ""},
            {"from": "00:00", "to": "23:59", "profile": "ok"},
        ]}
        self.assertEqual(chirp_time.auto_profile_for(settings, _at(12)), "ok")
        self.assertIsNone(chirp_time.auto_profile_for({"auto_profiles": ["x"]}, _at(12)))

    def test_quiet_hours_wrap_and_reject_bad_shapes(self) -> None:
        settings = {"quiet_hours": {"from": "23:00", "to": "06:30"}}
        self.assertTrue(chirp_time.in_quiet_hours(settings, _at(23, 30)))
        self.assertTrue(chirp_time.in_quiet_hours(settings, _at(6, 29)))
        self.assertFalse(chirp_time.in_quiet_hours(settings, _at(6, 30)))
        self.assertFalse(chirp_time.in_quiet_hours({}, _at(23, 30)))
        self.assertFalse(chirp_time.in_quiet_hours({"quiet_hours": "bad shape"}, _at(12)))

    def test_settings_module_re_exports_the_same_functions(self) -> None:
        self.assertIs(cs.auto_profile_for, chirp_time.auto_profile_for)
        self.assertIs(cs.in_quiet_hours, chirp_time.in_quiet_hours)

    def test_engine_delegates_and_resolves_the_overlay(self) -> None:
        self.assertIs(chirp.chirp_time, chirp_time)
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            settings.write_text(json.dumps({
                "volume": 0.2,
                "active_profile": "default",
                "profiles": {"night": {"volume": 0.1}},
                "auto_profiles": [{"from": "22:00", "to": "07:00", "profile": "night"}],
                "quiet_hours": {"from": "23:00", "to": "06:30"},
            }), encoding="utf-8")
            old = os.environ.get("CHIRP_SETTINGS")
            os.environ["CHIRP_SETTINGS"] = str(settings)
            try:
                engine = chirp.Chirp(None)
                engine._auto_profile({"auto_profiles": ["nonsense"]})  # must not raise
                for fixed, volume, quiet in ((_Frozen.fixed, 0.1, True), (_at(12, 0), 0.2, False)):
                    with mock.patch.object(chirp_time, "datetime", _Frozen) as frozen:
                        frozen.fixed = fixed
                        engine._effective_at = -10.0
                        self.assertEqual(engine._effective().get("volume"), volume)
                        self.assertEqual(engine._quiet_now(), quiet)
            finally:
                if old is None:
                    os.environ.pop("CHIRP_SETTINGS", None)
                else:
                    os.environ["CHIRP_SETTINGS"] = old


if __name__ == "__main__":
    unittest.main()
