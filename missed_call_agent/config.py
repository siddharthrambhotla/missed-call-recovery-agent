"""Everything that comes from the environment.

One place to see what the service needs to run: the database, which messaging
provider to use, which calendar, and the credentials for each. Nothing else in
the package reads os.environ.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass
class Config:
    database_url: str = "sqlite:///agent.db"
    business_name: str = "Riverside Dental"
    messaging: str = "console"  # console, file, twilio, whatsapp
    outbox_path: str = "outbox.jsonl"
    host: str = "0.0.0.0"
    port: int = 8080
    dashboard_token: str = ""
    reminder_lead_hours: int = 24
    followup_delay_hours: int = 3
    max_followups: int = 2
    open_hour: int = 10
    close_hour: int = 18
    quiet_hours_start: int = 20
    quiet_hours_end: int = 8
    calendar: str = "local"  # local, google
    voice_channel: str = "none"  # none, console, twilio
    voice_escalation: bool = False
    whatsapp_window_hours: int = 24
    retry_base_delay_seconds: int = 60
    retry_max_attempts: int = 5
    twilio: dict = field(default_factory=dict)
    whatsapp: dict = field(default_factory=dict)
    google: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        env = env if env is not None else os.environ
        return cls(
            database_url=env.get("DATABASE_URL", "sqlite:///agent.db"),
            business_name=env.get("BUSINESS_NAME", "Riverside Dental"),
            messaging=env.get("MESSAGING_CHANNEL", "console"),
            outbox_path=env.get("OUTBOX_PATH", "outbox.jsonl"),
            host=env.get("HOST", "0.0.0.0"),
            port=int(env.get("PORT", "8080")),
            dashboard_token=env.get("DASHBOARD_TOKEN", ""),
            reminder_lead_hours=int(env.get("REMINDER_LEAD_HOURS", "24")),
            followup_delay_hours=int(env.get("FOLLOWUP_DELAY_HOURS", "3")),
            max_followups=int(env.get("MAX_FOLLOWUPS", "2")),
            open_hour=int(env.get("OPEN_HOUR", "10")),
            close_hour=int(env.get("CLOSE_HOUR", "18")),
            quiet_hours_start=int(env.get("QUIET_HOURS_START", "20")),
            quiet_hours_end=int(env.get("QUIET_HOURS_END", "8")),
            calendar=env.get("CALENDAR", "local"),
            voice_channel=env.get("VOICE_CHANNEL", "none"),
            voice_escalation=env.get("VOICE_ESCALATION", "off").strip().lower()
            in {"1", "true", "yes", "on"},
            whatsapp_window_hours=int(env.get("WHATSAPP_WINDOW_HOURS", "24")),
            retry_base_delay_seconds=int(env.get("RETRY_BASE_DELAY_SECONDS", "60")),
            retry_max_attempts=int(env.get("RETRY_MAX_ATTEMPTS", "5")),
            twilio={
                "account_sid": env.get("TWILIO_ACCOUNT_SID", ""),
                "auth_token": env.get("TWILIO_AUTH_TOKEN", ""),
                "from_number": env.get("TWILIO_FROM_NUMBER", ""),
                "status_callback_url": env.get("TWILIO_STATUS_CALLBACK_URL", ""),
            },
            whatsapp={
                "token": env.get("WHATSAPP_TOKEN", ""),
                "phone_number_id": env.get("WHATSAPP_PHONE_NUMBER_ID", ""),
                "verify_token": env.get("WHATSAPP_VERIFY_TOKEN", ""),
                "template_name": env.get("WHATSAPP_TEMPLATE_NAME", ""),
            },
            google={
                "client_id": env.get("GOOGLE_CLIENT_ID", ""),
                "client_secret": env.get("GOOGLE_CLIENT_SECRET", ""),
                "refresh_token": env.get("GOOGLE_REFRESH_TOKEN", ""),
                "calendar_id": env.get("GOOGLE_CALENDAR_ID", "primary"),
                "utc_offset_minutes": int(env.get("GOOGLE_UTC_OFFSET_MINUTES", "0")),
            },
        )

    def validate(self) -> list[str]:
        """Problems that would stop a production run, in plain words."""
        problems: list[str] = []
        if self.messaging == "twilio":
            for key, name in (
                ("account_sid", "TWILIO_ACCOUNT_SID"),
                ("auth_token", "TWILIO_AUTH_TOKEN"),
                ("from_number", "TWILIO_FROM_NUMBER"),
            ):
                if not self.twilio.get(key):
                    problems.append(f"Twilio is selected but {name} is not set")
        if self.messaging == "whatsapp":
            for key, name in (
                ("token", "WHATSAPP_TOKEN"),
                ("phone_number_id", "WHATSAPP_PHONE_NUMBER_ID"),
            ):
                if not self.whatsapp.get(key):
                    problems.append(f"WhatsApp is selected but {name} is not set")
        if self.voice_escalation and self.voice_channel == "twilio":
            for key, name in (
                ("account_sid", "TWILIO_ACCOUNT_SID"),
                ("auth_token", "TWILIO_AUTH_TOKEN"),
                ("from_number", "TWILIO_FROM_NUMBER"),
            ):
                if not self.twilio.get(key):
                    problems.append(f"Voice escalation is on but {name} is not set")
        if self.voice_escalation and self.voice_channel == "none":
            problems.append("VOICE_ESCALATION is on but VOICE_CHANNEL is none")
        if self.calendar == "google":
            for key, name in (
                ("client_id", "GOOGLE_CLIENT_ID"),
                ("client_secret", "GOOGLE_CLIENT_SECRET"),
                ("refresh_token", "GOOGLE_REFRESH_TOKEN"),
            ):
                if not self.google.get(key):
                    problems.append(f"Google Calendar is selected but {name} is not set")
        if not self.database_url:
            problems.append("DATABASE_URL is empty")
        return problems
