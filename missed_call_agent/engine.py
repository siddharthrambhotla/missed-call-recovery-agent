"""The decision engine.

Every incoming event (a missed call, an inbound reply, a new booking) and every
tick of the clock goes through here. The engine decides what to say, records it
and moves the conversation to its next state. It never talks to Twilio or
WhatsApp directly: it hands each message to a Messenger adapter.
"""
from __future__ import annotations

import hashlib
import re
import sys
from datetime import datetime, timedelta
from typing import Protocol

from .models import (
    Appointment,
    AppointmentStatus,
    Channel,
    ConversationState,
    Customer,
    Event,
    EventKind,
    Intent,
    Outbound,
    to_iso,
)
from .calendar.base import CalendarAdapter
from .calendar.local import LocalCalendar
from .delivery import DeliveryService
from .policy import Policy
from .store import BaseStore

CONFIRM_WORDS = {"yes", "y", "yeah", "yep", "confirm", "confirmed", "ok", "okay", "sure"}
RESCHEDULE_WORDS = {"reschedule", "change", "move", "later", "postpone", "another time"}
CANCEL_WORDS = {"cancel", "cancelled", "canceled", "cant", "cannot", "no"}
OPT_OUT_WORDS = {"stop", "unsubscribe", "opt out", "remove me", "dont message"}
HUMAN_WORDS = {"call me", "human", "person", "speak", "talk", "help"}


class Messenger(Protocol):
    """Anything that can deliver a message to a customer."""

    def send(self, customer: Customer, body: str) -> str:
        """Deliver the message and return the provider's message id."""


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S")


def first_name(name: str) -> str:
    """First name for the greeting, or a neutral one for unknown numbers."""
    name = (name or "").strip()
    if not name or re.fullmatch(r"\+?[\d\s()-]{6,}", name):
        return "there"
    return name.split()[0]


def normalise(body: str) -> str:
    text = (body or "").strip().lower()
    text = re.sub(r"[^a-z0-9 ]", "", text)
    return re.sub(r"\s+", " ", text)


def parse_intent(body: str, state: str) -> Intent:
    """Read a customer reply in the context of the conversation state."""
    text = normalise(body)
    if not text:
        return Intent.UNKNOWN
    if text in OPT_OUT_WORDS or any(w in text for w in ("unsubscribe", "remove me")):
        return Intent.OPT_OUT
    if state == ConversationState.RESCHEDULING.value and text in {"1", "2", "3", "4"}:
        return Intent.PICK_SLOT
    if text in {"1"}:
        return Intent.CONFIRM
    if text in {"2"}:
        return Intent.RESCHEDULE
    if text in {"3"}:
        return Intent.CANCEL
    if any(word == text or text.startswith(word) for word in CONFIRM_WORDS):
        return Intent.CONFIRM
    if any(word in text for word in RESCHEDULE_WORDS):
        return Intent.RESCHEDULE
    if any(word in text for word in CANCEL_WORDS):
        return Intent.CANCEL
    if any(word in text for word in HUMAN_WORDS):
        return Intent.HUMAN
    return Intent.UNKNOWN


