"""The calendar interface."""
from __future__ import annotations

from datetime import datetime
from typing import Protocol

from ..models import Appointment, Customer


class CalendarError(RuntimeError):
    pass


class CalendarAdapter(Protocol):
    name: str

    def busy_between(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        """Intervals that are already taken, in local time."""

    def create_event(self, appointment: Appointment, customer: Customer) -> str:
        """Write the booking out. Returns an external id, or an empty string."""

    def update_event(self, appointment: Appointment, customer: Customer) -> str:
        """Move an existing booking."""

    def cancel_event(self, appointment: Appointment, customer: Customer) -> None:
        """Remove a cancelled booking."""
