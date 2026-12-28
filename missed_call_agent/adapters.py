"""Provider adapters.

The engine only knows the Messenger interface. These adapters are the only
place that talks to a paid provider, and each one reads its credentials from
the environment so a buyer's keys never live in the repository.

Nothing here is required to run the demo: ConsoleMessenger is the default.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.parse
import urllib.request

from .models import Customer


class MessengerError(RuntimeError):
    pass


class ConsoleMessenger:
    """Writes messages to stdout. Used by the demo and by tests."""

    def __init__(self, echo: bool = True) -> None:
        self.echo = echo
        self.sent: list[tuple[str, str, str]] = []

    def send(self, customer: Customer, body: str) -> str:
        self.sent.append((customer.phone, customer.channel.value, body))
        if self.echo:
            print(f"    -> [{customer.channel.value}] {customer.name}: {body}")
        return f"console-{len(self.sent)}"


class FileOutbox:
    """Writes every message to a file, one JSON object per line.

    Handy for a business that wants the agent to draft messages while a person
    sends them, or for replaying a day of conversations in a demo.
    """

    def __init__(self, path: str) -> None:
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


class TwilioSMS:
    """SMS through Twilio's REST API, using only the standard library.

    Env: TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER
    """

    endpoint = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"

    def __init__(
        self,
        account_sid: str | None = None,
        auth_token: str | None = None,
        from_number: str | None = None,
    ) -> None:
        self.account_sid = account_sid or os.environ.get("TWILIO_ACCOUNT_SID", "")
        self.auth_token = auth_token or os.environ.get("TWILIO_AUTH_TOKEN", "")
        self.from_number = from_number or os.environ.get("TWILIO_FROM_NUMBER", "")
        if not (self.account_sid and self.auth_token and self.from_number):
            raise MessengerError(
                "TwilioSMS needs TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and "
                "TWILIO_FROM_NUMBER in the environment."
            )

    def send(self, customer: Customer, body: str) -> str:
        payload = urllib.parse.urlencode(
            {"To": customer.phone, "From": self.from_number, "Body": body}
        ).encode()
        request = urllib.request.Request(
            self.endpoint.format(sid=self.account_sid), data=payload, method="POST"
        )
        credentials = base64.b64encode(
            f"{self.account_sid}:{self.auth_token}".encode()
        ).decode()
        request.add_header("Authorization", f"Basic {credentials}")
        request.add_header("Content-Type", "application/x-www-form-urlencoded")
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read().decode())
        return data.get("sid", "")


class WhatsAppCloud:
    """WhatsApp messages through Meta's Cloud API.

    Env: WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID
    """

    endpoint = "https://graph.facebook.com/v20.0/{phone_id}/messages"

    def __init__(
        self, token: str | None = None, phone_number_id: str | None = None
    ) -> None:
        self.token = token or os.environ.get("WHATSAPP_TOKEN", "")
        self.phone_number_id = phone_number_id or os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
        if not (self.token and self.phone_number_id):
            raise MessengerError(
                "WhatsAppCloud needs WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID."
            )

    def send(self, customer: Customer, body: str) -> str:
        payload = json.dumps(
            {
                "messaging_product": "whatsapp",
                "to": customer.phone,
                "type": "text",
                "text": {"body": body},
            }
        ).encode()
        request = urllib.request.Request(
            self.endpoint.format(phone_id=self.phone_number_id),
            data=payload,
            method="POST",
        )
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read().decode())
        messages = data.get("messages") or [{}]
        return messages[0].get("id", "")


def build_messenger(channel: str) -> object:
    """Pick the adapter for a channel name, falling back to the console."""
    channel = (channel or "console").lower()
    if channel == "twilio":
        return TwilioSMS()
    if channel == "whatsapp":
        return WhatsAppCloud()
    return ConsoleMessenger()
