"""Idempotency on outbound writes: a retry must not send twice."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from missed_call_agent.adapters.base import MessengerError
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
    """A messenger that remembers the key it was given and can fail on demand."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail_next = 0

    def send(self, customer: Customer, body: str, idempotency_key: str = "") -> str:
        self.calls.append((body, idempotency_key))
        if self.fail_next:
            self.fail_next -= 1
            raise MessengerError("provider is down")
        return f"prov-{len(self.calls)}"


def build():
    store = SQLiteStore(":memory:")
    messenger = Recorder()
    engine = Engine(store, Policy(business_name="Test Clinic"), messenger)
    customer = store.upsert_customer(
        Customer(id="cus-1", name="Priya Nair", phone="+919800000001", channel=Channel.SMS)
    )
    return store, messenger, engine, customer


class StoreKeyTests(unittest.TestCase):
    def test_the_same_key_returns_the_same_row(self) -> None:
        store, _, _, _ = build()
        first = Outbound(
            to_phone="+919800000001",
            channel=Channel.SMS,
            body="hello",
            intent="missed_call_menu",
            at=NOW,
            idempotency_key="key-1",
        )
        second = Outbound(
            to_phone="+919800000001",
            channel=Channel.SMS,
            body="hello",
            intent="missed_call_menu",
            at=NOW,
            idempotency_key="key-1",
        )
        self.assertEqual(store.queue_message(first), store.queue_message(second))
        self.assertEqual(len(store.messages()), 1)

    def test_a_different_key_makes_a_new_row(self) -> None:
        store, _, _, _ = build()
        for key in ("key-1", "key-2"):
            store.queue_message(
                Outbound(
                    to_phone="+919800000001",
                    channel=Channel.SMS,
                    body="hello",
                    intent="missed_call_menu",
                    at=NOW,
                    idempotency_key=key,
                )
            )
        self.assertEqual(len(store.messages()), 2)


class SendOnceTests(unittest.TestCase):
    def test_a_second_send_of_the_same_message_sends_nothing(self) -> None:
        store, messenger, _, customer = build()
        engine = Engine(store, Policy(business_name="Test Clinic"), messenger)

        first = engine._send(customer, "hello there", "missed_call_menu", NOW)
        second = engine._send(customer, "hello there", "missed_call_menu", NOW)

        self.assertEqual(len(messenger.calls), 1)
        self.assertEqual(first.provider_id, second.provider_id)
        self.assertEqual(second.meta.get("status"), "duplicate")
        self.assertEqual(len(store.messages()), 1)

    def test_the_key_is_stable_and_unique_per_message(self) -> None:
        store, messenger, engine, customer = build()
        engine._send(customer, "one", "missed_call_menu", NOW)
        engine._send(customer, "two", "missed_call_menu", NOW)
        keys = [key for _, key in messenger.calls]
        self.assertEqual(len(set(keys)), 2)
        self.assertTrue(all(len(key) == 40 for key in keys))

    def test_a_retry_reuses_the_key_so_the_provider_can_dedupe(self) -> None:
        store, messenger, engine, customer = build()
        messenger.fail_next = 1
        message = engine._send(customer, "hello there", "missed_call_menu", NOW)
        self.assertEqual(message.meta.get("status"), "retry")

        results = engine.delivery.drain(NOW + timedelta(hours=1))
        self.assertEqual(results["sent"], 1)
        self.assertEqual(len(messenger.calls), 2)
        self.assertEqual(messenger.calls[0][1], messenger.calls[1][1])
        self.assertEqual(len(store.messages()), 1)

    def test_a_duplicate_webhook_does_not_send_twice(self) -> None:
        store, messenger, engine, customer = build()
        store.add_appointment(
            Appointment(
                id="apt-1",
                customer_id=customer.id,
                starts_at=NOW + timedelta(days=1),
                service="cleaning",
            )
        )
        event = Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW)
        engine.ingest(event)
        engine.ingest(event)
        self.assertEqual(len(store.messages()), 1)
        self.assertEqual(len(messenger.calls), 1)

    def test_a_duplicate_inbound_reply_does_not_send_twice(self) -> None:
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
        reply = Event(
            id="ev-2", kind=EventKind.MESSAGE, phone=customer.phone, body="yes", at=NOW
        )
        engine.ingest(reply)
        engine.ingest(reply)
        acks = [row for row in store.messages() if row["intent"] == "confirm_ack"]
        self.assertEqual(len(acks), 1)


if __name__ == "__main__":
    unittest.main()
