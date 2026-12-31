"""The retry queue: backoff, retries, dead letters."""
from __future__ import annotations

import random
import unittest
from datetime import datetime, timedelta

from missed_call_agent.adapters.base import MessengerError
from missed_call_agent.delivery import DeliveryService
from missed_call_agent.models import Channel, Customer, Outbound
from missed_call_agent.store import SQLiteStore

NOW = datetime(2026, 12, 29, 9, 0)


class FlakyMessenger:
    """Fails a set number of times, then succeeds."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.calls: list[str] = []

    def send(self, customer: Customer, body: str, idempotency_key: str = "") -> str:
        self.calls.append(body)
        if self.failures > 0:
            self.failures -= 1
            raise MessengerError("provider is down")
        return f"SM-{len(self.calls)}"


def message(at: datetime = NOW) -> Outbound:
    return Outbound(
        to_phone="+919800000001",
        channel=Channel.SMS,
        body="your appointment is tomorrow",
        intent="confirm_request",
        at=at,
        customer_id="cus-1",
    )


class DeliveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SQLiteStore(":memory:")
        self.store.upsert_customer(Customer(id="cus-1", name="Priya", phone="+919800000001"))

    def service(self, messenger, **kwargs) -> DeliveryService:
        return DeliveryService(
            self.store,
            messenger,
            base_delay_seconds=60,
            max_attempts=4,
            rng=random.Random(0),
            **kwargs,
        )

    def test_a_good_send_is_marked_sent_with_the_provider_id(self) -> None:
        messenger = FlakyMessenger()
        service = self.service(messenger)
        sent = service.send_now(message())
        self.assertEqual(sent.provider_id, "SM-1")
        row = self.store.message_by_id(sent.meta["message_id"])
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["provider_id"], "SM-1")

    def test_a_failure_is_kept_and_scheduled(self) -> None:
        service = self.service(FlakyMessenger(failures=1))
        sent = service.send_now(message())
        row = self.store.message_by_id(sent.meta["message_id"])
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["attempts"], 1)
        self.assertIn("provider is down", row["last_error"])
        self.assertGreater(row["next_attempt_at"], row["at"])

    def test_backoff_doubles_and_is_capped(self) -> None:
        service = self.service(FlakyMessenger())
        first = service.backoff_seconds(1)
        second = service.backoff_seconds(2)
        third = service.backoff_seconds(3)
        self.assertTrue(60 <= first <= 72)
        self.assertTrue(120 <= second <= 144)
        self.assertTrue(240 <= third <= 288)
        self.assertLessEqual(service.backoff_seconds(20), 3600)

    def test_drain_retries_only_what_is_due_and_recovers(self) -> None:
        messenger = FlakyMessenger(failures=1)
        service = self.service(messenger)
        sent = service.send_now(message())
        message_id = sent.meta["message_id"]

        self.assertEqual(service.drain(NOW + timedelta(seconds=30)), {"sent": 0, "retry": 0, "dead": 0})

        results = service.drain(NOW + timedelta(minutes=5))
        self.assertEqual(results["sent"], 1)
        self.assertEqual(self.store.message_by_id(message_id)["status"], "sent")

    def test_a_message_that_keeps_failing_ends_in_the_dead_letter_pile(self) -> None:
        messenger = FlakyMessenger(failures=99)
        service = self.service(messenger)
        sent = service.send_now(message())
        message_id = sent.meta["message_id"]

        moment = NOW
        for _ in range(4):
            moment = moment + timedelta(hours=2)
            service.drain(moment)

        row = self.store.message_by_id(message_id)
        self.assertEqual(row["status"], "dead")
        self.assertEqual(row["attempts"], 4)
        self.assertEqual(len(self.store.dead_letters()), 1)

    def test_requeue_puts_a_dead_letter_back_in_the_queue(self) -> None:
        service = self.service(FlakyMessenger(failures=99))
        sent = service.send_now(message())
        message_id = sent.meta["message_id"]
        self.store.mark_dead(message_id, 4, "gone")
        self.store.requeue_dead(message_id, NOW)
        self.assertEqual(self.store.message_by_id(message_id)["status"], "failed")
        self.assertEqual(len(self.store.due_messages(NOW)), 1)

    def test_inbound_rows_are_never_sent(self) -> None:
        service = self.service(FlakyMessenger())
        message_id = self.store.queue_message(message(), direction="inbound")
        self.assertEqual(service.attempt(message_id), "sent")
        self.assertEqual(self.store.message_by_id(message_id)["status"], "received")


if __name__ == "__main__":
    unittest.main()
