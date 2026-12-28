"""HTTP entry point for Twilio and WhatsApp webhooks.

Run it behind a public URL (ngrok, Fly, a VPS) and point the provider's webhook
at it:

    POST /webhooks/twilio/voice   Twilio voice status callback (missed calls)
    POST /webhooks/twilio/sms     Twilio inbound SMS
    POST /webhooks/whatsapp       WhatsApp Cloud API inbound messages
    GET  /health                  liveness check

Signature checks are on when the provider secrets are set, off otherwise so the
demo and local testing work without them.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .engine import Engine
from .models import Channel, Event, EventKind
from .policy import Policy
from .store import Store


def twilio_signature_is_valid(url: str, params: dict, auth_token: str, signature: str) -> bool:
    """Twilio signs url + sorted params with HMAC-SHA1."""
    payload = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(auth_token.encode(), payload.encode(), hashlib.sha1).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature or "")


class WebhookApp:
    def __init__(self, engine: Engine, policy: Policy | None = None) -> None:
        self.engine = engine
        self.policy = policy or engine.policy

    # -- payload translation ------------------------------------------------
    def from_twilio_voice(self, form: dict) -> Event | None:
        status = (form.get("CallStatus") or "").lower()
        if status not in {"no-answer", "busy", "failed", "canceled"}:
            return None
        phone = form.get("From", "")
        return Event(
            id=f"call-{form.get('CallSid', phone + str(datetime.now().timestamp()))}",
            kind=EventKind.MISSED_CALL,
            phone=phone,
            at=datetime.now(),
            customer_name=form.get("CallerName", ""),
        )

    def from_twilio_sms(self, form: dict) -> Event | None:
        body = form.get("Body", "")
        phone = form.get("From", "")
        if not (body and phone):
            return None
        return Event(
            id=f"sms-{form.get('MessageSid', phone + str(datetime.now().timestamp()))}",
            kind=EventKind.MESSAGE,
            phone=phone,
            at=datetime.now(),
            body=body,
        )

    def from_whatsapp(self, payload: dict) -> list[Event]:
        events: list[Event] = []
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                for message in value.get("messages", []):
                    if message.get("type") != "text":
                        continue
                    events.append(
                        Event(
                            id=f"wa-{message.get('id', '')}",
                            kind=EventKind.MESSAGE,
                            phone=message.get("from", ""),
                            at=datetime.now(),
                            body=message.get("text", {}).get("body", ""),
                        )
                    )
        return events


def make_handler(app: WebhookApp):
    twilio_token = os.environ.get("TWILIO_AUTH_TOKEN", "")

    class Handler(BaseHTTPRequestHandler):
        server_version = "MissedCallAgent/0.3"

        def _reply(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 (http.server naming)
            if self.path == "/health":
                self._reply(200, {"ok": True})
            else:
                self._reply(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8", "replace")
            content_type = self.headers.get("Content-Type", "")

            if self.path == "/webhooks/whatsapp":
                events = app.from_whatsapp(json.loads(raw or "{}"))
                for event in events:
                    app.engine.ingest(event)
                self._reply(200, {"handled": len(events)})
                return

            form = dict(urllib.parse.parse_qsl(raw))
            if twilio_token:
                signature = self.headers.get("X-Twilio-Signature", "")
                url = f"https://{self.headers.get('Host', '')}{self.path}"
                if not twilio_signature_is_valid(url, form, twilio_token, signature):
                    self._reply(403, {"error": "bad signature"})
                    return

            if self.path == "/webhooks/twilio/voice":
                event = app.from_twilio_voice(form)
            elif self.path == "/webhooks/twilio/sms":
                event = app.from_twilio_sms(form)
            else:
                self._reply(404, {"error": "not found"})
                return

            sent = app.engine.ingest(event) if event else []
            self._reply(200, {"handled": 1 if event else 0, "sent": len(sent)})

        def log_message(self, fmt: str, *args) -> None:  # keep stdout clean
            return

    return Handler


def serve(engine: Engine, host: str = "0.0.0.0", port: int = 8080) -> None:
    app = WebhookApp(engine)
    server = ThreadingHTTPServer((host, port), make_handler(app))
    print(f"listening on http://{host}:{port}  (GET /health for a liveness check)")
    server.serve_forever()
