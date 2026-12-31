"""Sending, with retries.

A provider outage should not lose a customer. Every outbound message is written
to the database first, then handed to the provider. If the provider fails, the
message stays in the queue with an attempt count and a next try time, backing off
exponentially with jitter so a burst of failures does not turn into a burst of
retries. After the last attempt it moves to the dead letter pile, which the
dashboard shows and a person can requeue.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta

from .adapters.base import MessengerError
from .models import Channel, Customer, Outbound


class ChannelRouter:
    """Picks the adapter for a channel.

    Text and voice have separate adapters because they are separate products at
    every provider, but everything above this line still sees one Messenger.
    """

    def __init__(self, default, voice=None) -> None:
        self.default = default
        self.voice = voice

    def supports(self, channel: Channel) -> bool:
        return channel is not Channel.VOICE or self.voice is not None

    def for_channel(self, channel: Channel):
        if channel is Channel.VOICE:
            if self.voice is None:
                raise MessengerError("no voice adapter is configured for VOICE_ESCALATION")
            return self.voice
        return self.default


class DeliveryService:
    def __init__(
        self,
        store,
        messenger,
        base_delay_seconds: int = 60,
        max_attempts: int = 5,
        max_delay_seconds: int = 3600,
        jitter_ratio: float = 0.2,
        rng: random.Random | None = None,
        voice=None,
    ) -> None:
        self.store = store
        self.messenger = messenger
        self.router = messenger if isinstance(messenger, ChannelRouter) else ChannelRouter(messenger, voice)
        self.base_delay_seconds = base_delay_seconds
        self.max_attempts = max_attempts
        self.max_delay_seconds = max_delay_seconds
        self.jitter_ratio = jitter_ratio
        self.rng = rng or random.Random()

    def backoff_seconds(self, attempts: int) -> int:
        """60, 120, 240, 480 ... capped, with up to 20 percent jitter on top."""
        raw = self.base_delay_seconds * (2 ** max(0, attempts - 1))
        capped = min(raw, self.max_delay_seconds)
        jitter = capped * self.jitter_ratio * self.rng.random()
        return int(min(capped + jitter, self.max_delay_seconds))

    def attempt(self, message_id: int, now: datetime | None = None) -> str:
        """Try one delivery. Returns 'sent', 'retry' or 'dead'."""
        now = now or datetime.now()
        row = self.store.message_by_id(message_id)
        if row is None:
            raise ValueError(f"message {message_id} does not exist")
        if row["direction"] != "outbound":
            return "sent"
        if row["status"] == "sent":
            return "sent"

        customer = self.store.customer_by_phone(row["to_phone"]) or Customer(
            id=row["customer_id"] or row["to_phone"],
            name=row["to_phone"],
            phone=row["to_phone"],
            channel=Channel(row["channel"]),
        )

        adapter = self.router.for_channel(Channel(row["channel"]))
        try:
            provider_id = adapter.send(
                customer, row["body"], idempotency_key=row["idempotency_key"] or ""
            )
        except Exception as exc:  # a provider error must never lose a customer
            attempts = int(row["attempts"]) + 1
            if attempts >= self.max_attempts:
                self.store.mark_dead(message_id, attempts, f"{type(exc).__name__}: {exc}")
                return "dead"
            retry_at = now + timedelta(seconds=self.backoff_seconds(attempts))
            self.store.mark_retry(message_id, attempts, retry_at, f"{type(exc).__name__}: {exc}")
            return "retry"

        self.store.mark_sent(message_id, provider_id, now)
        return "sent"

    def drain(self, now: datetime | None = None, limit: int = 50) -> dict:
        """Retry everything that is due. Safe to run from cron every minute."""
        now = now or datetime.now()
        results = {"sent": 0, "retry": 0, "dead": 0}
        for row in self.store.due_messages(now, limit=limit):
            outcome = self.attempt(int(row["id"]), now=now)
            results[outcome] += 1
        return results

    def send_now(self, message: Outbound) -> Outbound:
        """Queue a message and make the first delivery attempt.

        If this exact message already exists, its first result is returned and
        nothing is sent again. That is what makes a retried webhook, a retried
        job or two workers ticking at once harmless.
        """
        message_id = self.store.queue_message(message)
        stored = self.store.message_by_id(message_id) or {}
        if stored.get("status") == "sent":
            message.provider_id = stored.get("provider_id") or ""
            message.outcome = stored.get("outcome") or ""
            message.meta = dict(message.meta or {}, message_id=message_id, status="duplicate")
            return message

        outcome = self.attempt(message_id, now=message.at)
        stored = self.store.message_by_id(message_id) or {}
        message.provider_id = stored.get("provider_id") or ""
        message.meta = dict(message.meta or {}, message_id=message_id, status=outcome)
        return message
