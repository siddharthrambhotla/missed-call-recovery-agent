"""Command line entry point.

    python3 -m missed_call_agent.cli demo         a scripted day, no keys needed
    python3 -m missed_call_agent.cli serve        the webhook server and dashboard
    python3 -m missed_call_agent.cli tick         reminders, no-shows, follow-ups
    python3 -m missed_call_agent.cli drain        retry failed sends
    python3 -m missed_call_agent.cli migrate      apply schema migrations
    python3 -m missed_call_agent.cli google-auth  get a Google refresh token
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime

from .adapters.console import ConsoleMessenger, ConsoleVoiceCaller
from .adapters.registry import build_messenger, build_voice
from .calendar.local import LocalCalendar
from .calendar.registry import build_calendar
from .config import Config
from .delivery import DeliveryService
from .engine import Engine
from .models import Appointment, AppointmentStatus, Channel, Customer, Event, EventKind
from .policy import Policy
from .store import make_store

SAMPLE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "sample_data",
    "clinic_day.json",
)


def load_sample(path: str = SAMPLE) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def seed(store, data: dict) -> None:
    for person in data["customers"]:
        store.upsert_customer(
            Customer(
                id=person["id"],
                name=person["name"],
                phone=person["phone"],
                channel=Channel(person.get("channel", "sms")),
            )
        )
    for booking in data["appointments"]:
        store.add_appointment(
            Appointment(
                id=booking["id"],
                customer_id=booking["customer_id"],
                starts_at=datetime.fromisoformat(booking["starts_at"]),
                service=booking["service"],
                status=AppointmentStatus(booking.get("status", "booked")),
            )
        )


def policy_from(data: dict) -> Policy:
    business = data["business"]
    return Policy(
        business_name=business["name"],
        reminder_lead_hours=business.get("reminder_lead_hours", 24),
        followup_delay_hours=business.get("followup_delay_hours", 3),
        max_followups=business.get("max_followups", 2),
        open_hour=business.get("open_hour", 10),
        close_hour=business.get("close_hour", 18),
    )


def run_demo(path: str = SAMPLE) -> None:
    data = load_sample(path)
    policy = policy_from(data)
    store = make_store("sqlite:///:memory:")
    seed(store, data)
    engine = Engine(
        store,
        policy,
        ConsoleMessenger(echo=False),
        calendar=LocalCalendar(store, slot_minutes=policy.slot_minutes),
        voice=ConsoleVoiceCaller(echo=False),
    )

    print("=" * 78)
    print(f"{policy.business_name} - one day of the agent, no provider keys")
    print("=" * 78)

    def show(messages) -> None:
        for message in messages:
            customer = store.customer_by_phone(message.to_phone)
            name = customer.name if customer else message.to_phone
            print(f"    -> [{message.channel.value}] {name}: {message.body}")

    for item in data["events"]:
        event = Event(
            id=item["id"],
            kind=EventKind(item["kind"]),
            phone=item["phone"],
            at=datetime.fromisoformat(item["at"]),
            body=item.get("body", ""),
            customer_name=item.get("customer_name", ""),
        )
        print(f"\n{event.at:%H:%M}  {event.kind.value:<12} {item.get('label', event.phone)}")
        if event.body:
            print(f"    <- [inbound] {event.body}")
        show(engine.ingest(event))
        scheduled = engine.tick(event.at)
        if scheduled:
            print("    -- scheduled checks --")
        show(scheduled)

    end = data["business"].get("demo_end")
    if end:
        moment = datetime.fromisoformat(end)
        print(f"\n{moment:%H:%M}  clock tick - reminders, no-shows, follow-ups")
        show(engine.tick(moment))

    for stamp in data["business"].get("demo_voice_ticks", []):
        moment = datetime.fromisoformat(stamp)
        print(
            f"\n{moment:%a %d %b %H:%M}  nobody replied to the nudges, "
            "so the agent rings them"
        )
        show(engine.tick(moment))

    print("\n" + "=" * 78)
    print("Owner summary")
    print("=" * 78)
    for key, value in engine.owner_summary().items():
        print(f"  {key.replace('_', ' '):<22} {value}")

    print("\nAppointments after the day:")
    for appointment in store.all_appointments():
        customer = store.customer_by_id(appointment.customer_id)
        print(
            f"  {appointment.starts_at:%a %d %b %H:%M}  "
            f"{(customer.name if customer else appointment.customer_id):<14} "
            f"{appointment.service:<22} {appointment.status.value}"
        )


def build_service(config: Config) -> Engine:
    store = make_store(config.database_url)
    policy = Policy(
        business_name=config.business_name,
        reminder_lead_hours=config.reminder_lead_hours,
        followup_delay_hours=config.followup_delay_hours,
        max_followups=config.max_followups,
        open_hour=config.open_hour,
        close_hour=config.close_hour,
        quiet_hours=(config.quiet_hours_start, config.quiet_hours_end),
        voice_escalation=config.voice_escalation,
        whatsapp_window_hours=config.whatsapp_window_hours,
    )
    messenger = build_messenger(config)
    voice = build_voice(config)
    calendar = build_calendar(config, store, slot_minutes=policy.slot_minutes)
    delivery = DeliveryService(
        store,
        messenger,
        base_delay_seconds=config.retry_base_delay_seconds,
        max_attempts=config.retry_max_attempts,
        voice=voice,
    )
    return Engine(store, policy, messenger, delivery=delivery, calendar=calendar)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Missed-call and appointment reminder agent")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="run the scripted day against sample data")
    demo.add_argument("--data", default=SAMPLE)

    sub.add_parser("serve", help="run the webhook server and the dashboard")
    sub.add_parser("tick", help="run reminders, no-shows and follow-ups once")
    sub.add_parser("drain", help="retry failed sends")
    sub.add_parser("migrate", help="apply schema migrations")
    sub.add_parser("config-check", help="print what is missing from the environment")

    auth = sub.add_parser("google-auth", help="get a Google refresh token")
    auth.add_argument("--redirect-uri", default="http://localhost:8080/oauth2callback")
    auth.add_argument("--code", default="", help="the code Google showed after you approved")

    args = parser.parse_args(argv)

    if args.command == "demo":
        run_demo(args.data)
        return 0

    config = Config.from_env()

    if args.command == "config-check":
        problems = config.validate()
        if problems:
            for problem in problems:
                print(f"missing: {problem}")
            return 1
        print("configuration looks complete for", config.messaging, "and", config.calendar)
        return 0

    if args.command == "google-auth":
        from .calendar.oauth import authorization_url, exchange_code

        if not args.code:
            print("Open this URL, approve access, then run the command again with --code:")
            print(
                authorization_url(
                    config.google.get("client_id", ""), args.redirect_uri
                )
            )
            return 0
        data = exchange_code(
            config.google.get("client_id", ""),
            config.google.get("client_secret", ""),
            args.code,
            args.redirect_uri,
        )
        print("Put this in GOOGLE_REFRESH_TOKEN:")
        print(data["refresh_token"])
        return 0

    engine = build_service(config)

    if args.command == "migrate":
        print("schema is up to date")
        return 0

    if args.command == "tick":
        sent = engine.tick(datetime.now())
        print(f"{len(sent)} message(s) sent")
        return 0

    if args.command == "drain":
        results = engine.delivery.drain(datetime.now())
        print(json.dumps(results))
        return 0

    from .webhook import serve

    serve(engine, config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
