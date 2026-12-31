"""The HTTP layer: payload translation, signature checks, the dashboard."""
from __future__ import annotations

import base64
import hashlib
import hmac
import unittest

from missed_call_agent.adapters.whatsapp import WhatsAppCloud
from missed_call_agent.config import Config
from missed_call_agent.adapters.console import ConsoleMessenger
from missed_call_agent.engine import Engine
from missed_call_agent.policy import Policy
from missed_call_agent.store import SQLiteStore
from missed_call_agent.webhook import WebhookApp


def build_app(env: dict | None = None) -> tuple[WebhookApp, SQLiteStore]:
    config = Config.from_env(env or {})
    store = SQLiteStore(":memory:")
    engine = Engine(store, Policy(business_name="Riverside Dental"), ConsoleMessenger(echo=False))
    whatsapp = None
    if config.messaging == "whatsapp":
        whatsapp = WhatsAppCloud(
            config.whatsapp["token"],
            config.whatsapp["phone_number_id"],
            config.whatsapp.get("verify_token", ""),
        )
    return WebhookApp(engine, config, whatsapp=whatsapp), store


class SmsWebhookTests(unittest.TestCase):
    def test_an_inbound_text_starts_a_conversation(self) -> None:
        app, store = build_app()
        sent = app.handle_sms(
            {"Body": "hi, do you do implants?", "From": "+919800000001", "MessageSid": "SM1"}
        )
        self.assertEqual(sent, 1)
        messages = store.messages()
        self.assertEqual(messages[0]["direction"], "inbound")
        self.assertEqual(messages[1]["direction"], "outbound")

    def test_the_same_message_id_is_handled_once(self) -> None:
        app, store = build_app()
        form = {"Body": "yes", "From": "+919800000001", "MessageSid": "SM1"}
        app.handle_sms(form)
        app.handle_sms(form)
        self.assertEqual(store.event_count(), 1)

    def test_a_callback_without_a_body_is_ignored(self) -> None:
        app, store = build_app()
        self.assertEqual(app.handle_sms({"From": "+919800000001"}), 0)
        self.assertEqual(store.event_count(), 0)


class SignatureTests(unittest.TestCase):
    def test_without_a_token_local_runs_are_allowed(self) -> None:
        app, _ = build_app({})
        self.assertTrue(app.twilio_signature_ok("https://x/y", {"From": "+91"}, ""))

    def test_a_bad_signature_is_refused_when_a_token_is_set(self) -> None:
        app, _ = build_app({"TWILIO_AUTH_TOKEN": "secret"})
        self.assertFalse(app.twilio_signature_ok("https://x/y", {"From": "+91"}, "nope"))

    def test_a_good_signature_is_accepted(self) -> None:
        app, _ = build_app({"TWILIO_AUTH_TOKEN": "secret"})
        url = "https://x/y"
        params = {"From": "+919800000001", "Body": "yes"}
        payload = url + "".join(f"{key}{params[key]}" for key in sorted(params))
        signature = base64.b64encode(
            hmac.new(b"secret", payload.encode(), hashlib.sha1).digest()
        ).decode()
        self.assertTrue(app.twilio_signature_ok(url, params, signature))


class VoiceWebhookTests(unittest.TestCase):
    def test_an_incoming_call_gets_twiml(self) -> None:
        app, _ = build_app()
        self.assertIn("<Response>", app.voice.twiml_greeting())

    def test_a_missed_call_status_starts_a_recovery(self) -> None:
        app, store = build_app()
        sent = app.handle_voice_status(
            {"CallStatus": "no-answer", "From": "+919800000001", "CallSid": "CA1"}
        )
        self.assertEqual(sent, 1)
        self.assertEqual(store.messages()[-1]["intent"], "missed_call_menu")

    def test_an_answered_call_sends_nothing(self) -> None:
        app, store = build_app()
        self.assertEqual(app.handle_voice_status({"CallStatus": "completed", "From": "+91"}), 0)
        self.assertEqual(store.messages(), [])


