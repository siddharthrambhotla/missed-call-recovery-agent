"""Calendars.

The agent needs two things from a diary: what is already busy, so it never offers
a slot someone else has taken, and somewhere to put a booking it makes. That is
the whole interface. The local calendar answers from the agent's own tables, and
the Google adapter answers from a real Google Calendar.
"""
from __future__ import annotations

from .base import CalendarAdapter, CalendarError
from .google import GoogleCalendar
from .local import LocalCalendar
from .registry import build_calendar

__all__ = [
    "CalendarAdapter",
    "CalendarError",
    "GoogleCalendar",
    "LocalCalendar",
    "build_calendar",
]
