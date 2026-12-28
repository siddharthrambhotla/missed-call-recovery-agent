"""The diary the agent keeps itself, in its own database.

This is the default. It needs no account with anyone, and it is what the demo and
the tests use.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from ..models import Appointment, Customer
from .base import CalendarAdapter


class LocalCalendar(CalendarAdapter):
    name = "local"

    def __init__(self, store, slot_minutes: int = 45) -> None:
        self.store = store
        self.slot_minutes = slot_minutes

    def busy_between(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        return [
            (appointment.starts_at, appointment.starts_at + timedelta(minutes=self.slot_minutes))
            for appointment in self.store.appointments_between(start, end)
        ]

    def create_event(self, appointment: Appointment, customer: Customer) -> str:
        return appointment.external_event_id or ""

    def update_event(self, appointment: Appointment, customer: Customer) -> str:
        return appointment.external_event_id or ""

    def cancel_event(self, appointment: Appointment, customer: Customer) -> None:
        return None
