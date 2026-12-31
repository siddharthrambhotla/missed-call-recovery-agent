"""Twilio SMS and Voice.

SMS goes out through the Messages API. Voice is inbound: Twilio calls the webhook
when someone dials the number, and calls it again with the final call status. A
call that ends in no-answer, busy, failed or canceled becomes a missed call and
the agent starts the recovery conversation.

Requests go through an injectable transport so the tests run the real request
building and response parsing against a fake Twilio.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import urllib.parse
from datetime import datetime

from ..models import Customer, Event, EventKind
from .base import MessengerError, Transport, parse_json, urllib_transport

MISSED_CALL_STATUSES = {"no-answer", "busy", "failed", "canceled"}


class TwilioSMS:
    endpoint = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"

    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        from_number: str,
        transport: Transport | None = None,
    ) -> None:
        if not (account_sid and auth_token and from_number):
            raise MessengerError(
                "TwilioSMS needs TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_FROM_NUMBER"
            )
        self.account_sid = account_sid
        self.auth_token = auth_token
        self.from_number = from_number
        self.transport = transport or urllib_transport

    def _headers(self) -> dict:
        credentials = base64.b64encode(
            f"{self.account_sid}:{self.auth_token}".encode()
        ).decode()
        return {
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/x-www-form-urlencoded",
        }

    def send(self, customer: Customer, body: str, idempotency_key: str = "") -> str:
        payload = urllib.parse.urlencode(
            {"To": customer.phone, "From": self.from_number, "Body": body}
        ).encode()
        headers = self._headers()
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        status, text = self.transport(
            self.endpoint.format(sid=self.account_sid), "POST", headers, payload
        )
        data = parse_json(text)
        if status >= 400 or not data.get("sid"):
            raise MessengerError(
                f"Twilio SMS rejected the message ({status}): "
                f"{data.get('message') or text[:200]}"
            )
        return str(data["sid"])

    def send_status_callback(self, form: dict) -> Event | None:
        return TwilioVoice.parse_status_callback(form)


CALL_OUTCOMES = {
    "completed": "connected",
    "no-answer": "no_answer",
    "busy": "no_answer",
    "failed": "failed",
    "canceled": "failed",
}


class TwilioVoiceCaller:
    """Places an outbound call with inline TwiML.

    The script is spoken, then the call hangs up. Twilio posts the result to the
    status callback, which the webhook turns into an outcome. Passing inline
    TwiML means the business does not have to host a second endpoint just to be
    hung up on.
    """

    endpoint = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"

    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        from_number: str,
        status_callback_url: str = "",
        transport: Transport | None = None,
    ) -> None:
        if not (account_sid and auth_token and from_number):
            raise MessengerError(
                "TwilioVoiceCaller needs TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and "
                "TWILIO_FROM_NUMBER"
            )
        self.account_sid = account_sid
        self.auth_token = auth_token
        self.from_number = from_number
        self.status_callback_url = status_callback_url
        self.transport = transport or urllib_transport

    def twiml_for(self, script: str) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f"<Response><Say>{_escape(script)}</Say><Hangup/></Response>"
        )

    def send(self, customer: Customer, body: str, idempotency_key: str = "") -> str:
        fields = {
            "To": customer.phone,
            "From": self.from_number,
            "Twiml": self.twiml_for(body),
        }
        if self.status_callback_url:
            fields["StatusCallback"] = self.status_callback_url
            fields["StatusCallbackEvent"] = "completed"
        payload = urllib.parse.urlencode(fields).encode()
        credentials = base64.b64encode(
            f"{self.account_sid}:{self.auth_token}".encode()
        ).decode()
        headers = {
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        status, text = self.transport(
            self.endpoint.format(sid=self.account_sid), "POST", headers, payload
        )
        data = parse_json(text)
        if status >= 400 or not data.get("sid"):
            raise MessengerError(
                f"Twilio rejected the call ({status}): {data.get('message') or text[:200]}"
            )
        return str(data["sid"])

    @staticmethod
    def outcome_from_callback(form: dict) -> str:
        """Map Twilio's call status and answered-by onto our four outcomes."""
        status = (form.get("CallStatus") or "").lower()
        answered_by = (form.get("AnsweredBy") or "").lower()
        if status == "completed":
            if answered_by.startswith("machine") or answered_by.startswith("fax"):
                return "voicemail"
            return "connected"
        return CALL_OUTCOMES.get(status, "unknown")


class TwilioVoice:
    """Inbound call handling: TwiML for the caller, events for the agent."""

    def __init__(self, business_name: str = "the clinic", forward_to: str = "") -> None:
        self.business_name = business_name
        self.forward_to = forward_to

    @staticmethod
    def signature_is_valid(
        url: str, params: dict, auth_token: str, signature: str
    ) -> bool:
        """Twilio signs the full URL plus the sorted form parameters with HMAC-SHA1."""
        if not signature:
            return False
        payload = url + "".join(f"{key}{params[key]}" for key in sorted(params))
        digest = hmac.new(auth_token.encode(), payload.encode(), hashlib.sha1).digest()
        expected = base64.b64encode(digest).decode()
        return hmac.compare_digest(expected, signature)

    def twiml_greeting(self) -> str:
        """What a caller hears. Twilio reads this back as XML."""
        spoken = f"Thanks for calling {self.business_name}. We cannot take your call right now."
        spoken += " Please stay on the line and we will text you back."
        if self.forward_to:
            return (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<Response><Say>{}</Say><Dial>{}</Dial></Response>".format(
                    _escape(spoken), _escape(self.forward_to)
                )
            )
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f"<Response><Say>{_escape(spoken)}</Say><Hangup/></Response>"
        )

    @staticmethod
    def parse_status_callback(form: dict, now: datetime | None = None) -> Event | None:
        """A finished call. Only statuses that mean nobody spoke to a person count."""
        status = (form.get("CallStatus") or form.get("DialCallStatus") or "").lower()
        if status not in MISSED_CALL_STATUSES:
            return None
        phone = form.get("From") or form.get("Caller") or ""
        if not phone:
            return None
        call_sid = form.get("CallSid") or form.get("ParentCallSid") or phone
        return Event(
            id=f"call-{call_sid}",
            kind=EventKind.MISSED_CALL,
            phone=phone,
            at=now or datetime.now(),
            customer_name=form.get("CallerName", ""),
        )


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
