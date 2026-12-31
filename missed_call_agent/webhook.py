"""HTTP entry point.

    GET  /health                     liveness
    GET  /dashboard                  the owner's read-only page
    GET  /webhooks/twilio/voice      Twilio answers a call: returns TwiML
    POST /webhooks/twilio/voice      Twilio reports how the call ended
    POST /webhooks/twilio/sms        an inbound text
    POST /webhooks/twilio/call-status  how an outbound escalation call ended
    GET  /webhooks/whatsapp          Meta's verification handshake
    POST /webhooks/whatsapp          inbound WhatsApp messages

Every inbound event carries the provider's own id and the store refuses a
duplicate, so a retried webhook cannot send a second message to a customer.
"""
from __future__ import annotations

import json
import os
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .adapters.twilio import TwilioVoice, TwilioVoiceCaller
from .adapters.whatsapp import WhatsAppCloud
from .config import Config
from .dashboard import render as render_dashboard
from .engine import Engine
from .models import Event, EventKind


class WebhookApp:
    def __init__(
        self,
        engine: Engine,
        config: Config | None = None,
        voice: TwilioVoice | None = None,
        whatsapp: WhatsAppCloud | None = None,
    ) -> None:
        self.engine = engine
        self.config = config or Config()
        self.voice = voice or TwilioVoice(self.config.business_name)
        self.whatsapp = whatsapp

    # -- helpers ------------------------------------------------------------
    def twilio_signature_ok(self, url: str, form: dict, signature: str) -> bool:
        token = self.config.twilio.get("auth_token", "")
        if not token:
            # No token configured means this is a local run with no Twilio account.
            return True
        return TwilioVoice.signature_is_valid(url, form, token, signature)

    def handle_voice_status(self, form: dict) -> int:
        event = TwilioVoice.parse_status_callback(form, now=datetime.now())
        if event is None:
            return 0
        return len(self.engine.ingest(event))

    def handle_sms(self, form: dict) -> int:
        body = form.get("Body", "")
        phone = form.get("From", "")
        if not (body and phone):
            return 0
        event = Event(
            id=f"sms-{form.get('MessageSid', phone)}",
            kind=EventKind.MESSAGE,
            phone=phone,
            at=datetime.now(),
            body=body,
        )
        return len(self.engine.ingest(event))

    def engine_event_kind(self):
        from .models import Event, EventKind

        return EventKind.MESSAGE

    def handle_call_status(self, form: dict) -> bool:
        """Twilio reports how an outbound call ended. Record it against the call."""
        provider_id = form.get("CallSid", "")
        if not provider_id:
            return False
        return self.engine.record_call_outcome(
            provider_id, TwilioVoiceCaller.outcome_from_callback(form)
        )

    def handle_whatsapp(self, payload: dict) -> int:
        handled = 0
        for event in WhatsAppCloud.parse_webhook(payload, now=datetime.now()):
            handled += len(self.engine.ingest(event))
        return handled

    def dashboard_html(self) -> str:
        data = self.engine.store.dashboard_data(datetime.now())
        return render_dashboard(data, self.config.business_name, datetime.now())


def make_handler(app: WebhookApp):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MissedCallAgent/0.4"

        def _send(self, status: int, body: str, content_type: str = "application/json") -> None:
            payload = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _json(self, status: int, payload: dict) -> None:
            self._send(status, json.dumps(payload))

        def _authorised_dashboard(self) -> bool:
            token = app.config.dashboard_token
            if not token:
                return True
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return query.get("token", [""])[0] == token

        def do_GET(self) -> None:  # noqa: N802 - http.server naming
            path = urllib.parse.urlparse(self.path).path
            if path == "/health":
                self._json(200, {"ok": True})
                return
            if path == "/dashboard":
                if not self._authorised_dashboard():
                    self._json(403, {"error": "dashboard token required"})
                    return
                self._send(200, app.dashboard_html(), "text/html; charset=utf-8")
                return
            if path == "/webhooks/twilio/voice":
                self._send(200, app.voice.twiml_greeting(), "application/xml")
                return
            if path == "/webhooks/whatsapp":
                query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                challenge = None
                if app.whatsapp is not None:
                    challenge = app.whatsapp.verify_challenge(
                        query.get("hub.mode", [""])[0],
                        query.get("hub.verify_token", [""])[0],
                        query.get("hub.challenge", [""])[0],
                    )
                if challenge is None:
                    self._json(403, {"error": "verification failed"})
                else:
                    self._send(200, challenge, "text/plain")
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urllib.parse.urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8", "replace")

            if path == "/webhooks/whatsapp":
                handled = app.handle_whatsapp(json.loads(raw or "{}"))
                self._json(200, {"handled": handled})
                return

            form = dict(urllib.parse.parse_qsl(raw))
            host = self.headers.get("Host", "")
            signature = self.headers.get("X-Twilio-Signature", "")
            url = f"https://{host}{path}"
            if not app.twilio_signature_ok(url, form, signature):
                self._json(403, {"error": "bad signature"})
                return

            if path == "/webhooks/twilio/voice":
                self._json(200, {"sent": app.handle_voice_status(form)})
                return
            if path == "/webhooks/twilio/sms":
                self._json(200, {"sent": app.handle_sms(form)})
                return
            if path == "/webhooks/twilio/call-status":
                self._json(200, {"handled": app.handle_call_status(form)})
                return
            self._json(404, {"error": "not found"})

        def log_message(self, fmt: str, *args) -> None:
            return

    return Handler


def serve(engine: Engine, config: Config | None = None) -> None:
    config = config or Config()
    whatsapp = None
    if config.messaging == "whatsapp":
        from .adapters.whatsapp import WhatsAppCloud

        whatsapp = WhatsAppCloud(
            config.whatsapp.get("token", ""),
            config.whatsapp.get("phone_number_id", ""),
            config.whatsapp.get("verify_token", ""),
        )
    app = WebhookApp(engine, config, whatsapp=whatsapp)
    server = ThreadingHTTPServer((config.host, config.port), make_handler(app))
    print(
        f"listening on http://{config.host}:{config.port} "
        f"(/health, /dashboard, /webhooks/twilio/voice, /webhooks/twilio/sms, /webhooks/whatsapp)"
    )
    server.serve_forever()
