"""Provider adapters.

The engine only knows the Messenger interface: send a body to a customer and get
back a provider id. Everything that touches a paid provider lives behind that
interface, which is why the demo runs with no keys and why swapping Twilio for
WhatsApp is a config change rather than a rewrite.
"""
from __future__ import annotations

from .base import Messenger, MessengerError, Transport, urllib_transport
from .console import ConsoleMessenger, ConsoleVoiceCaller, FileOutbox
from .registry import build_messenger, build_voice
from .twilio import TwilioSMS, TwilioVoice, TwilioVoiceCaller
from .whatsapp import WhatsAppCloud

__all__ = [
    "Messenger",
    "MessengerError",
    "Transport",
    "urllib_transport",
    "ConsoleMessenger",
    "ConsoleVoiceCaller",
    "FileOutbox",
    "TwilioSMS",
    "TwilioVoice",
    "TwilioVoiceCaller",
    "WhatsAppCloud",
    "build_messenger",
    "build_voice",
]