class WhatsAppWebhookTests(unittest.TestCase):
    def test_an_inbound_whatsapp_message_is_handled(self) -> None:
        app, store = build_app(
            {
                "MESSAGING_CHANNEL": "whatsapp",
                "WHATSAPP_TOKEN": "token",
                "WHATSAPP_PHONE_NUMBER_ID": "phone-id",
                "WHATSAPP_VERIFY_TOKEN": "verify-me",
            }
        )
        payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {"id": "w1", "from": "+919800000001", "type": "text",
                                     "text": {"body": "hello"}}
                                ]
                            }
                        }
                    ]
                }
            ]
        }
        self.assertEqual(app.handle_whatsapp(payload), 1)
        self.assertEqual(store.messages()[0]["direction"], "inbound")

    def test_the_verification_handshake(self) -> None:
        app, _ = build_app(
            {
                "MESSAGING_CHANNEL": "whatsapp",
                "WHATSAPP_TOKEN": "token",
                "WHATSAPP_PHONE_NUMBER_ID": "phone-id",
                "WHATSAPP_VERIFY_TOKEN": "verify-me",
            }
        )
        self.assertEqual(app.whatsapp.verify_challenge("subscribe", "verify-me", "42"), "42")
        self.assertIsNone(app.whatsapp.verify_challenge("subscribe", "other", "42"))


class DashboardTests(unittest.TestCase):
    def test_the_page_shows_todays_numbers(self) -> None:
        app, _ = build_app()
        app.handle_sms({"Body": "yes", "From": "+919800000001", "MessageSid": "SM1"})
        page = app.dashboard_html()
        self.assertIn("Riverside Dental", page)
        self.assertIn("Messages sent today", page)
        self.assertIn("Waiting on a reply", page)

    def test_the_page_is_read_only_html(self) -> None:
        app, _ = build_app()
        page = app.dashboard_html()
        self.assertTrue(page.strip().startswith("<!doctype html>"))
        self.assertNotIn("<form", page)


if __name__ == "__main__":
    unittest.main()


class CallStatusWebhookTests(unittest.TestCase):
    def setUp(self) -> None:
        from datetime import datetime, timedelta

        from missed_call_agent.adapters.console import ConsoleVoiceCaller
        from missed_call_agent.models import Appointment, Channel, Customer, Event, EventKind

        self.store = SQLiteStore(":memory:")
        self.caller = ConsoleVoiceCaller(echo=False)
        self.engine = Engine(
            self.store,
            Policy(business_name="Riverside Dental", max_followups=0),
            ConsoleMessenger(echo=False),
            voice=self.caller,
        )
        customer = self.store.upsert_customer(
            Customer(id="cus-1", name="Rohan Iyer", phone="+919800000001", channel=Channel.SMS)
        )
        start = datetime(2026, 12, 29, 9, 0)
        self.store.add_appointment(
            Appointment(
                id="apt-1",
                customer_id=customer.id,
                starts_at=start + timedelta(days=3),
                service="checkup",
            )
        )
        self.engine.ingest(
            Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=start)
        )
        self.engine.tick(start + timedelta(hours=4))
        self.app = WebhookApp(self.engine, Config.from_env({}))

    def test_a_reported_call_outcome_closes_the_loop(self) -> None:
        handled = self.app.handle_call_status({"CallSid": "console-call-1", "CallStatus": "no-answer"})
        self.assertTrue(handled)
        row = [row for row in self.store.messages() if row["channel"] == "voice"][0]
        self.assertEqual(row["outcome"], "no_answer")
        self.assertEqual(self.store.conversation("+919800000001")["state"], "lost")

    def test_a_form_without_a_call_id_is_ignored(self) -> None:
        self.assertFalse(self.app.handle_call_status({"CallStatus": "completed"}))