class Engine:
    def __init__(
        self,
        store: BaseStore,
        policy: Policy | None = None,
        messenger: Messenger | None = None,
        delivery: DeliveryService | None = None,
        calendar: CalendarAdapter | None = None,
        voice=None,
    ) -> None:
        from .adapters.console import ConsoleMessenger

        self.store = store
        self.policy = policy or Policy()
        self.messenger = messenger or ConsoleMessenger()
        self.delivery = delivery or DeliveryService(
            store, self.messenger, base_delay_seconds=60, max_attempts=5, voice=voice
        )
        self.calendar = calendar or LocalCalendar(store, slot_minutes=self.policy.slot_minutes)

    # ------------------------------------------------------------------ API
    def ingest(self, event: Event) -> list[Outbound]:
        """Handle one inbound event. Duplicate event ids are ignored."""
        if not self.store.record_event(event):
            return []
        if event.kind is EventKind.MISSED_CALL:
            return self._handle_missed_call(event)
        if event.kind is EventKind.MESSAGE:
            return self._handle_message(event)
        if event.kind is EventKind.BOOKING:
            return self._handle_booking(event)
        return []

    def tick(self, now: datetime) -> list[Outbound]:
        """Run the time-based half: reminders, no-show recovery, follow-ups."""
        out: list[Outbound] = []
        out.extend(self._send_confirmations(now))
        out.extend(self._recover_no_shows(now))
        out.extend(self._chase_silence(now))
        return out

    def owner_summary(self) -> dict:
        counts = self.store.count_by_intent()
        return {
            "messages_sent": sum(
                n for intent, n in counts.items() if intent != "inbound"
            ),
            "missed_call_menus": counts.get("missed_call_menu", 0),
            "confirmation_requests": counts.get("confirm_request", 0),
            "confirmed": counts.get("confirm_ack", 0),
            "rescheduled": counts.get("reschedule_ack", 0),
            "cancelled": counts.get("cancel_ack", 0),
            "no_show_recoveries": counts.get("no_show_recovery", 0),
            "follow_ups": counts.get("followup_nudge", 0),
            "opted_out": counts.get("opt_out_ack", 0),
            "voice_calls": counts.get("voice_escalation", 0),
            "no_shows": sum(
                1
                for appointment in self.store.all_appointments()
                if appointment.status is AppointmentStatus.NO_SHOW
            ),
        }

    # ------------------------------------------------------------- handlers
    def _handle_missed_call(self, event: Event) -> list[Outbound]:
        customer = self._ensure_customer(event)
        if customer is None or customer.opted_out:
            return []
        conversation = self.store.conversation(customer.phone)
        if conversation["state"] == ConversationState.OPTED_OUT.value:
            return []

        appointment = self.store.next_appointment(customer.id, after=event.at)
        if appointment and appointment.starts_at - event.at <= timedelta(days=3):
            body = self.policy.render(
                "missed_call_with_booking",
                first_name=first_name(customer.name),
                service=appointment.service,
                when=self.policy.format_when(appointment.starts_at),
            )
            intent, appointment_id = "missed_call_with_booking", appointment.id
        else:
            body = self.policy.render(
                "missed_call", first_name=first_name(customer.name)
            )
            intent, appointment_id = "missed_call_menu", None

        message = self._send(customer, body, intent, event.at, appointment_id=appointment_id)
        self.store.save_conversation(
            customer.phone,
            ConversationState.AWAITING_REPLY,
            appointment_id=appointment_id,
            last_outbound_at=message.at,
            followups=0,
        )
        return [message]

    def _handle_booking(self, event: Event) -> list[Outbound]:
        """A booking created in the business's own system.

        The confirmation itself is sent by tick() when the appointment comes
        inside the reminder window, so nothing goes out at booking time.
        """
        customer = self._ensure_customer(event)
        if customer is None:
            return []
        self.store.save_conversation(
            customer.phone,
            ConversationState.NEW,
            appointment_id=None,
            last_outbound_at=None,
            followups=0,
        )
        return []

    def _handle_message(self, event: Event) -> list[Outbound]:
        customer = self._ensure_customer(event)
        if customer is None:
            return []
        conversation = self.store.conversation(customer.phone)
        self.store.queue_message(
            Outbound(
                to_phone=customer.phone,
                channel=customer.channel,
                body=event.body,
                intent="inbound",
                at=event.at,
                customer_id=customer.id,
            ),
            direction="inbound",
        )

        if conversation["state"] == ConversationState.OPTED_OUT.value:
            return []

        intent = parse_intent(event.body, conversation["state"])
        if intent is Intent.OPT_OUT:
            return self._opt_out(customer, event.at)
        if intent is Intent.PICK_SLOT and conversation["slots"]:
            return self._pick_slot(customer, conversation, event)
        if intent is Intent.CONFIRM:
            return self._confirm(customer, conversation, event)
        if intent is Intent.RESCHEDULE:
            return self._offer_slots(customer, conversation, event, reason="reschedule")
        if intent is Intent.CANCEL:
            return self._cancel(customer, conversation, event)
        return self._hand_to_human(customer, event)

    # ------------------------------------------------------------- actions
    def _confirm(self, customer: Customer, conversation: dict, event: Event) -> list[Outbound]:
        appointment = self._conversation_appointment(customer, conversation, event.at)
        if appointment is None:
            return self._hand_to_human(customer, event)
        appointment.status = AppointmentStatus.CONFIRMED
        appointment.reminder_sent_at = appointment.reminder_sent_at or event.at
        self.store.save_appointment(appointment)
        self._sync_calendar(
            appointment, customer, "update" if appointment.external_event_id else "create"
        )
        message = self._send(
            customer,
            self.policy.render(
                "confirm_ack",
                first_name=first_name(customer.name),
                service=appointment.service,
                when=self.policy.format_when(appointment.starts_at),
            ),
            "confirm_ack",
            event.at,
            appointment_id=appointment.id,
        )
        self.store.save_conversation(
            customer.phone,
            ConversationState.CONFIRMED,
            appointment_id=appointment.id,
            last_outbound_at=message.at,
        )
        return [message]

    def _offer_slots(
        self, customer: Customer, conversation: dict, event: Event, reason: str
    ) -> list[Outbound]:
        appointment = self._conversation_appointment(customer, conversation, event.at)
        slots = self._free_slots(event.at)
        if not slots:
            return self._hand_to_human(customer, event)
        listing = ", ".join(
            f"{index + 1}) {self.policy.format_when(slot)}" for index, slot in enumerate(slots)
        )
        message = self._send(
            customer,
            self.policy.render(
                "reschedule_offer", first_name=first_name(customer.name), slots=listing
            ),
            "reschedule_offer",
            event.at,
            appointment_id=appointment.id if appointment else None,
        )
        self.store.save_conversation(
            customer.phone,
            ConversationState.RESCHEDULING,
            appointment_id=appointment.id if appointment else None,
            slots=[to_iso(slot) for slot in slots],
            last_outbound_at=message.at,
        )
        return [message]

    def _pick_slot(self, customer: Customer, conversation: dict, event: Event) -> list[Outbound]:
        slots = conversation["slots"]
        try:
            index = int(normalise(event.body)) - 1
        except (TypeError, ValueError):
            return self._offer_slots(customer, conversation, event, reason="reschedule")
        if index < 0 or index >= len(slots):
            return self._offer_slots(customer, conversation, event, reason="reschedule")
        chosen = datetime.strptime(slots[index], "%Y-%m-%dT%H:%M:%S")

        appointment = self._conversation_appointment(customer, conversation, event.at)
        if appointment is None:
            appointment = Appointment(
                id=f"apt-{customer.id}-{int(chosen.timestamp())}",
                customer_id=customer.id,
                starts_at=chosen,
                service="appointment",
            )
        appointment.starts_at = chosen
        appointment.status = AppointmentStatus.RESCHEDULED
        if appointment.service == "appointment":
            appointment.service = "consultation"
        appointment.reminder_sent_at = None
        appointment.followups_sent = 0
        self.store.save_appointment(appointment)
        self._sync_calendar(
            appointment, customer, "update" if appointment.external_event_id else "create"
        )

        message = self._send(
            customer,
            self.policy.render(
                "reschedule_ack",
                first_name=first_name(customer.name),
                when=self.policy.format_when(chosen),
            ),
            "reschedule_ack",
            event.at,
            appointment_id=appointment.id,
        )
        self.store.save_conversation(
            customer.phone,
            ConversationState.CONFIRMED,
            appointment_id=appointment.id,
            slots=[],
            last_outbound_at=message.at,
        )
        return [message]

    def _cancel(self, customer: Customer, conversation: dict, event: Event) -> list[Outbound]:
        """Cancel, then offer a way back in with the next open slots."""
        appointment = self._conversation_appointment(customer, conversation, event.at)
        messages: list[Outbound] = []
        if appointment is not None:
            appointment.status = AppointmentStatus.CANCELLED
            self.store.save_appointment(appointment)
            self._sync_calendar(appointment, customer, "cancel")

        ack = self._send(
            customer,
            self.policy.render("cancel_ack", first_name=first_name(customer.name)),
            "cancel_ack",
            event.at,
            appointment_id=appointment.id if appointment else None,
        )
        messages.append(ack)
        self.store.save_conversation(
            customer.phone,
            ConversationState.NEW,
            appointment_id=appointment.id if appointment else None,
            last_outbound_at=ack.at,
            followups=0,
        )

        slots = self._free_slots(event.at)
        if not slots:
            return messages
        listing = ", ".join(
            f"{index + 1}) {self.policy.format_when(slot)}" for index, slot in enumerate(slots)
        )
        offer = self._send(
            customer,
            self.policy.render(
                "reschedule_offer", first_name=first_name(customer.name), slots=listing
            ),
            "cancellation_recovery",
            event.at,
            appointment_id=appointment.id if appointment else None,
        )
        messages.append(offer)
        self.store.save_conversation(
            customer.phone,
            ConversationState.RESCHEDULING,
            appointment_id=appointment.id if appointment else None,
            slots=[to_iso(slot) for slot in slots],
            last_outbound_at=offer.at,
        )
        return messages

    def _escalate_to_voice(
        self, customer: Customer, conversation: dict, now: datetime
    ) -> list[Outbound]:
        """Ring the customer after the last nudge, before writing the slot off.

        A notification waits, a call interrupts. This is the last attempt to keep
        a booking that two texts did not save, and it goes through the same
        adapter table as the messages, so the provider is a configuration choice.
        """
        appointment = (
            self.store.appointment(conversation["appointment_id"])
            if conversation.get("appointment_id")
            else None
        )
        if appointment is not None and appointment.is_open:
            script = self.policy.render(
                "voice_script",
                first_name=first_name(customer.name),
                service=appointment.service,
                when=self.policy.format_when(appointment.starts_at),
            )
        else:
            script = self.policy.render("voice_script_open", business=self.policy.business_name)

        message = self._send(
            customer,
            script,
            "voice_escalation",
            now,
            appointment_id=appointment.id if appointment else None,
            channel=Channel.VOICE,
        )
        self.store.save_conversation(
            customer.phone,
            ConversationState.VOICE_ESCALATED,
            appointment_id=conversation.get("appointment_id"),
            slots=[],
            last_outbound_at=message.at,
            followups=conversation["followups"],
        )
        return [message]

    def record_call_outcome(self, provider_id: str, outcome: str) -> bool:
        """Take the result of an outbound call and close the loop.

        Connected leaves the conversation open so the customer can still reply.
        Anything that means nobody spoke to a person writes the booking off,
        which is the same end state the agent would have reached without the call.
        """
        row = self.store.message_by_provider_id(provider_id)
        if row is None or row["channel"] != Channel.VOICE.value:
            return False
        self.store.set_outcome(int(row["id"]), outcome)

        conversation = self.store.conversation(row["to_phone"])
        if (
            outcome in {"no_answer", "voicemail", "failed", "declined"}
            and conversation["state"] == ConversationState.VOICE_ESCALATED.value
        ):
            self.store.save_conversation(
                row["to_phone"],
                ConversationState.LOST,
                appointment_id=conversation.get("appointment_id"),
                last_outbound_at=_parse_iso(conversation.get("last_outbound_at")),
                followups=conversation.get("followups", 0),
            )
        return True

    def _opt_out(self, customer: Customer, at: datetime) -> list[Outbound]:
        self.store.set_opted_out(customer.phone)
        message = self._send(
            customer,
            self.policy.render("opt_out_ack"),
            "opt_out_ack",
            at,
        )
        self.store.save_conversation(
            customer.phone,
            ConversationState.OPTED_OUT,
            last_outbound_at=message.at,
        )
        return [message]

    def _hand_to_human(self, customer: Customer, event: Event) -> list[Outbound]:
        message = self._send(
            customer,
            self.policy.render("owner_handoff", first_name=first_name(customer.name)),
            "owner_handoff",
            event.at,
        )
        self.store.save_conversation(
            customer.phone,
            ConversationState.AWAITING_REPLY,
            last_outbound_at=message.at,
        )
        return [message]

    # -------------------------------------------------------- time triggers
    def _send_confirmations(self, now: datetime) -> list[Outbound]:
        out: list[Outbound] = []
        cutoff = now + timedelta(hours=self.policy.reminder_lead_hours)
        for appointment in self.store.appointments_needing_reminder(now, cutoff):
            customer = self.store.customer_by_id(appointment.customer_id)
            if customer is None or customer.opted_out:
                continue
            message = self._send(
                customer,
                self.policy.render(
                    "confirm_request",
                    first_name=first_name(customer.name),
                    service=appointment.service,
                    when=self.policy.format_when(appointment.starts_at),
                ),
                "confirm_request",
                now,
                appointment_id=appointment.id,
            )
            appointment.reminder_sent_at = now
            self.store.save_appointment(appointment)
            self.store.save_conversation(
                customer.phone,
                ConversationState.AWAITING_REPLY,
                appointment_id=appointment.id,
                last_outbound_at=message.at,
                followups=0,
            )
            out.append(message)
        return out

    def _recover_no_shows(self, now: datetime) -> list[Outbound]:
        out: list[Outbound] = []
        for appointment in self.store.appointments_due(now):
            appointment.status = AppointmentStatus.NO_SHOW
            self.store.save_appointment(appointment)
            customer = self.store.customer_by_id(appointment.customer_id)
            if customer is None or customer.opted_out:
                continue
            message = self._send(
                customer,
                self.policy.render(
                    "recovery_offer", first_name=first_name(customer.name)
                ),
                "no_show_recovery",
                now,
                appointment_id=appointment.id,
            )
            self.store.save_conversation(
                customer.phone,
                ConversationState.AWAITING_REPLY,
                appointment_id=None,
                last_outbound_at=message.at,
                followups=0,
            )
            out.append(message)
        return out

    def _chase_silence(self, now: datetime) -> list[Outbound]:
        """Nudge customers who went quiet, then write them off."""
        out: list[Outbound] = []
        for conversation in self.store.conversations_awaiting():
            last = conversation["last_outbound_at"]
            if not last:
                continue
            last_at = datetime.strptime(last, "%Y-%m-%dT%H:%M:%S")
            if now - last_at < timedelta(hours=self.policy.followup_delay_hours):
                continue
            phone = conversation["phone"]
            customer = self.store.customer_by_phone(phone)
            if customer is None or customer.opted_out:
                continue

            if conversation["followups"] >= self.policy.max_followups:
                if self.policy.voice_escalation and self.delivery.router.supports(Channel.VOICE):
                    out.extend(self._escalate_to_voice(customer, conversation, now))
                    continue
                self.store.save_conversation(
                    phone,
                    ConversationState.LOST,
                    appointment_id=conversation["appointment_id"],
                    last_outbound_at=last_at,
                    followups=conversation["followups"],
                )
                continue

            appointment = (
                self.store.appointment(conversation["appointment_id"])
                if conversation["appointment_id"]
                else None
            )
            if appointment and appointment.is_open:
                body = self.policy.render(
                    "followup_nudge",
                    first_name=first_name(customer.name),
                    service=appointment.service,
                    when=self.policy.format_when(appointment.starts_at),
                )
                intent = "followup_nudge"
            else:
                body = self.policy.render(
                    "recovery_offer", first_name=first_name(customer.name)
                )
                intent = "recovery_offer"

            message = self._send(
                customer,
                body,
                intent,
                now,
                appointment_id=appointment.id if appointment else None,
                dedupe_hint=f"{intent}-{conversation['followups'] + 1}",
            )
            self.store.save_conversation(
                phone,
                ConversationState(conversation["state"]),
                appointment_id=conversation["appointment_id"],
                slots=conversation["slots"],
                last_outbound_at=message.at,
                followups=conversation["followups"] + 1,
            )
            out.append(message)
        return out

    # -------------------------------------------------------------- helpers
    def _ensure_customer(self, event: Event) -> Customer | None:
        existing = self.store.customer_by_phone(event.phone)
        if existing is not None:
            return existing
        customer = Customer(
            id=f"cus-{abs(hash(event.phone)) % 10_000_000}",
            name=event.customer_name or event.phone,
            phone=event.phone,
            channel=Channel.WHATSAPP if event.customer_name else Channel.SMS,
        )
        return self.store.upsert_customer(customer)

    def _conversation_appointment(
        self, customer: Customer, conversation: dict, at: datetime
    ) -> Appointment | None:
        if conversation.get("appointment_id"):
            appointment = self.store.appointment(conversation["appointment_id"])
            if appointment is not None:
                return appointment
        return self.store.next_appointment(customer.id, after=at)

    def _free_slots(self, now: datetime) -> list[datetime]:
        """The next few open slots, skipping anything the calendar says is busy."""
        slots: list[datetime] = []
        length = timedelta(minutes=self.policy.slot_minutes)
        day = now.date()
        for _ in range(14):
            day = day + timedelta(days=1)
            day_start = datetime(day.year, day.month, day.day)
            day_end = day_start + timedelta(days=1)
            busy = self.calendar.busy_between(day_start, day_end)
            for slot in self.policy.slots_on(day, set()):
                if any(start < slot + length and slot < end for start, end in busy):
                    continue
                slots.append(slot)
                if len(slots) >= self.policy.slots_to_offer:
                    return slots
        return slots

    def _sync_calendar(self, appointment: Appointment, customer: Customer, action: str) -> None:
        """Keep the business calendar in step with the booking.

        A calendar failure is reported and swallowed: the customer's confirmation
        is already stored, and losing it because Google was slow would be worse.
        """
        try:
            if action == "cancel":
                self.calendar.cancel_event(appointment, customer)
                return
            if action == "create":
                external_id = self.calendar.create_event(appointment, customer)
            else:
                external_id = self.calendar.update_event(appointment, customer)
            if external_id and external_id != appointment.external_event_id:
                appointment.external_event_id = external_id
                self.store.save_appointment(appointment)
        except Exception as exc:  # noqa: BLE001 - reported, never fatal
            print(
                f"calendar sync failed for {appointment.id}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )

    def _whatsapp_window_open(self, customer: Customer, at: datetime) -> bool:
        from .adapters.whatsapp import WhatsAppCloud

        return WhatsAppCloud.window_is_open(
            self.store.last_inbound_at(customer.phone), at, self.policy.whatsapp_window_hours
        )

    @staticmethod
    def _idempotency_key(
        phone: str,
        intent: str,
        appointment_id: str | None,
        body: str,
        hint: str = "",
    ) -> str:
        """Stable for the same logical message, different for a legitimate repeat."""
        material = f"{phone}|{intent}|{appointment_id or ''}|{hint}|{body}"
        return hashlib.sha256(material.encode()).hexdigest()[:40]

    def _send(
        self,
        customer: Customer,
        body: str,
        intent: str,
        at: datetime,
        appointment_id: str | None = None,
        channel: Channel | None = None,
        dedupe_hint: str = "",
    ) -> Outbound:
        send_at = self.policy.next_sendable(at)
        requested = channel or customer.channel
        chosen = requested
        channel_requested = ""

        # A WhatsApp line may only send free text inside 24 hours of the
        # customer's last message. A reply to a cold missed call is outside it,
        # so it goes by SMS rather than being rejected at the provider.
        if requested is Channel.WHATSAPP and not self._whatsapp_window_open(customer, send_at):
            chosen = Channel.SMS
            channel_requested = Channel.WHATSAPP.value

        message = Outbound(
            to_phone=customer.phone,
            channel=chosen,
            body=body,
            intent=intent,
            at=send_at,
            customer_id=customer.id,
            appointment_id=appointment_id,
            idempotency_key=self._idempotency_key(
                customer.phone, intent, appointment_id, body, dedupe_hint
            ),
            channel_requested=channel_requested,
        )
        return self.delivery.send_now(message)
