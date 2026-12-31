"""WhatsApp Cloud API.

Outbound text and template messages, and inbound webhook parsing for the reply
types a customer actually sends: plain text, a quick reply button, or a list
selection. Meta only delivers free text inside a 24 hour window unless the
business uses an approved template, which is why the adapter supports both.
"""
from __future__ import annotations

import json
from datetime import datetime

from ..models import Customer, Event, EventKind
from .base import MessengerError, Transport, parse_json, urllib_transport


class WhatsAppCloud:
    endpoint = "https://graph.facebook.com/v20.0/{phone_id}/messages"

    def __init__(
        self,
        token: str,
        phone_number_id: str,
        verify_token: str = "",
        template_name: str = "",
        transport: Transport | None = None,
    ) -> None:
        if not (token and phone_number_id):
            raise MessengerError(
                "WhatsAppCloud needs WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID"
            )
        self.token = token
        self.phone_number_id = phone_number_id
        self.verify_token = verify_token
        self.template_name = template_name
        self.transport = transport or urllib_transport

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    def _post(self, payload: dict) -> str:
        status, text = self.transport(
            self.endpoint.format(phone_id=self.phone_number_id),
            "POST",
            self._headers(),
            json.dumps(payload).encode(),
        )
        data = parse_json(text)
        if status >= 400 or not (data.get("messages") or []):
            error = (data.get("error") or {}).get("message") or text[:200]
            raise MessengerError(f"WhatsApp rejected the message ({status}): {error}")
        return str(data["messages"][0].get("id", ""))

    def send(self, customer: Customer, body: str, idempotency_key: str = "") -> str:
        return self._post(
            {
                "messaging_product": "whatsapp",
                "to": customer.phone,
                "type": "text",
                "text": {"body": body},
            }
        )

    @staticmethod
    def window_is_open(last_inbound_at, now, hours: int = 24) -> bool:
        """Meta allows free text only inside 24 hours of the customer's last message.

        Outside that window the agent has to use SMS or an approved template, so
        this is checked before every WhatsApp send rather than discovered when the
        provider rejects it.
        """
        if last_inbound_at is None:
            return False
        return (now - last_inbound_at).total_seconds() < hours * 3600

    def send_template(self, customer: Customer, variables: list[str] | None = None) -> str:
        if not self.template_name:
            raise MessengerError("no WHATSAPP_TEMPLATE_NAME configured")
        parameters = [{"type": "text", "text": value} for value in (variables or [])]
        return self._post(
            {
                "messaging_product": "whatsapp",
                "to": customer.phone,
                "type": "template",
                "template": {
                    "name": self.template_name,
                    "language": {"code": "en"},
                    "components": [{"type": "body", "parameters": parameters}],
                },
            }
        )

    def verify_challenge(self, mode: str, token: str, challenge: str) -> str | None:
        """Meta's webhook verification handshake."""
        if mode == "subscribe" and self.verify_token and token == self.verify_token:
            return challenge
        return None

    @staticmethod
    def parse_webhook(payload: dict, now: datetime | None = None) -> list[Event]:
        events: list[Event] = []
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                for message in change.get("value", {}).get("messages", []):
                    text = _message_text(message)
                    if text is None:
                        continue
                    events.append(
                        Event(
                            id=f"wa-{message.get('id', '')}",
                            kind=EventKind.MESSAGE,
                            phone=message.get("from", ""),
                            at=now or datetime.now(),
                            body=text,
                        )
                    )
        return events


def _message_text(message: dict) -> str | None:
    kind = message.get("type")
    if kind == "text":
        return (message.get("text") or {}).get("body", "")
    if kind == "button":
        return (message.get("button") or {}).get("text", "")
    if kind == "interactive":
        interactive = message.get("interactive") or {}
        reply = interactive.get("button_reply") or interactive.get("list_reply") or {}
        return reply.get("title", "")
    return None
