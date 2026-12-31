"""The store: migrations, the retry queue columns and the dashboard queries."""
from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta

from missed_call_agent.models import (
    Appointment,
    Channel,
    ConversationState,
    Customer,
    Event,
    EventKind,
    Outbound,
)
from missed_call_agent.store import SQLiteStore, make_store
from missed_call_agent.store.migrations import migration_files, run_migrations


def outbound(at: datetime, phone: str = "+919800000001") -> Outbound:
    return Outbound(
        to_phone=phone,
        channel=Channel.SMS,
        body="hello",
        intent="test",
        at=at,
        customer_id="cus-1",
    )


class MigrationTests(unittest.TestCase):
    def test_migrations_are_applied_and_recorded(self) -> None:
        store = SQLiteStore(":memory:")
        rows = store._fetchall("SELECT version FROM schema_migrations ORDER BY version")
        self.assertEqual([row["version"] for row in rows], [1, 2, 3, 4])

    def test_running_again_is_a_no_op(self) -> None:
        store = SQLiteStore(":memory:")
        applied = run_migrations(store.conn, "sqlite")
        self.assertEqual(applied, [])

    def test_every_dialect_has_the_same_versions(self) -> None:
        sqlite_versions = [version for version, _ in migration_files("sqlite")]
        postgres_versions = [version for version, _ in migration_files("postgres")]
        self.assertEqual(sqlite_versions, postgres_versions)


class CustomerTests(unittest.TestCase):
    def test_upsert_updates_the_name_and_keeps_one_row(self) -> None:
        store = SQLiteStore(":memory:")
        store.upsert_customer(Customer(id="cus-1", name="Priya", phone="+919800000001"))
        store.upsert_customer(Customer(id="cus-2", name="Priya Nair", phone="+919800000001"))
        self.assertEqual(store.customer_by_phone("+919800000001").name, "Priya Nair")
        rows = store._fetchall("SELECT COUNT(*) AS n FROM customers")
        self.assertEqual(rows[0]["n"], 1)

    def test_opt_out_is_stored_as_an_integer_and_read_back_as_a_bool(self) -> None:
        store = SQLiteStore(":memory:")
        store.upsert_customer(Customer(id="cus-1", name="Priya", phone="+919800000001"))
        store.set_opted_out("+919800000001")
        self.assertTrue(store.customer_by_phone("+919800000001").opted_out)


class AppointmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SQLiteStore(":memory:")
        self.store.upsert_customer(Customer(id="cus-1", name="Priya", phone="+919800000001"))
        self.now = datetime(2026, 12, 29, 9, 0)

    def test_reminder_window_is_inclusive_of_the_cutoff(self) -> None:
        self.store.add_appointment(
            Appointment(id="a1", customer_id="cus-1", starts_at=self.now + timedelta(hours=20), service="cleaning")
        )
        self.store.add_appointment(
            Appointment(id="a2", customer_id="cus-1", starts_at=self.now + timedelta(hours=40), service="filling")
        )
        found = self.store.appointments_needing_reminder(self.now, self.now + timedelta(hours=24))
        self.assertEqual([appointment.id for appointment in found], ["a1"])

    def test_saving_an_appointment_round_trips(self) -> None:
        appointment = Appointment(
            id="a1", customer_id="cus-1", starts_at=self.now, service="cleaning"
        )
        self.store.add_appointment(appointment)
        appointment.external_event_id = "gcal-1"
        self.store.save_appointment(appointment)
        stored = self.store.appointment("a1")
        self.assertEqual(stored.external_event_id, "gcal-1")


class MessageQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SQLiteStore(":memory:")
        self.now = datetime(2026, 12, 29, 9, 0)

    def test_queue_message_returns_an_id_and_starts_queued(self) -> None:
        message_id = self.store.queue_message(outbound(self.now))
        row = self.store.message_by_id(message_id)
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["attempts"], 0)
        self.assertEqual(row["direction"], "outbound")

    def test_inbound_messages_are_marked_received(self) -> None:
        message_id = self.store.queue_message(outbound(self.now), direction="inbound")
        self.assertEqual(self.store.message_by_id(message_id)["status"], "received")

    def test_mark_sent_clears_the_error(self) -> None:
        message_id = self.store.queue_message(outbound(self.now))
        self.store.mark_retry(message_id, 1, self.now, "boom")
        self.store.mark_sent(message_id, "SM1", self.now)
        row = self.store.message_by_id(message_id)
        self.assertEqual(row["status"], "sent")
        self.assertIsNone(row["last_error"])
        self.assertEqual(row["provider_id"], "SM1")

    def test_due_messages_only_returns_what_is_due(self) -> None:
        due = self.store.queue_message(outbound(self.now))
        later = self.store.queue_message(outbound(self.now))
        self.store.mark_retry(due, 1, self.now - timedelta(minutes=1), "boom")
        self.store.mark_retry(later, 1, self.now + timedelta(hours=1), "boom")
        found = [row["id"] for row in self.store.due_messages(self.now)]
        self.assertEqual(found, [due])

    def test_dead_letters_are_listed_and_can_be_requeued(self) -> None:
        message_id = self.store.queue_message(outbound(self.now))
        self.store.mark_dead(message_id, 5, "provider down")
        self.assertEqual(len(self.store.dead_letters()), 1)
        self.store.requeue_dead(message_id, self.now)
        self.assertEqual(self.store.message_by_id(message_id)["status"], "failed")
        self.assertEqual(self.store.dead_letters(), [])


class EventIdempotencyTests(unittest.TestCase):
    def test_the_same_event_id_is_refused(self) -> None:
        store = SQLiteStore(":memory:")
        event = Event(
            id="sms-1", kind=EventKind.MESSAGE, phone="+919800000001", at=datetime(2026, 12, 29, 9, 0)
        )
        self.assertTrue(store.record_event(event))
        self.assertFalse(store.record_event(event))
        self.assertEqual(store.event_count(), 1)


class DashboardTests(unittest.TestCase):
    def test_counts_only_cover_today(self) -> None:
        store = SQLiteStore(":memory:")
        store.upsert_customer(Customer(id="cus-1", name="Priya", phone="+919800000001"))
        yesterday = datetime(2026, 12, 28, 10, 0)
        today = datetime(2026, 12, 29, 10, 0)
        old = store.queue_message(outbound(yesterday))
        new = store.queue_message(outbound(today))
        store.mark_sent(old, "SM-old", yesterday)
        store.mark_sent(new, "SM-new", today)
        data = store.dashboard_data(today)
        self.assertEqual(data["sent_today"], 1)

    def test_open_conversations_are_listed_with_the_customer_name(self) -> None:
        store = SQLiteStore(":memory:")
        store.upsert_customer(Customer(id="cus-1", name="Priya Nair", phone="+919800000001"))
        store.save_conversation("+919800000001", ConversationState.AWAITING_REPLY)
        data = store.dashboard_data(datetime(2026, 12, 29, 10, 0))
        self.assertEqual(data["open_conversations"][0]["name"], "Priya Nair")


@unittest.skipUnless(
    os.environ.get("DATABASE_URL", "").startswith("postgres"),
    "set DATABASE_URL to a postgres database to run this",
)
class PostgresStoreTests(unittest.TestCase):
    def test_the_same_queries_run_on_postgres(self) -> None:
        store = make_store(os.environ["DATABASE_URL"])
        store.conn.execute("TRUNCATE customers, appointments, events, messages, conversations")
        store.conn.commit()
        store.upsert_customer(Customer(id="cus-pg", name="Arun", phone="+919800000123"))
        message_id = store.queue_message(outbound(datetime(2026, 12, 29, 9, 0), "+919800000123"))
        store.mark_sent(message_id, "SM-pg", datetime(2026, 12, 29, 9, 0))
        self.assertEqual(store.message_by_id(message_id)["status"], "sent")
        self.assertTrue(store.record_event(
            Event(id="pg-1", kind=EventKind.MESSAGE, phone="+919800000123", at=datetime(2026, 12, 29, 9, 0))
        ))
        self.assertFalse(store.record_event(
            Event(id="pg-1", kind=EventKind.MESSAGE, phone="+919800000123", at=datetime(2026, 12, 29, 9, 0))
        ))
        store.close()


if __name__ == "__main__":
    unittest.main()
