"""Adapters against a fake provider: the real request building, no network."""
from __future__ import annotations

import json
import unittest

from missed_call_agent.adapters import (
    ConsoleMessenger,
    FileOutbox,
    MessengerError,
    TwilioSMS,
    TwilioVoice,
    WhatsAppCloud,
    build_messenger,
)
from missed_call_agent.adapters.twilio import MISSED_CALL_STATUSES
from missed_call_agent.config import Config
from missed_call_agent.models import Channel, Customer

CUSTOMER = Customer(id="cus-1", name="Priya", phone="+919800000001", channel=Channel.SMS)


class FakeTransport:
    def __init__(self, responses: list[tuple[int, str]] | None = None) -> None:
        self.responses = responses or [(200, "{}")]
        self.calls: list[dict] = []

    def __call__(self, url, method, headers, body):
        self.calls.append({"url": url, "method": method, "headers": headers, "body": body})
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


class TwilioSMSTests(unittest.TestCase):
    def test_a_successful_send_builds_the_right_request(self) -> None:
        transport = FakeTransport([(201, json.dumps({"sid": "SM123"}))])
        sms = TwilioSMS("AC123", "token", "+15550000001", transport=transport)
        self.assertEqual(sms.send(CUSTOMER, "see you tomorrow"), "SM123")
        call = transport.calls[0]
        self.assertIn("AC123", call["url"])
        self.assertEqual(call["method"], "POST")
        self.assertIn("Authorization", call["headers"])
        body = call["body"].decode()
        self.assertIn("To=%2B919800000001", body)
        self.assertIn("Body=see+you+tomorrow", body)

    def test_a_rejected_send_raises_so_the_queue_can_retry(self) -> None:
        transport = FakeTransport([(400, json.dumps({"message": "bad number"}))])
        sms = TwilioSMS("AC123", "token", "+15550000001", transport=transport)
        with self.assertRaises(MessengerError) as raised:
            sms.send(CUSTOMER, "hello")
        self.assertIn("bad number", str(raised.exception))

    def test_missing_credentials_fail_at_construction(self) -> None:
        with self.assertRaises(MessengerError):
            TwilioSMS("", "", "")


class TwilioVoiceTests(unittest.TestCase):
    def test_twiml_greeting_is_valid_xml_with_the_business_name(self) -> None:
        voice = TwilioVoice("Riverside Dental")
        xml = voice.twiml_greeting()
        self.assertTrue(xml.startswith("<?xml"))
        self.assertIn("Riverside Dental", xml)
        self.assertIn("<Say>", xml)

    def test_twiml_can_forward_to_a_person(self) -> None:
        xml = TwilioVoice("Riverside Dental", forward_to="+15550000009").twiml_greeting()
        self.assertIn("<Dial>+15550000009</Dial>", xml)

    def test_a_missed_call_becomes_an_event(self) -> None:
        event = TwilioVoice.parse_status_callback(
            {"CallStatus": "no-answer", "From": "+919800000001", "CallSid": "CA1"}
        )
        self.assertEqual(event.phone, "+919800000001")
        self.assertEqual(event.id, "call-CA1")

    def test_an_answered_call_is_not_a_missed_call(self) -> None:
        self.assertIsNone(
            TwilioVoice.parse_status_callback({"CallStatus": "completed", "From": "+919800000001"})
        )

    def test_every_failure_status_counts(self) -> None:
        for status in MISSED_CALL_STATUSES:
            self.assertIsNotNone(
                TwilioVoice.parse_status_callback({"CallStatus": status, "From": "+919800000001"})
            )

    def test_a_callback_without_a_caller_is_ignored(self) -> None:
        self.assertIsNone(TwilioVoice.parse_status_callback({"CallStatus": "no-answer"}))

    def test_signature_validation(self) -> None:
        import base64
        import hashlib
        import hmac

        url = "https://agent.example.com/webhooks/twilio/sms"
        params = {"From": "+919800000001", "Body": "yes"}
        token = "secret"
        payload = url + "".join(f"{key}{params[key]}" for key in sorted(params))
        signature = base64.b64encode(
            hmac.new(token.encode(), payload.encode(), hashlib.sha1).digest()
        ).decode()

        self.assertTrue(TwilioVoice.signature_is_valid(url, params, token, signature))
        self.assertFalse(TwilioVoice.signature_is_valid(url, params, token, "wrong"))
        self.assertFalse(TwilioVoice.signature_is_valid(url, params, token, ""))
        self.assertFalse(TwilioVoice.signature_is_valid(url, params, "other-token", signature))


