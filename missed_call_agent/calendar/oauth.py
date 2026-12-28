"""Getting a Google refresh token, once, without a library.

The owner runs `python -m missed_call_agent.cli google-auth`, opens the printed
URL, approves access, and pastes the code back. That exchange turns the code into
a refresh token which goes into GOOGLE_REFRESH_TOKEN. After that the service
refreshes access tokens by itself and nobody touches it again.
"""
from __future__ import annotations

import urllib.parse

from ..adapters.base import Transport, parse_json, urllib_transport

AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/calendar"


def authorization_url(client_id: str, redirect_uri: str, state: str = "") -> str:
    query = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
    )
    return f"{AUTHORIZATION_URL}?{query}"


def exchange_code(
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    transport: Transport | None = None,
) -> dict:
    """Trade the one time code for a refresh token."""
    transport = transport or urllib_transport
    payload = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode()
    status, text = transport(
        TOKEN_URL, "POST", {"Content-Type": "application/x-www-form-urlencoded"}, payload
    )
    data = parse_json(text)
    if status >= 400 or not data.get("refresh_token"):
        raise RuntimeError(
            "Google did not return a refresh token. Check the client id, the secret and "
            f"that the redirect URI matches exactly. Response: {text[:300]}"
        )
    return data
