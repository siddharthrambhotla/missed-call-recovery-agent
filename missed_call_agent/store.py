"""SQLite persistence.

One file holds everything the agent needs to remember: customers, their
appointments, the events already handled (so a retried webhook cannot send the
same message twice), the messages sent and the state of each conversation.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from .models import (
    Appointment,
    AppointmentStatus,
    Channel,
    ConversationState,
    Customer,
    Event,
    EventKind,
    Outbound,
    from_iso,
    to_iso,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL UNIQUE,
    channel TEXT NOT NULL DEFAULT 'sms',
    opted_out INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS appointments (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(id),
    starts_at TEXT NOT NULL,
    service TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'booked',
    reminder_sent_at TEXT,
    followups_sent INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    phone TEXT NOT NULL,
    at TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    to_phone TEXT NOT NULL,
    channel TEXT NOT NULL,
    body TEXT NOT NULL,
    intent TEXT NOT NULL,
    at TEXT NOT NULL,
    customer_id TEXT,
    appointment_id TEXT,
    provider_id TEXT,
    direction TEXT NOT NULL DEFAULT 'outbound'
);

CREATE TABLE IF NOT EXISTS conversations (
    phone TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'new',
    appointment_id TEXT,
    slots TEXT NOT NULL DEFAULT '[]',
    last_outbound_at TEXT,
    followups INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: str = ":memory:") -> None:
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # -- customers -----------------------------------------------------------
    def upsert_customer(self, customer: Customer) -> Customer:
        self.conn.execute(
            """INSERT INTO customers (id, name, phone, channel, opted_out)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(phone) DO UPDATE SET
                 name = excluded.name,
                 channel = excluded.channel,
                 opted_out = excluded.opted_out""",
            (
                customer.id,
                customer.name,
                customer.phone,
                customer.channel.value,
                int(customer.opted_out),
            ),
        )
        self.conn.commit()
        return self.customer_by_phone(customer.phone)  # type: ignore[return-value]

    def customer_by_phone(self, phone: str) -> Customer | None:
        row = self.conn.execute(
            "SELECT * FROM customers WHERE phone = ?", (phone,)
        ).fetchone()
        if row is None:
            return None
        return Customer(
            id=row["id"],
            name=row["name"],
            phone=row["phone"],
            channel=Channel(row["channel"]),
            opted_out=bool(row["opted_out"]),
        )

    def customer_by_id(self, customer_id: str) -> Customer | None:
        row = self.conn.execute(
            "SELECT * FROM customers WHERE id = ?", (customer_id,)
        ).fetchone()
        if row is None:
            return None
        return Customer(
            id=row["id"],
            name=row["name"],
            phone=row["phone"],
            channel=Channel(row["channel"]),
            opted_out=bool(row["opted_out"]),
        )

    def set_opted_out(self, phone: str) -> None:
        self.conn.execute("UPDATE customers SET opted_out = 1 WHERE phone = ?", (phone,))
        self.conn.commit()

    # -- appointments --------------------------------------------------------
    def add_appointment(self, appointment: Appointment) -> Appointment:
        self.conn.execute(
            """INSERT INTO appointments
               (id, customer_id, starts_at, service, status, reminder_sent_at, followups_sent)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                appointment.id,
                appointment.customer_id,
                to_iso(appointment.starts_at),
                appointment.service,
                appointment.status.value,
                to_iso(appointment.reminder_sent_at) if appointment.reminder_sent_at else None,
                appointment.followups_sent,
            ),
        )
        self.conn.commit()
        return appointment

    def save_appointment(self, appointment: Appointment) -> None:
        self.conn.execute(
            """UPDATE appointments
               SET starts_at = ?, service = ?, status = ?, reminder_sent_at = ?,
                   followups_sent = ?
               WHERE id = ?""",
            (
                to_iso(appointment.starts_at),
                appointment.service,
                appointment.status.value,
                to_iso(appointment.reminder_sent_at) if appointment.reminder_sent_at else None,
                appointment.followups_sent,
                appointment.id,
            ),
        )
        self.conn.commit()

    def _appointment_from_row(self, row: sqlite3.Row) -> Appointment:
        return Appointment(
            id=row["id"],
            customer_id=row["customer_id"],
            starts_at=from_iso(row["starts_at"]),
            service=row["service"],
            status=AppointmentStatus(row["status"]),
            reminder_sent_at=from_iso(row["reminder_sent_at"]) if row["reminder_sent_at"] else None,
            followups_sent=row["followups_sent"],
        )

    def appointment(self, appointment_id: str) -> Appointment | None:
        row = self.conn.execute(
            "SELECT * FROM appointments WHERE id = ?", (appointment_id,)
        ).fetchone()
        return self._appointment_from_row(row) if row else None

    def next_appointment(self, customer_id: str, after: datetime) -> Appointment | None:
        row = self.conn.execute(
            """SELECT * FROM appointments
               WHERE customer_id = ? AND starts_at >= ?
                 AND status IN ('booked', 'confirmed', 'rescheduled')
               ORDER BY starts_at LIMIT 1""",
            (customer_id, to_iso(after)),
        ).fetchone()
        return self._appointment_from_row(row) if row else None

    def appointments_between(self, start: datetime, end: datetime) -> list[Appointment]:
        rows = self.conn.execute(
            """SELECT * FROM appointments
               WHERE starts_at >= ? AND starts_at < ?
                 AND status IN ('booked', 'confirmed', 'rescheduled')
               ORDER BY starts_at""",
            (to_iso(start), to_iso(end)),
        ).fetchall()
        return [self._appointment_from_row(row) for row in rows]

    def appointments_needing_reminder(
        self, now: datetime, cutoff: datetime
    ) -> list[Appointment]:
        """Bookings inside the reminder window that have not been reminded yet."""
        rows = self.conn.execute(
            """SELECT * FROM appointments
               WHERE status = 'booked'
                 AND reminder_sent_at IS NULL
                 AND starts_at > ?
                 AND starts_at <= ?
               ORDER BY starts_at""",
            (to_iso(now), to_iso(cutoff)),
        ).fetchall()
        return [self._appointment_from_row(row) for row in rows]

    def all_appointments(self) -> list[Appointment]:
        rows = self.conn.execute(
            "SELECT * FROM appointments ORDER BY starts_at"
        ).fetchall()
        return [self._appointment_from_row(row) for row in rows]

    def appointments_due(self, now: datetime) -> list[Appointment]:
        """Unconfirmed bookings whose slot has already passed."""
        rows = self.conn.execute(
            """SELECT * FROM appointments
               WHERE status = 'booked' AND starts_at < ? ORDER BY starts_at""",
            (to_iso(now),),
        ).fetchall()
        return [self._appointment_from_row(row) for row in rows]

    # -- events (idempotency) ------------------------------------------------
    def record_event(self, event: Event) -> bool:
        """Return False when this event id has already been handled."""
        try:
            self.conn.execute(
                "INSERT INTO events (id, kind, phone, at, body) VALUES (?, ?, ?, ?, ?)",
                (event.id, event.kind.value, event.phone, to_iso(event.at), event.body),
            )
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    # -- messages ------------------------------------------------------------
    def record_message(self, message: Outbound, direction: str = "outbound") -> None:
        self.conn.execute(
            """INSERT INTO messages
               (to_phone, channel, body, intent, at, customer_id, appointment_id,
                provider_id, direction)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                message.to_phone,
                message.channel.value,
                message.body,
                message.intent,
                to_iso(message.at),
                message.customer_id,
                message.appointment_id,
                message.provider_id,
                direction,
            ),
        )
        self.conn.commit()

    def messages(self, phone: str | None = None) -> list[dict]:
        if phone:
            rows = self.conn.execute(
                "SELECT * FROM messages WHERE to_phone = ? ORDER BY at, id", (phone,)
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM messages ORDER BY at, id").fetchall()
        return [dict(row) for row in rows]

    def count_by_intent(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT intent, COUNT(*) AS n FROM messages GROUP BY intent"
        ).fetchall()
        return {row["intent"]: row["n"] for row in rows}

    # -- conversations -------------------------------------------------------
    def conversation(self, phone: str) -> dict:
        row = self.conn.execute(
            "SELECT * FROM conversations WHERE phone = ?", (phone,)
        ).fetchone()
        if row is None:
            return {
                "phone": phone,
                "state": ConversationState.NEW.value,
                "appointment_id": None,
                "slots": [],
                "last_outbound_at": None,
                "followups": 0,
            }
        data = dict(row)
        data["slots"] = json.loads(data["slots"] or "[]")
        return data

    def save_conversation(
        self,
        phone: str,
        state: ConversationState,
        appointment_id: str | None = None,
        slots: list[str] | None = None,
        last_outbound_at: datetime | None = None,
        followups: int = 0,
    ) -> None:
        self.conn.execute(
            """INSERT INTO conversations
               (phone, state, appointment_id, slots, last_outbound_at, followups, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(phone) DO UPDATE SET
                 state = excluded.state,
                 appointment_id = excluded.appointment_id,
                 slots = excluded.slots,
                 last_outbound_at = excluded.last_outbound_at,
                 followups = excluded.followups,
                 updated_at = excluded.updated_at""",
            (
                phone,
                state.value,
                appointment_id,
                json.dumps(slots or []),
                to_iso(last_outbound_at) if last_outbound_at else None,
                followups,
                to_iso(datetime.now()),
            ),
        )
        self.conn.commit()

    def conversations_awaiting(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM conversations WHERE state IN ('awaiting_reply', 'rescheduling')"
        ).fetchall()
        result = []
        for row in rows:
            data = dict(row)
            data["slots"] = json.loads(data["slots"] or "[]")
            result.append(data)
        return result
