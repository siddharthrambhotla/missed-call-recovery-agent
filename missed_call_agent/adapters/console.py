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

    def send(self, customer: Customer, body: str) -> str:
        self.sent.append((customer.phone, customer.channel.value, body))
        if self.echo:
            print(f"    -> [{customer.channel.value}] {customer.name}: {body}")
        return f"console-{len(self.sent)}"


class FileOutbox:
    def __init__(self, path: str = "outbox.jsonl") -> None:
        self.path = path

    def send(self, customer: Customer, body: str) -> str:
        record = {
            "to": customer.phone,
            "channel": customer.channel.value,
            "name": customer.name,
            "body": body,
        }
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        return f"file-{customer.phone}"