class WhatsAppTests(unittest.TestCase):
    def test_a_text_message_is_sent(self) -> None:
        transport = FakeTransport([(200, json.dumps({"messages": [{"id": "wamid.1"}]}))])
        client = WhatsAppCloud("token", "phone-id", transport=transport)
        self.assertEqual(client.send(CUSTOMER, "hello"), "wamid.1")
        payload = json.loads(transport.calls[0]["body"])
        self.assertEqual(payload["to"], "+919800000001")
        self.assertEqual(payload["text"]["body"], "hello")
        self.assertEqual(transport.calls[0]["headers"]["Authorization"], "Bearer token")

    def test_a_template_message_is_sent_when_configured(self) -> None:
        transport = FakeTransport([(200, json.dumps({"messages": [{"id": "wamid.2"}]}))])
        client = WhatsAppCloud("token", "phone-id", template_name="appointment_reminder", transport=transport)
        client.send_template(CUSTOMER, ["Priya", "10:00"])
        payload = json.loads(transport.calls[0]["body"])
        self.assertEqual(payload["type"], "template")
        self.assertEqual(payload["template"]["name"], "appointment_reminder")
        self.assertEqual(len(payload["template"]["components"][0]["parameters"]), 2)

    def test_a_template_is_required_for_template_sends(self) -> None:
        client = WhatsAppCloud("token", "phone-id", transport=FakeTransport())
        with self.assertRaises(MessengerError):
            client.send_template(CUSTOMER)

    def test_an_error_response_raises(self) -> None:
        transport = FakeTransport([(400, json.dumps({"error": {"message": "invalid recipient"}}))])
        client = WhatsAppCloud("token", "phone-id", transport=transport)
        with self.assertRaises(MessengerError):
            client.send(CUSTOMER, "hello")

    def test_the_webhook_challenge_is_echoed_only_for_the_right_token(self) -> None:
        client = WhatsAppCloud("token", "phone-id", verify_token="verify-me")
        self.assertEqual(client.verify_challenge("subscribe", "verify-me", "1234"), "1234")
        self.assertIsNone(client.verify_challenge("subscribe", "wrong", "1234"))

    def test_inbound_text_button_and_list_replies_are_all_understood(self) -> None:
        payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {"id": "w1", "from": "+919800000001", "type": "text",
                                     "text": {"body": "yes"}},
                                    {"id": "w2", "from": "+919800000001", "type": "button",
                                     "button": {"text": "Confirm"}},
                                    {"id": "w3", "from": "+919800000001", "type": "interactive",
                                     "interactive": {"list_reply": {"title": "2"}}},
                                    {"id": "w4", "from": "+919800000001", "type": "image"},
                                ]
                            }
                        }
                    ]
                }
            ]
        }
        events = WhatsAppCloud.parse_webhook(payload)
        self.assertEqual([event.body for event in events], ["yes", "Confirm", "2"])
        self.assertEqual(events[0].id, "wa-w1")


class RegistryTests(unittest.TestCase):
    def test_the_console_is_the_default(self) -> None:
        self.assertIsInstance(build_messenger(Config()), ConsoleMessenger)

    def test_a_file_outbox_is_selected_by_name(self) -> None:
        config = Config(messaging="file", outbox_path="/tmp/outbox.jsonl")
        self.assertIsInstance(build_messenger(config), FileOutbox)

    def test_an_unknown_channel_is_rejected(self) -> None:
        with self.assertRaises(MessengerError):
            build_messenger(Config(messaging="carrier-pigeon"))

    def test_twilio_is_built_from_the_environment(self) -> None:
        config = Config.from_env(
            {
                "MESSAGING_CHANNEL": "twilio",
                "TWILIO_ACCOUNT_SID": "AC1",
                "TWILIO_AUTH_TOKEN": "token",
                "TWILIO_FROM_NUMBER": "+15550000001",
            }
        )
        self.assertIsInstance(build_messenger(config), TwilioSMS)


if __name__ == "__main__":
    unittest.main()
