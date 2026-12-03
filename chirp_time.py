"""Shared clock windows for chirp: auto-profile rules and quiet hours.

Lives at the plugin root so the engine (imported as a package by Hermes or as a
top-level module by the panel/tray) and ``app/chirp_settings.py`` share ONE
implementation instead of two drifting copies.
"""

from __future__ import annotations

from datetime import datetime


def minutes_of(text) -> int | None:
    """'HH:MM' -> minutes since midnight, or None when unparseable."""
    try:
        hour, minute = str(text).split(":")
        return int(hour) * 60 + int(minute)
    except Exception:
        return None


def _inside(start: int, end: int, minutes: int) -> bool:
    if start <= end:
        return start <= minutes < end
    return minutes >= start or minutes < end


def auto_profile_for(settings: dict, when: datetime | None = None) -> str | None:
    """Return the profile name whose window contains *when* (wraps past midnight)."""
    when = when or datetime.now()
    minutes = when.hour * 60 + when.minute
    for rule in settings.get("auto_profiles") or []:
        if not isinstance(rule, dict):
            continue
        start = minutes_of(rule.get("from", ""))
        end = minutes_of(rule.get("to", ""))
        profile = str(rule.get("profile") or "")
        if start is None or end is None or not profile:
            continue
        if _inside(start, end, minutes):
            return profile
    return None


def in_quiet_hours(settings: dict, when: datetime | None = None) -> bool:
    """True when *when* falls inside settings['quiet_hours'] (may wrap midnight)."""
    quiet = settings.get("quiet_hours") or {}
    if not isinstance(quiet, dict):
        return False
    start = minutes_of(quiet.get("from", ""))
    end = minutes_of(quiet.get("to", ""))
    if start is None or end is None:
        return False
    when = when or datetime.now()
    return _inside(start, end, when.hour * 60 + when.minute)
