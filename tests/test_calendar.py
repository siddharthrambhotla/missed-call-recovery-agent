"""Calendars: the local diary and Google Calendar against a fake Google."""
from __future__ import annotations

import json
import unittest
from datetime import datetime

from missed_call_agent.calendar import (
    CalendarError,
    GoogleCalendar,
    LocalCalendar,
    build_calendar,
)
from missed_call_agent.calendar.oauth import authorization_url, exchange_code
from missed_call_agent.config import Config
from missed_call_agent.models import Appointment, Channel, Customer
from missed_call_agent.store import SQLiteStore

CUSTOMER = Customer(id="cus-1", name="Priya", phone="+919800000001", channel=Channel.SMS)


class FakeTransport:
    def __init__(self, responses: list[tuple[int, str]]) -> None:
        self.responses = responses
        self.calls: list[dict] = []

    def __call__(self, url, method, headers, body):
        self.calls.append({"url": url, "method": method, "headers": headers, "body": body})
        return self.responses.pop(0)


def appointment() -> Appointment:
    return Appointment(
        id="apt-1",
        customer_id="cus-1",
        starts_at=datetime(2026, 12, 30, 10, 0),
        service="cleaning",
    )


class LocalCalendarTests(unittest.TestCase):
    def test_busy_times_come_from_the_agents_own_diary(self) -> None:
        store = SQLiteStore(":memory:")
        store.upsert_customer(Customer(id="cus-1", name="Priya", phone="+919800000001"))
        store.add_appointment(appointment())
        calendar = LocalCalendar(store, slot_minutes=45)
        busy = calendar.busy_between(datetime(2026, 12, 30), datetime(2026, 12, 31))
        self.assertEqual(len(busy), 1)
        self.assertEqual(busy[0][0], datetime(2026, 12, 30, 10, 0))
        self.assertEqual(busy[0][1], datetime(2026, 12, 30, 10, 45))

    def test_writing_to_the_local_calendar_is_a_no_op(self) -> None:
        calendar = LocalCalendar(SQLiteStore(":memory:"))
        self.assertEqual(calendar.create_event(appointment(), CUSTOMER), "")
        self.assertEqual(calendar.update_event(appointment(), CUSTOMER), "")


