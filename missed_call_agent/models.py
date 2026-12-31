"""Data types shared by the engine, the store and the adapters."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

ISO_FMT = "%Y-%m-%dT%H:%M:%S"


def to_iso(value: datetime) -> str:
    return value.strftime(ISO_FMT)


def from_iso(value: str) -> datetime:
    return datetime.strptime(value, ISO_FMT)


class Channel(str, Enum):
    SMS = "sms"
    WHATSAPP = "whatsapp"
    VOICE = "voice"


class EventKind(str, Enum):
    MISSED_CALL = "missed_call"
    MESSAGE = "message"
    BOOKING = "booking"


class AppointmentStatus(str, Enum):
    BOOKED = "booked"
    CONFIRMED = "confirmed"
    RESCHEDULED = "rescheduled"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    NO_SHOW = "no_show"


class ConversationState(str, Enum):
    NEW = "new"
    AWAITING_REPLY = "awaiting_reply"
    RESCHEDULING = "rescheduling"
    CONFIRMED = "confirmed"
    VOICE_ESCALATED = "voice_escalated"
    LOST = "lost"
    OPTED_OUT = "opted_out"


class Intent(str, Enum):
    CONFIRM = "confirm"
    RESCHEDULE = "reschedule"
    CANCEL = "cancel"
    OPT_OUT = "opt_out"
    PICK_SLOT = "pick_slot"
    HUMAN = "human"
    UNKNOWN = "unknown"


@dataclass
class Customer:
    id: str
    name: str
    phone: str
    channel: Channel = Channel.SMS
    opted_out: bool = False


@dataclass
class Appointment:
    id: str
    customer_id: str
    starts_at: datetime
    service: str
    status: AppointmentStatus = AppointmentStatus.BOOKED
    reminder_sent_at: datetime | None = None
    followups_sent: int = 0
    external_event_id: str = ""

    @property
    def is_open(self) -> bool:
        return self.status in (
            AppointmentStatus.BOOKED,
            AppointmentStatus.CONFIRMED,
            AppointmentStatus.RESCHEDULED,
        )


@dataclass
class Event:
    """Something that happened on the business's phone line."""

    id: str
    kind: EventKind
    phone: str
    at: datetime
    body: str = ""
    customer_name: str = ""


@dataclass
class Outbound:
    """A message or call the agent decided to send."""

    to_phone: str
    channel: Channel
    body: str
    intent: str
    at: datetime
    customer_id: str | None = None
    appointment_id: str | None = None
    provider_id: str = ""
    meta: dict = field(default_factory=dict)
    # Stable for the same message, so a retry or a duplicate webhook cannot send
    # it twice. Derived by the engine, enforced by a unique index in the store.
    idempotency_key: str = ""
    # What the agent wanted to use before the WhatsApp window forced a fallback.
    channel_requested: str = ""
    outcome: str = ""
