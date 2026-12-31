"""The adapters used by the demo, the tests and a first dry run.

ConsoleMessenger prints, FileOutbox writes a line per message so a person can
send them by hand. Neither needs an account with anyone.
"""
from __future__ import annotations

import json

from ..models import Customer


class ConsoleMessenger:
    def __init__(self, echo: bool = True) -> None:
        self.echo = echo
        self.sent: list[tuple[str, str, str]] = []

    def send(self, customer: Customer, body: str, idempotency_key: str = "") -> str:
        self.sent.append((customer.phone, customer.channel.value, body))
        if self.echo:
            print(f"    -> [{customer.channel.value}] {customer.name}: {body}")
        return f"console-{len(self.sent)}"


class ConsoleVoiceCaller:
    """Places a call in the log instead of dialling.

    Used by the demo and the tests. The outcome a real provider would report is
    simulated, so the escalation path can be seen end to end with no account.
    """

    def __init__(self, echo: bool = True, simulated_outcome: str = "connected") -> None:
        self.echo = echo
        self.simulated_outcome = simulated_outcome
        self.calls: list[tuple[str, str]] = []

    def send(self, customer: Customer, body: str, idempotency_key: str = "") -> str:
        self.calls.append((customer.phone, body))
        if self.echo:
            print(f"    -> [voice call] {customer.name}: {body}")
        return f"console-call-{len(self.calls)}"

    def outcome_for(self, provider_id: str) -> str:
        return self.simulated_outcome


class FileOutbox:
    def __init__(self, path: str = "outbox.jsonl") -> None:
        self.path = path

    def send(self, customer: Customer, body: str, idempotency_key: str = "") -> str:
        record = {
            "to": customer.phone,
            "channel": customer.channel.value,
            "name": customer.name,
            "body": body,
            "idempotency_key": idempotency_key,
        }
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        return f"file-{customer.phone}"
