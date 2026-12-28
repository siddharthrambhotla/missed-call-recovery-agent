"""Google Calendar, two ways.

Pulling: freeBusy tells the agent which slots are already taken, including
anything a person added by hand, so it never double books.

Pushing: every booking the agent confirms, moves or cancels is written back as an
event on the business calendar, so the diary stays the one place the staff look.

Auth is an OAuth2 refresh token. `python -m missed_call_agent.cli google-auth`
walks through getting one. Requests go through an injectable transport, so the
tests exercise the request building and response parsing without a network.
"""
from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta, timezone

from ..models import Appointment, Customer
from .base import CalendarAdapter, CalendarError
from ..adapters.base import Transport, parse_json, urllib_transport

TOKEN_URL = "https://oauth2.googleapis.com/token"
FREEBUSY_URL = "https://www.googleapis.com/calendar/v3/freeBusy"
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/{calendar}/events"


class GoogleCalendar(CalendarAdapter):
    name = "google"

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        calendar_id: str = "primary",
        transport: Transport | None = None,
        timezone_offset_minutes: int = 0,
        token_ttl_seconds: int = 3000,
    ) -> None:
        if not (client_id and client_secret and refresh_token):
            raise CalendarError(
                "Google Calendar needs GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and "
                "GOOGLE_REFRESH_TOKEN. Run the google-auth command to get the refresh token."
            )
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.calendar_id = calendar_id or "primary"
        self.transport = transport or urllib_transport
        self.timezone_offset_minutes = timezone_offset_minutes
        self.token_ttl_seconds = token_ttl_seconds
        self._token: str = ""
        self._token_expires_at: datetime | None = None

    # -- auth ---------------------------------------------------------------
    def access_token(self, now: datetime | None = None) -> str:
        now = now or datetime.now()
        if self._token and self._token_expires_at and now < self._token_expires_at:
            return self._token
        payload = urllib.parse.urlencode(
            {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            }
        ).encode()
        status, text = self.transport(
            TOKEN_URL,
            "POST",
            {"Content-Type": "application/x-www-form-urlencoded"},
            payload,
        )
        data = parse_json(text)
        if status >= 400 or not data.get("access_token"):
            raise CalendarError(
                f"Google refused the refresh token ({status}): "
                f"{data.get('error_description') or text[:200]}"
            )
        self._token = str(data["access_token"])
        ttl = int(data.get("expires_in", 3600))
        self._token_expires_at = now + timedelta(seconds=min(ttl, self.token_ttl_seconds))
        return self._token

    def _headers(self, now: datetime | None = None) -> dict:
        return {
            "Authorization": f"Bearer {self.access_token(now)}",
            "Content-Type": "application/json",
        }

    # -- time helpers -------------------------------------------------------
    def _to_rfc3339(self, moment: datetime) -> str:
        offset = timezone(timedelta(minutes=self.timezone_offset_minutes))
        return moment.replace(tzinfo=offset).astimezone(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

    def _from_rfc3339(self, value: str) -> datetime:
        text = value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        offset = timezone(timedelta(minutes=self.timezone_offset_minutes))
        return parsed.astimezone(offset).replace(tzinfo=None)

    # -- reading ------------------------------------------------------------
    def busy_between(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        payload = json.dumps(
            {
                "timeMin": self._to_rfc3339(start),
                "timeMax": self._to_rfc3339(end),
                "items": [{"id": self.calendar_id}],
            }
        ).encode()
        status, text = self.transport(FREEBUSY_URL, "POST", self._headers(), payload)
        data = parse_json(text)
        if status >= 400:
            raise CalendarError(
                f"Google freeBusy failed ({status}): {data.get('error', {}).get('message', text[:200])}"
            )
        calendars = data.get("calendars") or {}
        entry = calendars.get(self.calendar_id) or next(iter(calendars.values()), {})
        busy = entry.get("busy") or []
        return [(self._from_rfc3339(slot["start"]), self._from_rfc3339(slot["end"])) for slot in busy]

    # -- writing ------------------------------------------------------------
    def _event_body(self, appointment: Appointment, customer: Customer) -> dict:
        end = appointment.starts_at + timedelta(minutes=45)
        return {
            "summary": f"{appointment.service.title()} - {customer.name}",
            "description": f"Booked by the reminder agent for {customer.phone}",
            "start": {"dateTime": self._to_rfc3339(appointment.starts_at)},
            "end": {"dateTime": self._to_rfc3339(end)},
            "extendedProperties": {"private": {"appointmentId": appointment.id}},
        }

    def create_event(self, appointment: Appointment, customer: Customer) -> str:
        payload = json.dumps(self._event_body(appointment, customer)).encode()
        url = EVENTS_URL.format(calendar=urllib.parse.quote(self.calendar_id))
        status, text = self.transport(url, "POST", self._headers(), payload)
        data = parse_json(text)
        if status >= 400 or not data.get("id"):
            raise CalendarError(
                f"Google would not create the event ({status}): {text[:200]}"
            )
        return str(data["id"])

    def update_event(self, appointment: Appointment, customer: Customer) -> str:
        if not appointment.external_event_id:
            return self.create_event(appointment, customer)
        payload = json.dumps(self._event_body(appointment, customer)).encode()
        url = EVENTS_URL.format(calendar=urllib.parse.quote(self.calendar_id)) + "/" + urllib.parse.quote(
            appointment.external_event_id
        )
        status, text = self.transport(url, "PATCH", self._headers(), payload)
        if status >= 400:
            raise CalendarError(f"Google would not move the event ({status}): {text[:200]}")
        return appointment.external_event_id

    def cancel_event(self, appointment: Appointment, customer: Customer) -> None:
        if not appointment.external_event_id:
            return
        url = EVENTS_URL.format(calendar=urllib.parse.quote(self.calendar_id)) + "/" + urllib.parse.quote(
            appointment.external_event_id
        )
        status, text = self.transport(url, "DELETE", self._headers(), None)
        if status >= 400 and status != 410:
            raise CalendarError(f"Google would not delete the event ({status}): {text[:200]}")
