"""The 24 hour WhatsApp window: fall back to SMS instead of failing at the provider."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from missed_call_agent.adapters.whatsapp import WhatsAppCloud
from missed_call_agent.engine import Engine
from missed_call_agent.models import (
    Appointment,
    Channel,
    Customer,
    Event,
    EventKind,
    Outbound,
)
from missed_call_agent.policy import Policy
from missed_call_agent.store import SQLiteStore

NOW = datetime(2026, 12, 29, 9, 0)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def send(self, customer: Customer, body: str, idempotency_key: str = "") -> str:
        self.calls.append((customer.channel.value, body))
        return f"prov-{len(self.calls)}"


def build():
    store = SQLiteStore(":memory:")
    messenger = Recorder()
    engine = Engine(store, Policy(business_name="Test Clinic"), messenger)
    customer = store.upsert_customer(
        Customer(id="cus-1", name="Priya Nair", phone="+919800000001", channel=Channel.WHATSAPP)
    )
    return store, messenger, engine, customer


def note_inbound(store, phone, at):
    store.queue_message(
        Outbound(
            to_phone=phone,
            channel=Channel.WHATSAPP,
            body="hi",
            intent="inbound",
            at=at,
            idempotency_key=f"in-{at.isoformat()}",
        ),
        direction="inbound",
    )


class WindowTests(unittest.TestCase):
    def test_no_inbound_means_closed(self) -> None:
        self.assertFalse(WhatsAppCloud.window_is_open(None, NOW, 24))

    def test_just_inside_the_window(self) -> None:
        self.assertTrue(WhatsAppCloud.window_is_open(NOW - timedelta(hours=23), NOW, 24))

    def test_exactly_at_the_edge_is_closed(self) -> None:
        self.assertFalse(WhatsAppCloud.window_is_open(NOW - timedelta(hours=24), NOW, 24))

    def test_an_older_message_is_closed(self) -> None:
        self.assertFalse(WhatsAppCloud.window_is_open(NOW - timedelta(hours=30), NOW, 24))


class FallbackTests(unittest.TestCase):
    def test_a_cold_reply_goes_by_sms_and_says_why(self) -> None:
        store, messenger, engine, customer = build()
        store.add_appointment(
            Appointment(
                id="apt-1",
                customer_id=customer.id,
                starts_at=NOW + timedelta(days=1),
                service="cleaning",
            )
        )
        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))

        row = store.messages()[-1]
        self.assertEqual(row["channel"], "sms")
        self.assertEqual(row["channel_requested"], "whatsapp")

    def test_once_they_have_written_back_whatsapp_is_used(self) -> None:
        store, messenger, engine, customer = build()
        store.add_appointment(
            Appointment(
                id="apt-1",
                customer_id=customer.id,
                starts_at=NOW + timedelta(days=1),
                service="cleaning",
            )
        )
        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))
        engine.ingest(
            Event(id="ev-2", kind=EventKind.MESSAGE, phone=customer.phone, body="yes", at=NOW)
        )

        ack = [row for row in store.messages() if row["intent"] == "confirm_ack"][0]
        self.assertEqual(ack["channel"], "whatsapp")
        self.assertFalse(ack["channel_requested"])
        self.assertEqual(len(messenger.calls), 2)

    def test_an_expired_window_falls_back_again(self) -> None:
        store, messenger, engine, customer = build()
        note_inbound(store, customer.phone, NOW - timedelta(hours=30))
        store.add_appointment(
            Appointment(
                id="apt-1",
                customer_id=customer.id,
                starts_at=NOW + timedelta(days=1),
                service="cleaning",
            )
        )
        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))

        row = store.messages()[-1]
        self.assertEqual(row["channel"], "sms")
        self.assertEqual(row["channel_requested"], "whatsapp")

    def test_an_sms_customer_is_unaffected(self) -> None:
        store, messenger, engine, _ = build()
        sms = store.upsert_customer(
            Customer(id="cus-2", name="Rohan Iyer", phone="+919800000002", channel=Channel.SMS)
        )
        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=sms.phone, at=NOW))
        row = store.messages()[-1]
        self.assertEqual(row["channel"], "sms")
        self.assertFalse(row["channel_requested"])

    def test_the_window_length_is_a_policy_choice(self) -> None:
        store = SQLiteStore(":memory:")
        messenger = Recorder()
        engine = Engine(store, Policy(business_name="Test Clinic", whatsapp_window_hours=48), messenger)
        customer = store.upsert_customer(
            Customer(id="cus-1", name="Priya Nair", phone="+919800000001", channel=Channel.WHATSAPP)
        )
        note_inbound(store, customer.phone, NOW - timedelta(hours=30))
        engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))
        self.assertEqual(store.messages()[-1]["channel"], "whatsapp")


if __name__ == "__main__":
    unittest.main()