class GoogleCalendarTests(unittest.TestCase):
    def client(self, responses) -> tuple[GoogleCalendar, FakeTransport]:
        transport = FakeTransport(responses)
        calendar = GoogleCalendar(
            "client-id",
            "client-secret",
            "refresh-token",
            "primary",
            transport=transport,
            timezone_offset_minutes=330,
        )
        return calendar, transport

    def test_the_refresh_token_is_exchanged_and_cached(self) -> None:
        calendar, transport = self.client(
            [
                (200, json.dumps({"access_token": "ya29.token", "expires_in": 3600})),
                (200, json.dumps({"calendars": {"primary": {"busy": []}}})),
                (200, json.dumps({"calendars": {"primary": {"busy": []}}})),
            ]
        )
        calendar.busy_between(datetime(2026, 12, 30), datetime(2026, 12, 31))
        calendar.busy_between(datetime(2026, 12, 31), datetime(2027, 1, 1))
        token_calls = [call for call in transport.calls if "token" in call["url"]]
        self.assertEqual(len(token_calls), 1)
        self.assertIn("grant_type=refresh_token", token_calls[0]["body"].decode())

    def test_busy_intervals_are_converted_to_local_time(self) -> None:
        calendar, _ = self.client(
            [
                (200, json.dumps({"access_token": "ya29.token", "expires_in": 3600})),
                (
                    200,
                    json.dumps(
                        {
                            "calendars": {
                                "primary": {
                                    "busy": [
                                        {"start": "2026-12-30T04:30:00Z", "end": "2026-12-30T05:15:00Z"}
                                    ]
                                }
                            }
                        }
                    ),
                ),
            ]
        )
        busy = calendar.busy_between(datetime(2026, 12, 30), datetime(2026, 12, 31))
        self.assertEqual(busy[0][0], datetime(2026, 12, 30, 10, 0))
        self.assertEqual(busy[0][1], datetime(2026, 12, 30, 10, 45))

    def test_a_booking_is_written_as_an_event(self) -> None:
        calendar, transport = self.client(
            [
                (200, json.dumps({"access_token": "ya29.token", "expires_in": 3600})),
                (200, json.dumps({"id": "gcal-123"})),
            ]
        )
        self.assertEqual(calendar.create_event(appointment(), CUSTOMER), "gcal-123")
        payload = json.loads(transport.calls[1]["body"])
        self.assertIn("cleaning", payload["summary"].lower())
        self.assertEqual(payload["extendedProperties"]["private"]["appointmentId"], "apt-1")
        self.assertEqual(transport.calls[1]["method"], "POST")

    def test_moving_a_booking_patches_the_existing_event(self) -> None:
        booking = appointment()
        booking.external_event_id = "gcal-123"
        calendar, transport = self.client(
            [
                (200, json.dumps({"access_token": "ya29.token", "expires_in": 3600})),
                (200, json.dumps({"id": "gcal-123"})),
            ]
        )
        self.assertEqual(calendar.update_event(booking, CUSTOMER), "gcal-123")
        self.assertEqual(transport.calls[1]["method"], "PATCH")
        self.assertIn("gcal-123", transport.calls[1]["url"])

    def test_cancelling_deletes_the_event(self) -> None:
        booking = appointment()
        booking.external_event_id = "gcal-123"
        calendar, transport = self.client(
            [
                (200, json.dumps({"access_token": "ya29.token", "expires_in": 3600})),
                (204, ""),
            ]
        )
        calendar.cancel_event(booking, CUSTOMER)
        self.assertEqual(transport.calls[1]["method"], "DELETE")

    def test_a_refused_token_raises_a_clear_error(self) -> None:
        calendar, _ = self.client([(400, json.dumps({"error_description": "invalid_grant"}))])
        with self.assertRaises(CalendarError) as raised:
            calendar.access_token()
        self.assertIn("invalid_grant", str(raised.exception))

    def test_missing_credentials_fail_at_construction(self) -> None:
        with self.assertRaises(CalendarError):
            GoogleCalendar("", "", "")


class OAuthTests(unittest.TestCase):
    def test_the_authorization_url_asks_for_offline_access(self) -> None:
        url = authorization_url("client-id", "http://localhost:8080/oauth2callback")
        self.assertIn("client_id=client-id", url)
        self.assertIn("access_type=offline", url)
        self.assertIn("calendar", url)

    def test_the_code_is_exchanged_for_a_refresh_token(self) -> None:
        transport = FakeTransport([(200, json.dumps({"refresh_token": "1//refresh"}))])
        data = exchange_code(
            "client-id", "secret", "code-1", "http://localhost:8080/oauth2callback", transport
        )
        self.assertEqual(data["refresh_token"], "1//refresh")

    def test_a_failed_exchange_explains_itself(self) -> None:
        transport = FakeTransport([(400, json.dumps({"error": "invalid_grant"}))])
        with self.assertRaises(RuntimeError):
            exchange_code("client-id", "secret", "bad", "http://localhost", transport)


class RegistryTests(unittest.TestCase):
    def test_local_is_the_default(self) -> None:
        calendar = build_calendar(Config(), SQLiteStore(":memory:"))
        self.assertIsInstance(calendar, LocalCalendar)

    def test_google_is_selected_and_built_from_the_environment(self) -> None:
        config = Config.from_env(
            {
                "CALENDAR": "google",
                "GOOGLE_CLIENT_ID": "id",
                "GOOGLE_CLIENT_SECRET": "secret",
                "GOOGLE_REFRESH_TOKEN": "refresh",
            }
        )
        self.assertIsInstance(build_calendar(config, SQLiteStore(":memory:")), GoogleCalendar)

    def test_an_unknown_calendar_is_rejected(self) -> None:
        with self.assertRaises(CalendarError):
            build_calendar(Config(calendar="papyrus"), SQLiteStore(":memory:"))


if __name__ == "__main__":
    unittest.main()
