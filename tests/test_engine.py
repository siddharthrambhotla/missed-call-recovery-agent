"""Behaviour tests for the decision engine.

Run with:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from missed_call_agent.adapters import ConsoleMessenger
from missed_call_agent.engine import Engine, parse_intent
from missed_call_agent.models import (
    Appointment,
    AppointmentStatus,
    Channel,
    ConversationState,
    Customer,
    Event,
    EventKind,
    Intent,
)
from missed_call_agent.policy import Policy
from missed_call_agent.store import Store

NOW = datetime(2026, 12, 29, 9, 0)


def make_engine() -> tuple[Engine, Store, ConsoleMessenger]:
    store = Store(":memory:")
    messenger = ConsoleMessenger(echo=False)
    policy = Policy(business_name="Test Clinic", followup_delay_hours=3, max_followups=2)
    return Engine(store, policy, messenger), store, messenger


def add_customer(store: Store, name: str = "Priya Nair", phone: str = "+919800000001") -> Customer:
    return store.upsert_customer(
        Customer(id="cus-1", name=name, phone=phone, channel=Channel.SMS)
    )


def add_appointment(
    store: Store, customer: Customer, starts_at: datetime, service: str = "cleaning"
) -> Appointment:
    return store.add_appointment(
        Appointment(
            id="apt-1",
            customer_id=customer.id,
            starts_at=starts_at,
            service=service,
        )
    )


class IntentTests(unittest.TestCase):
    def test_confirm_words(self) -> None:
        for body in ("yes", "YES", "y", "confirm", "ok"):
            self.assertIs(parse_intent(body, ConversationState.AWAITING_REPLY.value), Intent.CONFIRM)

    def test_number_menu(self) -> None:
        state = ConversationState.AWAITING_REPLY.value
        self.assertIs(parse_intent("2", state), Intent.RESCHEDULE)
        self.assertIs(parse_intent("3", state), Intent.CANCEL)

    def test_digits_mean_slots_while_rescheduling(self) -> None:
        state = ConversationState.RESCHEDULING.value
        self.assertIs(parse_intent("1", state), Intent.PICK_SLOT)
        self.assertIs(parse_intent("3", state), Intent.PICK_SLOT)

    def test_opt_out_and_unknown(self) -> None:
        state = ConversationState.AWAITING_REPLY.value
        self.assertIs(parse_intent("STOP", state), Intent.OPT_OUT)
        self.assertIs(parse_intent("do you do implants?", state), Intent.UNKNOWN)


class MissedCallTests(unittest.TestCase):
    def test_missed_call_with_upcoming_booking(self) -> None:
        engine, store, messenger = make_engine()
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(days=1))

        sent = engine.ingest(
            Event(
                id="ev-1",
                kind=EventKind.MISSED_CALL,
                phone=customer.phone,
                at=NOW,
                customer_name="Priya Nair",
            )
        )
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].intent, "missed_call_with_booking")
        self.assertIn("still booked in for cleaning", sent[0].body)
        self.assertEqual(len(messenger.sent), 1)

        conversation = store.conversation(customer.phone)
        self.assertEqual(conversation["state"], ConversationState.AWAITING_REPLY.value)
        self.assertEqual(conversation["appointment_id"], "apt-1")

    def test_missed_call_without_booking_offers_menu(self) -> None:
        engine, store, _ = make_engine()
        add_customer(store, name="", phone="+919800000009")
        sent = engine.ingest(
            Event(id="ev-2", kind=EventKind.MISSED_CALL, phone="+919800000009", at=NOW)
        )
        self.assertEqual(sent[0].intent, "missed_call_menu")
        self.assertIn("Reply 1", sent[0].body)

    def test_duplicate_event_is_ignored(self) -> None:
        engine, store, _ = make_engine()
        add_customer(store)
        event = Event(id="ev-3", kind=EventKind.MISSED_CALL, phone="+919800000001", at=NOW)
        self.assertEqual(len(engine.ingest(event)), 1)
        self.assertEqual(len(engine.ingest(event)), 0)
        self.assertEqual(len(store.messages()), 1)


class ConversationTests(unittest.TestCase):
    def test_confirming_marks_the_appointment_confirmed(self) -> None:
        engine, store, _ = make_engine()
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(days=1))
        engine.ingest(
            Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW)
        )
        sent = engine.ingest(
            Event(
                id="ev-2",
                kind=EventKind.MESSAGE,
                phone=customer.phone,
                at=NOW + timedelta(minutes=5),
                body="yes",
            )
        )
        self.assertEqual(sent[0].intent, "confirm_ack")
        appointment = store.appointment("apt-1")
        self.assertIs(appointment.status, AppointmentStatus.CONFIRMED)

    def test_reschedule_moves_the_appointment(self) -> None:
        engine, store, _ = make_engine()
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(days=1))
        engine.ingest(
            Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW)
        )
        offer = engine.ingest(
            Event(
                id="ev-2",
                kind=EventKind.MESSAGE,
                phone=customer.phone,
                at=NOW + timedelta(minutes=5),
                body="2",
            )
        )
        self.assertEqual(offer[0].intent, "reschedule_offer")
        self.assertIn("1)", offer[0].body)

        conversation = store.conversation(customer.phone)
        self.assertEqual(len(conversation["slots"]), 3)

        moved = engine.ingest(
            Event(
                id="ev-3",
                kind=EventKind.MESSAGE,
                phone=customer.phone,
                at=NOW + timedelta(minutes=6),
                body="2",
            )
        )
        self.assertEqual(moved[0].intent, "reschedule_ack")
        appointment = store.appointment("apt-1")
        self.assertEqual(
            appointment.starts_at.strftime("%Y-%m-%dT%H:%M"),
            conversation["slots"][1][:16],
        )
        self.assertIs(appointment.status, AppointmentStatus.RESCHEDULED)

    def test_cancelling_offers_slots_again(self) -> None:
        engine, store, _ = make_engine()
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(days=1))
        engine.ingest(
            Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW)
        )
        sent = engine.ingest(
            Event(
                id="ev-2",
                kind=EventKind.MESSAGE,
                phone=customer.phone,
                at=NOW + timedelta(minutes=5),
                body="3",
            )
        )
        self.assertEqual([message.intent for message in sent], ["cancel_ack", "cancellation_recovery"])
        self.assertIs(store.appointment("apt-1").status, AppointmentStatus.CANCELLED)

    def test_opt_out_stops_everything_after(self) -> None:
        engine, store, _ = make_engine()
        customer = add_customer(store)
        engine.ingest(
            Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW)
        )
        engine.ingest(
            Event(
                id="ev-2",
                kind=EventKind.MESSAGE,
                phone=customer.phone,
                at=NOW + timedelta(minutes=2),
                body="stop",
            )
        )
        self.assertTrue(store.customer_by_phone(customer.phone).opted_out)
        later = engine.ingest(
            Event(
                id="ev-3",
                kind=EventKind.MISSED_CALL,
                phone=customer.phone,
                at=NOW + timedelta(hours=2),
            )
        )
        self.assertEqual(later, [])


class ClockTests(unittest.TestCase):
    def test_reminder_is_sent_once(self) -> None:
        engine, store, _ = make_engine()
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(hours=20))

        first = engine.tick(NOW)
        self.assertEqual([message.intent for message in first], ["confirm_request"])
        second = engine.tick(NOW + timedelta(minutes=30))
        self.assertEqual(second, [])

    def test_follow_up_then_write_off(self) -> None:
        engine, store, _ = make_engine()
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(hours=20))
        engine.tick(NOW)

        nudge = engine.tick(NOW + timedelta(hours=4))
        self.assertEqual([message.intent for message in nudge], ["followup_nudge"])

        nudge_two = engine.tick(NOW + timedelta(hours=8))
        self.assertEqual([message.intent for message in nudge_two], ["followup_nudge"])

        engine.tick(NOW + timedelta(hours=12))
        conversation = store.conversation(customer.phone)
        self.assertEqual(conversation["state"], ConversationState.LOST.value)

    def test_no_show_gets_a_recovery_message(self) -> None:
        engine, store, _ = make_engine()
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(hours=2))

        sent = engine.tick(NOW + timedelta(hours=5))
        intents = [message.intent for message in sent]
        self.assertIn("no_show_recovery", intents)
        self.assertIs(store.appointment("apt-1").status, AppointmentStatus.NO_SHOW)


if __name__ == "__main__":
    unittest.main()


class CalendarSyncTests(unittest.TestCase):
    """The engine keeps the business calendar in step with the booking."""

    class RecordingCalendar:
        name = "recording"

        def __init__(self) -> None:
            self.created: list[str] = []
            self.updated: list[str] = []
            self.cancelled: list[str] = []
            self.busy: list[tuple[datetime, datetime]] = []

        def busy_between(self, start, end):
            return [slot for slot in self.busy if start <= slot[0] < end]

        def create_event(self, appointment, customer):
            self.created.append(appointment.id)
            return "gcal-new"

        def update_event(self, appointment, customer):
            self.updated.append(appointment.id)
            return appointment.external_event_id or "gcal-updated"

        def cancel_event(self, appointment, customer):
            self.cancelled.append(appointment.id)

    def test_confirming_creates_the_calendar_event(self) -> None:
        store = Store(":memory:")
        messenger = ConsoleMessenger(echo=False)
        calendar = self.RecordingCalendar()
        engine = Engine(store, Policy(), messenger, calendar=calendar)
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(days=1))

        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))
        engine.ingest(
            Event(id="ev-2", kind=EventKind.MESSAGE, phone=customer.phone,
                  at=NOW + timedelta(minutes=5), body="yes")
        )
        self.assertEqual(calendar.created, ["apt-1"])
        self.assertEqual(store.appointment("apt-1").external_event_id, "gcal-new")

    def test_rescheduling_updates_the_calendar_event(self) -> None:
        store = Store(":memory:")
        calendar = self.RecordingCalendar()
        engine = Engine(store, Policy(), ConsoleMessenger(echo=False), calendar=calendar)
        customer = add_customer(store)
        appointment = add_appointment(store, customer, NOW + timedelta(days=1))
        appointment.external_event_id = "gcal-existing"
        store.save_appointment(appointment)

        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))
        engine.ingest(Event(id="ev-2", kind=EventKind.MESSAGE, phone=customer.phone,
                            at=NOW + timedelta(minutes=5), body="2"))
        engine.ingest(Event(id="ev-3", kind=EventKind.MESSAGE, phone=customer.phone,
                            at=NOW + timedelta(minutes=6), body="1"))
        self.assertEqual(calendar.updated, ["apt-1"])

    def test_cancelling_removes_the_calendar_event(self) -> None:
        store = Store(":memory:")
        calendar = self.RecordingCalendar()
        engine = Engine(store, Policy(), ConsoleMessenger(echo=False), calendar=calendar)
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(days=1))

        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))
        engine.ingest(Event(id="ev-2", kind=EventKind.MESSAGE, phone=customer.phone,
                            at=NOW + timedelta(minutes=5), body="3"))
        self.assertEqual(calendar.cancelled, ["apt-1"])

    def test_offered_slots_skip_what_the_calendar_says_is_busy(self) -> None:
        store = Store(":memory:")
        calendar = self.RecordingCalendar()
        engine = Engine(store, Policy(), ConsoleMessenger(echo=False), calendar=calendar)
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(days=1))

        # The diary already has the 10:00 slot taken by someone else.
        calendar.busy = [(datetime(2026, 12, 30, 10, 0), datetime(2026, 12, 30, 10, 45))]

        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))
        offer = engine.ingest(Event(id="ev-2", kind=EventKind.MESSAGE, phone=customer.phone,
                                    at=NOW + timedelta(minutes=5), body="2"))
        self.assertNotIn("1) Wed 30 Dec, 10:00 AM", offer[0].body)
        self.assertIn("1) Wed 30 Dec, 10:45 AM", offer[0].body)

    def test_a_broken_calendar_does_not_stop_the_confirmation(self) -> None:
        class BrokenCalendar(self.RecordingCalendar):
            def create_event(self, appointment, customer):
                raise RuntimeError("google is down")

        store = Store(":memory:")
        engine = Engine(store, Policy(), ConsoleMessenger(echo=False), calendar=BrokenCalendar())
        customer = add_customer(store)
        add_appointment(store, customer, NOW + timedelta(days=1))

        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))
        sent = engine.ingest(Event(id="ev-2", kind=EventKind.MESSAGE, phone=customer.phone,
                                   at=NOW + timedelta(minutes=5), body="yes"))
        self.assertEqual(sent[0].intent, "confirm_ack")
        self.assertIs(store.appointment("apt-1").status, AppointmentStatus.CONFIRMED)


class DeliveryIntegrationTests(unittest.TestCase):
    """A provider failure leaves the message queued, not lost."""

    class FailingMessenger:
        def send(self, customer, body):
            from missed_call_agent.adapters.base import MessengerError

            raise MessengerError("twilio is down")

    def test_a_failed_send_is_recorded_and_retried(self) -> None:
        from missed_call_agent.delivery import DeliveryService

        store = Store(":memory:")
        messenger = self.FailingMessenger()
        delivery = DeliveryService(store, messenger, base_delay_seconds=60, max_attempts=3)
        engine = Engine(store, Policy(), messenger, delivery=delivery)
        customer = add_customer(store)

        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))
        row = store.messages()[-1]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["attempts"], 1)

        results = delivery.drain(NOW + timedelta(minutes=5))
        self.assertEqual(results["retry"], 1)
        self.assertEqual(store.messages()[-1]["attempts"], 2)
