"""Provider adapters.

The engine only knows the Messenger interface: send a body to a customer and get
back a provider id. Everything that touches a paid provider lives behind that
interface, which is why the demo runs with no keys and why swapping Twilio for
WhatsApp is a config change rather than a rewrite.
"""
from __future__ import annotations

from .base import Messenger, MessengerError, Transport, urllib_transport
from .console import ConsoleMessenger, FileOutbox
from .registry import build_messenger
from .twilio import TwilioSMS, TwilioVoice
from .whatsapp import WhatsAppCloud

__all__ = [
    "Messenger",
    "MessengerError",
    "Transport",
    "urllib_transport",
    "ConsoleMessenger",
    "FileOutbox",
    "TwilioSMS",
    "TwilioVoice",
    "WhatsAppCloud",
    "build_messenger",
]
