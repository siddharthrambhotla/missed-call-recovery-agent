"""The interface every provider adapter implements, and the HTTP helper they share.

Adapters take a transport function so tests can run them against a fake provider:
the same code path, no network, no keys.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Callable, Protocol

from ..models import Customer

# (url, method, headers, body) -> (status_code, response_text)
Transport = Callable[[str, str, dict, bytes | None], tuple[int, str]]


class MessengerError(RuntimeError):
    """A provider refused or failed a send. The retry queue handles it."""


class Messenger(Protocol):
    def send(self, customer: Customer, body: str, idempotency_key: str = "") -> str:
        """Deliver the message and return the provider's message id.

        The idempotency key is passed through to providers that accept one, so a
        retried POST is dropped at their end as well as ours.
        """


def urllib_transport(url: str, method: str, headers: dict, body: bytes | None) -> tuple[int, str]:
    request = urllib.request.Request(url, data=body, method=method)
    for key, value in headers.items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def parse_json(text: str) -> dict:
    try:
        return json.loads(text or "{}")
    except json.JSONDecodeError:
        return {}
