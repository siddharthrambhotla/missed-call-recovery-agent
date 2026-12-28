"""Pick the calendar named in the configuration."""
from __future__ import annotations

from ..config import Config
from .base import CalendarAdapter, CalendarError
from .google import GoogleCalendar
from .local import LocalCalendar


def build_calendar(config: Config, store, slot_minutes: int = 45) -> CalendarAdapter:
    kind = (config.calendar or "local").lower()
    if kind == "google":
        return GoogleCalendar(
            config.google.get("client_id", ""),
            config.google.get("client_secret", ""),
            config.google.get("refresh_token", ""),
            config.google.get("calendar_id", "primary"),
            timezone_offset_minutes=int(config.google.get("utc_offset_minutes", 0) or 0),
        )
    if kind == "local":
        return LocalCalendar(store, slot_minutes=slot_minutes)
    raise CalendarError(f"unknown CALENDAR {kind!r}")
