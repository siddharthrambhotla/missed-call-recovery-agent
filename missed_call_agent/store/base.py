"""The store interface and every query the agent runs.

One implementation of the SQL, two drivers. Placeholders are written as {p} and
translated per dialect, and the schema uses only TEXT and INTEGER columns, so the
same statements work on SQLite and on Postgres without a second query layer.
"""
from __future__ import annotations

import json
from datetime import datetime

from ..models import (
    Appointment,
    AppointmentStatus,
    Channel,
    ConversationState,
    Customer,
    Event,
    Outbound,
    from_iso,
    to_iso,
)


class StoreError(RuntimeError):
    pass


class BaseStore:
    dialect = "base"
    placeholder = "?"

    # -- driver hooks --------------------------------------------------------
    def _sql(self, sql: str) -> str:
        return sql.replace("{p}", self.placeholder)

    def _cursor(self):
        raise NotImplementedError

    def _fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        cursor = self._cursor()
        cursor.execute(self._sql(sql), params)
        columns = [description[0] for description in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def _fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        rows = self._fetchall(sql, params)
        return rows[0] if rows else None

    def _execute(self, sql: str, params: tuple = ()) -> None:
        cursor = self._cursor()
        cursor.execute(self._sql(sql), params)
        self.conn.commit()

    def _insert_returning_id(self, sql: str, params: tuple = ()) -> int:
        cursor = self._cursor()
        cursor.execute(self._sql(sql), params)
        row = cursor.fetchone()
        self.conn.commit()
        return int(row[0])

    def close(self) -> None:
        self.conn.close()

    # -- customers -----------------------------------------------------------
    def upsert_customer(self, customer: Customer) -> Customer:
        self._execute(
            """INSERT INTO customers (id, name, phone, channel, opted_out)
               VALUES ({p}, {p}, {p}, {p}, {p})
               ON CONFLICT (phone) DO UPDATE SET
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
        return self.customer_by_phone(customer.phone)  # type: ignore[return-value]

    def _customer_from_row(self, row: dict) -> Customer:
        return Customer(
            id=row["id"],
            name=row["name"],
            phone=row["phone"],
            channel=Channel(row["channel"]),
            opted_out=bool(int(row["opted_out"])),
        )

    def customer_by_phone(self, phone: str) -> Customer | None:
        row = self._fetchone("SELECT * FROM customers WHERE phone = {p}", (phone,))
        return self._customer_from_row(row) if row else None

    def customer_by_id(self, customer_id: str) -> Customer | None:
        row = self._fetchone("SELECT * FROM customers WHERE id = {p}", (customer_id,))
        return self._customer_from_row(row) if row else None

    def set_opted_out(self, phone: str) -> None:
        self._execute("UPDATE customers SET opted_out = 1 WHERE phone = {p}", (phone,))

    # -- appointments --------------------------------------------------------
    def _appointment_from_row(self, row: dict) -> Appointment:
        return Appointment(
            id=row["id"],
            customer_id=row["customer_id"],
            starts_at=from_iso(row["starts_at"]),
            service=row["service"],
            status=AppointmentStatus(row["status"]),
            reminder_sent_at=from_iso(row["reminder_sent_at"]) if row["reminder_sent_at"] else None,
            followups_sent=int(row["followups_sent"]),
            external_event_id=row.get("external_event_id") or "",
        )

    def add_appointment(self, appointment: Appointment) -> Appointment:
        self._execute(
            """INSERT INTO appointments
               (id, customer_id, starts_at, service, status, reminder_sent_at,
                followups_sent, external_event_id)
               VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p}, {p})""",
            (
                appointment.id,
                appointment.customer_id,
                to_iso(appointment.starts_at),
                appointment.service,
                appointment.status.value,
                to_iso(appointment.reminder_sent_at) if appointment.reminder_sent_at else None,
                appointment.followups_sent,
                appointment.external_event_id or None,
            ),
        )
        return appointment

    def save_appointment(self, appointment: Appointment) -> None:
        self._execute(
            """UPDATE appointments
               SET starts_at = {p}, service = {p}, status = {p}, reminder_sent_at = {p},
                   followups_sent = {p}, external_event_id = {p}
               WHERE id = {p}""",
            (
                to_iso(appointment.starts_at),
                appointment.service,
                appointment.status.value,
                to_iso(appointment.reminder_sent_at) if appointment.reminder_sent_at else None,
                appointment.followups_sent,
                appointment.external_event_id or None,
                appointment.id,
            ),
        )

    def set_external_event(self, appointment_id: str, external_event_id: str) -> None:
        self._execute(
            "UPDATE appointments SET external_event_id = {p} WHERE id = {p}",
            (external_event_id, appointment_id),
        )

    def appointment(self, appointment_id: str) -> Appointment | None:
        row = self._fetchone("SELECT * FROM appointments WHERE id = {p}", (appointment_id,))
        return self._appointment_from_row(row) if row else None

    def next_appointment(self, customer_id: str, after: datetime) -> Appointment | None:
        row = self._fetchone(
            """SELECT * FROM appointments
               WHERE customer_id = {p} AND starts_at >= {p}
                 AND status IN ('booked', 'confirmed', 'rescheduled')
               ORDER BY starts_at LIMIT 1""",
            (customer_id, to_iso(after)),
        )
        return self._appointment_from_row(row) if row else None

    def appointments_between(self, start: datetime, end: datetime) -> list[Appointment]:
        rows = self._fetchall(
            """SELECT * FROM appointments
               WHERE starts_at >= {p} AND starts_at < {p}
                 AND status IN ('booked', 'confirmed', 'rescheduled')
               ORDER BY starts_at""",
            (to_iso(start), to_iso(end)),
        )
        return [self._appointment_from_row(row) for row in rows]

    def appointments_needing_reminder(self, now: datetime, cutoff: datetime) -> list[Appointment]:
        rows = self._fetchall(
            """SELECT * FROM appointments
               WHERE status = 'booked' AND reminder_sent_at IS NULL
                 AND starts_at > {p} AND starts_at <= {p}
               ORDER BY starts_at""",
            (to_iso(now), to_iso(cutoff)),
        )
        return [self._appointment_from_row(row) for row in rows]

    def appointments_due(self, now: datetime) -> list[Appointment]:
        """Unconfirmed bookings whose slot has already passed."""
        rows = self._fetchall(
            "SELECT * FROM appointments WHERE status = 'booked' AND starts_at < {p} ORDER BY starts_at",
            (to_iso(now),),
        )
        return [self._appointment_from_row(row) for row in rows]

    def all_appointments(self) -> list[Appointment]:
        rows = self._fetchall("SELECT * FROM appointments ORDER BY starts_at")
        return [self._appointment_from_row(row) for row in rows]

    # -- events (idempotency) ------------------------------------------------
    def record_event(self, event: Event) -> bool:
        """Return False when this event id has already been handled."""
        if self._fetchone("SELECT id FROM events WHERE id = {p}", (event.id,)):
            return False
        self._execute(
            "INSERT INTO events (id, kind, phone, at, body) VALUES ({p}, {p}, {p}, {p}, {p})",
            (event.id, event.kind.value, event.phone, to_iso(event.at), event.body),
        )
        return True

    def event_count(self) -> int:
        row = self._fetchone("SELECT COUNT(*) AS n FROM events")
        return int(row["n"]) if row else 0

    # -- messages and the retry queue ----------------------------------------
    def queue_message(self, message: Outbound, direction: str = "outbound") -> int:
        """Store an outbound message once.

        The idempotency key is the guard: a retry, a duplicate webhook or two
        workers ticking at the same second all compute the same key, and the
        second caller gets the first caller's row back instead of a new send.
        """
        if message.idempotency_key:
            existing = self._fetchone(
                "SELECT id FROM messages WHERE idempotency_key = {p}",
                (message.idempotency_key,),
            )
            if existing:
                return int(existing["id"])
        try:
            return self._insert_returning_id(
                """INSERT INTO messages
                   (to_phone, channel, body, intent, at, customer_id, appointment_id,
                    provider_id, direction, status, attempts, next_attempt_at,
                    idempotency_key, channel_requested, outcome)
                   VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p}, {p}, {p}, {p}, {p}, {p},
                           {p}, {p}, {p})
                   RETURNING id""",
                (
                    message.to_phone,
                    message.channel.value,
                    message.body,
                    message.intent,
                    to_iso(message.at),
                    message.customer_id,
                    message.appointment_id,
                    message.provider_id or None,
                    direction,
                    "queued" if direction == "outbound" else "received",
                    0,
                    to_iso(message.at) if direction == "outbound" else None,
                    message.idempotency_key or None,
                    message.channel_requested or None,
                    message.outcome or None,
                ),
            )
        except Exception:
            # Two writers raced on the same key. The row exists; return it.
            existing = self._fetchone(
                "SELECT id FROM messages WHERE idempotency_key = {p}",
                (message.idempotency_key,),
            )
            if existing:
                return int(existing["id"])
            raise

    def message_by_provider_id(self, provider_id: str) -> dict | None:
        if not provider_id:
            return None
        return self._fetchone(
            "SELECT * FROM messages WHERE provider_id = {p} ORDER BY id DESC LIMIT 1",
            (provider_id,),
        )

    def set_outcome(self, message_id: int, outcome: str) -> None:
        self._execute(
            "UPDATE messages SET outcome = {p} WHERE id = {p}", (outcome, message_id)
        )

    def last_inbound_at(self, phone: str) -> datetime | None:
        """When this customer last wrote in, which is what the WhatsApp window turns on."""
        row = self._fetchone(
            """SELECT MAX(at) AS last_at FROM messages
               WHERE to_phone = {p} AND direction = 'inbound'""",
            (phone,),
        )
        if not row or not row["last_at"]:
            return None
        return from_iso(row["last_at"])

    def message_by_id(self, message_id: int) -> dict | None:
        return self._fetchone("SELECT * FROM messages WHERE id = {p}", (message_id,))

    def mark_sent(self, message_id: int, provider_id: str, sent_at: datetime) -> None:
        self._execute(
            """UPDATE messages SET status = 'sent', provider_id = {p}, sent_at = {p},
                   last_error = NULL WHERE id = {p}""",
            (provider_id, to_iso(sent_at), message_id),
        )

    def mark_retry(
        self, message_id: int, attempts: int, next_attempt_at: datetime, error: str
    ) -> None:
        self._execute(
            """UPDATE messages SET status = 'failed', attempts = {p}, next_attempt_at = {p},
                   last_error = {p} WHERE id = {p}""",
            (attempts, to_iso(next_attempt_at), error[:500], message_id),
        )

    def mark_dead(self, message_id: int, attempts: int, error: str) -> None:
        self._execute(
            """UPDATE messages SET status = 'dead', attempts = {p}, next_attempt_at = NULL,
                   last_error = {p} WHERE id = {p}""",
            (attempts, error[:500], message_id),
        )

    def due_messages(self, now: datetime, limit: int = 50) -> list[dict]:
        return self._fetchall(
            """SELECT * FROM messages
               WHERE direction = 'outbound' AND status = 'failed' AND next_attempt_at <= {p}
               ORDER BY next_attempt_at LIMIT {p}""",
            (to_iso(now), limit),
        )

    def messages(self, phone: str | None = None) -> list[dict]:
        if phone:
            return self._fetchall(
                "SELECT * FROM messages WHERE to_phone = {p} ORDER BY at, id", (phone,)
            )
        return self._fetchall("SELECT * FROM messages ORDER BY at, id")

    def count_by_intent(self) -> dict[str, int]:
        rows = self._fetchall(
            "SELECT intent, COUNT(*) AS n FROM messages WHERE direction = 'outbound' GROUP BY intent"
        )
        return {row["intent"]: int(row["n"]) for row in rows}

    def dead_letters(self, limit: int = 20) -> list[dict]:
        return self._fetchall(
            "SELECT * FROM messages WHERE status = 'dead' ORDER BY at DESC LIMIT {p}", (limit,)
        )

    def requeue_dead(self, message_id: int, now: datetime) -> None:
        self._execute(
            """UPDATE messages SET status = 'failed', attempts = 0, next_attempt_at = {p}
               WHERE id = {p}""",
            (to_iso(now), message_id),
        )

    # -- conversations -------------------------------------------------------
    def conversation(self, phone: str) -> dict:
        row = self._fetchone("SELECT * FROM conversations WHERE phone = {p}", (phone,))
        if row is None:
            return {
                "phone": phone,
                "state": ConversationState.NEW.value,
                "appointment_id": None,
                "slots": [],
                "last_outbound_at": None,
                "followups": 0,
            }
        row["slots"] = json.loads(row["slots"] or "[]")
        return row

    def save_conversation(
        self,
        phone: str,
        state: ConversationState,
        appointment_id: str | None = None,
        slots: list[str] | None = None,
        last_outbound_at: datetime | None = None,
        followups: int = 0,
    ) -> None:
        self._execute(
            """INSERT INTO conversations
               (phone, state, appointment_id, slots, last_outbound_at, followups, updated_at)
               VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p})
               ON CONFLICT (phone) DO UPDATE SET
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

    def conversations_awaiting(self) -> list[dict]:
        rows = self._fetchall(
            "SELECT * FROM conversations WHERE state IN ('awaiting_reply', 'rescheduling')"
        )
        for row in rows:
            row["slots"] = json.loads(row["slots"] or "[]")
        return rows

    # -- dashboard -----------------------------------------------------------
    def dashboard_data(self, now: datetime) -> dict:
        day_start = now.replace(hour=0, minute=0, second=0)
        counts = self._fetchall(
            """SELECT status, COUNT(*) AS n FROM messages
               WHERE direction = 'outbound' AND at >= {p} GROUP BY status""",
            (to_iso(day_start),),
        )
        sent_today = sum(int(row["n"]) for row in counts if row["status"] == "sent")
        failed_today = sum(int(row["n"]) for row in counts if row["status"] == "failed")
        dead_today = sum(int(row["n"]) for row in counts if row["status"] == "dead")

        open_conversations = self._fetchall(
            """SELECT c.phone, c.state, c.updated_at, cu.name
               FROM conversations c LEFT JOIN customers cu ON cu.phone = c.phone
               WHERE c.state IN ('awaiting_reply', 'rescheduling')
               ORDER BY c.updated_at DESC LIMIT 25"""
        )
        todays_bookings = self._fetchall(
            """SELECT a.*, cu.name, cu.phone FROM appointments a
               LEFT JOIN customers cu ON cu.id = a.customer_id
               WHERE a.starts_at >= {p} AND a.starts_at < {p} ORDER BY a.starts_at""",
            (to_iso(day_start), to_iso(day_start.replace(hour=23, minute=59, second=59))),
        )
        recent = self._fetchall(
            """SELECT m.*, cu.name FROM messages m
               LEFT JOIN customers cu ON cu.id = m.customer_id
               WHERE m.at >= {p} ORDER BY m.at DESC, m.id DESC LIMIT 25""",
            (to_iso(day_start),),
        )
        recovered = self._fetchall(
            """SELECT status, COUNT(*) AS n FROM appointments
               WHERE status IN ('confirmed', 'rescheduled') GROUP BY status"""
        )
        status_counts = {row["status"]: int(row["n"]) for row in recovered}
        return {
            "sent_today": sent_today,
            "failed_today": failed_today,
            "dead_today": dead_today,
            "confirmed_total": status_counts.get("confirmed", 0),
            "rescheduled_total": status_counts.get("rescheduled", 0),
            "open_conversations": open_conversations,
            "todays_bookings": todays_bookings,
            "recent_messages": recent,
            "dead_letters": self.dead_letters(),
        }
