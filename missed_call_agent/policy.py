"""Business policy: opening hours, reminder timing and the message templates.

Everything a clinic, salon or tradesperson would want to change lives here, so
they can reword the messages without touching the engine.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta


DEFAULT_TEMPLATES = {
    "missed_call": (
        "Hi {first_name}, sorry we missed your call to {business}. "
        "Reply 1 and we'll call you back, 2 to book an appointment, "
        "or 3 to stop these messages."
    ),
    "missed_call_with_booking": (
        "Hi {first_name}, sorry we missed your call to {business}. "
        "You're still booked in for {service} on {when}. "
        "Reply YES to confirm, 2 to move it, 3 to cancel."
    ),
    "confirm_request": (
        "Hi {first_name}, a reminder about your {service} at {business} "
        "on {when}. Reply YES to confirm, 2 to move it, 3 to cancel."
    ),
    "confirm_ack": (
        "Thanks {first_name}, you're confirmed for {service} on {when}. "
        "See you then."
    ),
    "reschedule_offer": (
        "No problem {first_name}. I have these slots open: {slots}. "
        "Reply with the number you want."
    ),
    "reschedule_ack": (
        "Done - you're moved to {when}. Reply 2 to change it again."
    ),
    "cancel_ack": (
        "Cancelled, {first_name}. Thanks for letting us know."
    ),
    "recovery_offer": (
        "Hi {first_name}, we still have openings this week at {business}. "
        "Want one? Reply YES and we'll book you in, or STOP to opt out."
    ),
    "followup_nudge": (
        "Hi {first_name}, just checking in about your {service} on {when}. "
        "Reply YES to keep it, 2 to move it, 3 to cancel."
    ),
    "owner_handoff": (
        "Hi {first_name}, one of the team will call you back shortly about "
        "your message."
    ),
    "opt_out_ack": (
        "You won't get any more automated messages from {business}. "
        "Call us any time."
    ),
    "after_hours_ack": (
        "Thanks {first_name} - we're closed right now but we've got your "
        "message and will pick it up when we open at {open_time}."
    ),
    "voice_script": (
        "Hello, this is {business} calling about your appointment. "
        "We have not been able to reach you by message. "
        "If you would still like {service} on {when}, call us back on this number "
        "and we will keep the slot for you. Thank you."
    ),
    "voice_script_open": (
        "Hello, this is {business}. We missed your call and could not reach you by "
        "message. Call us back on this number and we will help you book. Thank you."
    ),
}


@dataclass
class Policy:
    business_name: str = "Riverside Dental"
    timezone_label: str = "Asia/Kolkata"
    reminder_lead_hours: int = 24
    followup_delay_hours: int = 3
    max_followups: int = 2
    slot_minutes: int = 45
    slots_to_offer: int = 3
    open_hour: int = 10
    close_hour: int = 18
    quiet_hours: tuple[int, int] = (20, 8)
    # WhatsApp only allows free text inside 24 hours of the customer's last
    # message. Outside it the agent falls back to SMS rather than fail at runtime.
    whatsapp_window_hours: int = 24
    # A voice call after the last nudge, for the customer who ignores the texts.
    voice_escalation: bool = True
    voice_max_seconds: int = 45
    templates: dict = field(default_factory=lambda: dict(DEFAULT_TEMPLATES))

    # ---- message rendering -------------------------------------------------
    def render(self, template_key: str, **kwargs) -> str:
        template = self.templates[template_key]
        kwargs.setdefault("business", self.business_name)
        return template.format(**kwargs)

    # ---- timing helpers ----------------------------------------------------
    def in_quiet_hours(self, moment: datetime) -> bool:
        start, end = self.quiet_hours
        if start == end:
            return False
        if start < end:
            return start <= moment.hour < end
        return moment.hour >= start or moment.hour < end

    def next_sendable(self, moment: datetime) -> datetime:
        """Push a send time out of quiet hours (overnight only)."""
        if not self.in_quiet_hours(moment):
            return moment
        _, end = self.quiet_hours
        if moment.hour >= self.quiet_hours[0]:
            return moment.replace(hour=end, minute=0, second=0) + timedelta(days=1)
        return moment.replace(hour=end, minute=0, second=0)

    def format_when(self, moment: datetime) -> str:
        return moment.strftime("%a %d %b, %I:%M %p").replace(" 0", " ")

    def slots_on(self, day: date, taken: set[datetime]) -> list[datetime]:
        """Free appointment slots on one day, walking the opening hours."""
        slots: list[datetime] = []
        cursor = datetime(day.year, day.month, day.day, self.open_hour, 0)
        close = cursor.replace(hour=self.close_hour)
        while cursor + timedelta(minutes=self.slot_minutes) <= close:
            if cursor not in taken:
                slots.append(cursor)
            cursor += timedelta(minutes=self.slot_minutes)
        return slots
