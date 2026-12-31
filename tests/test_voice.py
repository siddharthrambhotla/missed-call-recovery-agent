"""Voice escalation: the call after the last nudge, and what comes back from it."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta

from missed_call_agent.adapters.console import ConsoleMessenger, ConsoleVoiceCaller
from missed_call_agent.adapters.twilio import TwilioVoiceCaller
from missed_call_agent.engine import Engine
from missed_call_agent.models import (
    Appointment,
    Channel,
    ConversationState,
    Customer,
    Event,
    EventKind,
)
from missed_call_agent.policy import Policy
from missed_call_agent.store import SQLiteStore

NOW = datetime(2026, 12, 29, 9, 0)


def build(voice=True, escalation=True, max_followups=2):
    store = SQLiteStore(":memory:")
    policy = Policy(business_name="Test Clinic", followup_delay_hours=3,
                    max_followups=max_followups, voice_escalation=escalation)
    caller = ConsoleVoiceCaller(echo=False) if voice else None
    engine = Engine(store, policy, ConsoleMessenger(echo=False), voice=caller)
    customer = store.upsert_customer(
        Customer(id="cus-1", name="Priya Nair", phone="+919800000001", channel=Channel.SMS)
    )
    return engine, store, caller, customer


def run_to_escalation(engine, store, customer, with_booking=True):
    if with_booking:
        store.add_appointment(
            Appointment(
                id="apt-1",
                customer_id=customer.id,
                starts_at=NOW + timedelta(days=3),
                service="cleaning",
            )
        )
    engine.ingest(Event(id="ev-1", kind=EventKind.MISSED_CALL, phone=customer.phone, at=NOW))
    moment = NOW
    # Three ticks inside opening hours: two nudges, then the call.
    for hour in (12, 15, 18):
        moment = NOW.replace(hour=hour)
        engine.tick(moment)
    return moment


class EscalationTests(unittest.TestCase):
    def test_a_call_is_placed_after_the_last_nudge(self) -> None:
        engine, store, caller, customer = build()
        run_to_escalation(engine, store, customer)

        self.assertEqual(len(caller.calls), 1)
        self.assertEqual(caller.calls[0][0], customer.phone)
        self.assertIn("Test Clinic", caller.calls[0][1])

        conversation = store.conversation(customer.phone)
        self.assertEqual(conversation["state"], ConversationState.VOICE_ESCALATED.value)

        voice_rows = [row for row in store.messages() if row["channel"] == "voice"]
        self.assertEqual(len(voice_rows), 1)
        self.assertEqual(voice_rows[0]["intent"], "voice_escalation")
        self.assertEqual(voice_rows[0]["status"], "sent")

    def test_the_script_names_the_booking(self) -> None:
        engine, store, caller, customer = build()
        run_to_escalation(engine, store, customer)
        script = caller.calls[0][1]
        self.assertIn("cleaning", script)
        self.assertIn("Jan", script)
        self.assertIn("call us back", script.lower())

    def test_a_caller_without_a_booking_gets_the_other_script(self) -> None:
        engine, store, caller, customer = build()
        run_to_escalation(engine, store, customer, with_booking=False)
        self.assertIn("We missed your call", caller.calls[0][1])

    def test_without_voice_the_booking_is_written_off_as_before(self) -> None:
        engine, store, caller, customer = build(voice=False)
        run_to_escalation(engine, store, customer)
        self.assertEqual(store.conversation(customer.phone)["state"], ConversationState.LOST.value)
        self.assertEqual([row for row in store.messages() if row["channel"] == "voice"], [])

    def test_the_switch_turns_escalation_off(self) -> None:
        engine, store, caller, customer = build(escalation=False)
        run_to_escalation(engine, store, customer)
        self.assertEqual(caller.calls, [])
        self.assertEqual(store.conversation(customer.phone)["state"], ConversationState.LOST.value)

    def test_the_call_happens_once(self) -> None:
        engine, store, caller, customer = build()
        moment = run_to_escalation(engine, store, customer)
        engine.tick(moment + timedelta(hours=3))
        self.assertEqual(len(caller.calls), 1)


class OutcomeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine, self.store, self.caller, self.customer = build()
        run_to_escalation(self.engine, self.store, self.customer)
        self.provider_id = self.caller.calls and "console-call-1"

    def test_an_unanswered_call_writes_the_booking_off(self) -> None:
        self.assertTrue(self.engine.record_call_outcome(self.provider_id, "no_answer"))
        self.assertEqual(
            self.store.conversation(self.customer.phone)["state"], ConversationState.LOST.value
        )
        row = [row for row in self.store.messages() if row["channel"] == "voice"][0]
        self.assertEqual(row["outcome"], "no_answer")

    def test_voicemail_also_writes_it_off(self) -> None:
        self.engine.record_call_outcome(self.provider_id, "voicemail")
        self.assertEqual(
            self.store.conversation(self.customer.phone)["state"], ConversationState.LOST.value
        )

    def test_a_connected_call_leaves_the_conversation_open(self) -> None:
        self.engine.record_call_outcome(self.provider_id, "connected")
        self.assertEqual(
            self.store.conversation(self.customer.phone)["state"],
            ConversationState.VOICE_ESCALATED.value,
        )
        row = [row for row in self.store.messages() if row["channel"] == "voice"][0]
        self.assertEqual(row["outcome"], "connected")

    def test_an_unknown_call_id_is_ignored(self) -> None:
        self.assertFalse(self.engine.record_call_outcome("nope", "connected"))

    def test_a_text_message_id_is_not_a_call(self) -> None:
        message = [row for row in self.store.messages() if row["channel"] == "sms"][-1]
        self.assertFalse(self.engine.record_call_outcome(message["provider_id"], "connected"))


class TwilioCallerTests(unittest.TestCase):
    class FakeTransport:
        def __init__(self, status=201, body='{"sid": "CA123"}'):
            self.status = status
            self.body = body
            self.calls = []

        def __call__(self, url, method, headers, body):
            self.calls.append({"url": url, "method": method, "headers": headers, "body": body})
            return self.status, self.body

    def caller(self, **kwargs):
        transport = self.FakeTransport(**kwargs)
        return TwilioVoiceCaller(
            "AC1", "token", "+15550000001", "https://agent.example.com/webhooks/twilio/call-status",
            transport=transport,
        ), transport

    def test_the_call_request_is_built_correctly(self) -> None:
        caller, transport = self.caller()
        customer = Customer(id="c1", name="Priya", phone="+919800000001")
        self.assertEqual(caller.send(customer, "hello there", "key-1"), "CA123")

        call = transport.calls[0]
        body = call["body"].decode()
        self.assertIn("Calls.json", call["url"])
        self.assertIn("To=%2B919800000001", body)
        self.assertIn("Twiml=", body)
        self.assertIn("StatusCallback=", body)
        self.assertEqual(call["headers"]["Idempotency-Key"], "key-1")

    def test_the_twiml_says_the_script_and_hangs_up(self) -> None:
        caller, _ = self.caller()
        xml = caller.twiml_for("Hello & welcome")
        self.assertTrue(xml.startswith("<?xml"))
        self.assertIn("<Say>Hello &amp; welcome</Say>", xml)
        self.assertIn("<Hangup/>", xml)

    def test_a_rejected_call_raises(self) -> None:
        from missed_call_agent.adapters.base import MessengerError

        caller, _ = self.caller(status=400, body=json.dumps({"message": "bad number"}))
        customer = Customer(id="c1", name="Priya", phone="+919800000001")
        with self.assertRaises(MessengerError):
            caller.send(customer, "hello")

    def test_missing_credentials_fail_at_construction(self) -> None:
        from missed_call_agent.adapters.base import MessengerError

        with self.assertRaises(MessengerError):
            TwilioVoiceCaller("", "", "")

    def test_call_status_maps_to_outcomes(self) -> None:
        cases = [
            ({"CallStatus": "completed", "AnsweredBy": "human"}, "connected"),
            ({"CallStatus": "completed", "AnsweredBy": "machine_start"}, "voicemail"),
            ({"CallStatus": "no-answer"}, "no_answer"),
            ({"CallStatus": "busy"}, "no_answer"),
            ({"CallStatus": "failed"}, "failed"),
            ({"CallStatus": "weird"}, "unknown"),
        ]
        for form, expected in cases:
            self.assertEqual(TwilioVoiceCaller.outcome_from_callback(form), expected, form)


if __name__ == "__main__":
    unittest.main()
