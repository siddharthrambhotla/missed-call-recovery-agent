"""Pick the adapter named in the configuration."""
from __future__ import annotations

from ..config import Config
from .base import Messenger, MessengerError
from .console import ConsoleMessenger, FileOutbox
from .twilio import TwilioSMS
from .whatsapp import WhatsAppCloud


def build_messenger(config: Config) -> Messenger:
    channel = (config.messaging or "console").lower()
    if channel == "twilio":
        return TwilioSMS(
            config.twilio.get("account_sid", ""),
            config.twilio.get("auth_token", ""),
            config.twilio.get("from_number", ""),
        )
    if channel == "whatsapp":
        return WhatsAppCloud(
            config.whatsapp.get("token", ""),
            config.whatsapp.get("phone_number_id", ""),
            config.whatsapp.get("verify_token", ""),
            config.whatsapp.get("template_name", ""),
        )
    if channel == "file":
        return FileOutbox(config.outbox_path)
    if channel == "console":
        return ConsoleMessenger()
    raise MessengerError(f"unknown MESSAGING_CHANNEL {channel!r}")
