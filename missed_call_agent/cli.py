"""Command line entry point.

    python -m missed_call_agent.cli demo     run a scripted day, no keys needed
    python -m missed_call_agent.cli serve    run the webhook server
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta

from .adapters import build_messenger
from .engine import ConsoleMessenger, Engine, first_name
from .models import Appointment, AppointmentStatus, Channel, Customer, Event, EventKind
from .policy import Policy
from .store import Store

SAMPLE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "sample_data", "clinic_day.json")


def load_sample(path: str = SAMPLE) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def seed(store: Store, data: dict) -> None:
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


def run_demo(path: str = SAMPLE) -> None:
    data = load_sample(path)
    policy = Policy(
        business_name=data["business"]["name"],
        reminder_lead_hours=data["business"].get("reminder_lead_hours", 24),
        followup_delay_hours=data["business"].get("followup_delay_hours", 3),
        max_followups=data["business"].get("max_followups", 2),
        open_hour=data["business"].get("open_hour", 10),
        close_hour=data["business"].get("close_hour", 18),
    )
    store = Store(":memory:")
    seed(store, data)
    engine = Engine(store, policy, ConsoleMessenger(echo=False))

    print("=" * 78)
    print(f"{policy.business_name} - one day of the agent, no provider keys")
    print("=" * 78)

    timeline: list[tuple[datetime, str, str]] = []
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
        for message in engine.ingest(event):
            customer = store.customer_by_phone(message.to_phone)
            name = customer.name if customer else message.to_phone
            print(f"    -> [{message.channel.value}] {name}: {message.body}")
            timeline.append((message.at, name, message.body))
        scheduled = engine.tick(event.at)
        if scheduled:
            print("    -- scheduled checks --")
        for message in scheduled:
            customer = store.customer_by_phone(message.to_phone)
            name = customer.name if customer else message.to_phone
            print(f"    -> [{message.channel.value}] {name}: {message.body}")
            timeline.append((message.at, name, message.body))

    final = data["business"].get("demo_end")
    if final:
        end = datetime.fromisoformat(final)
        print(f"\n{end:%H:%M}  clock tick - reminders, no-shows, follow-ups")
        for message in engine.tick(end):
            customer = store.customer_by_phone(message.to_phone)
            name = customer.name if customer else message.to_phone
            print(f"    -> [{message.channel.value}] {name}: {message.body}")

    print("\n" + "=" * 78)
    print("Owner summary")
    print("=" * 78)
    for key, value in engine.owner_summary().items():
        print(f"  {key.replace('_', ' '):<22} {value}")

    print("\nAppointments after the day:")
    for appointment in sorted(store.all_appointments(), key=lambda item: item.starts_at):
        customer = store.customer_by_id(appointment.customer_id)
        print(
            f"  {appointment.starts_at:%a %d %b %H:%M}  "
            f"{(customer.name if customer else appointment.customer_id):<14} "
            f"{appointment.service:<22} {appointment.status.value}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Missed-call and appointment reminder agent")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="run the scripted day against sample data")
    demo.add_argument("--data", default=SAMPLE)

    tick_cmd = sub.add_parser("tick", help="run reminders, no-shows and follow-ups once")
    tick_cmd.add_argument("--db", default="agent.db")
    tick_cmd.add_argument("--channel", default="console")
    tick_cmd.add_argument("--now", default=None, help="ISO timestamp, defaults to the current time")

    serve_cmd = sub.add_parser("serve", help="run the webhook server")
    serve_cmd.add_argument("--host", default="0.0.0.0")
    serve_cmd.add_argument("--port", type=int, default=8080)
    serve_cmd.add_argument("--db", default="agent.db")
    serve_cmd.add_argument("--channel", default="console", help="console, twilio or whatsapp")

    args = parser.parse_args(argv)
    if args.command == "demo":
        run_demo(args.data)
        return 0

    if args.command == "tick":
        now = datetime.fromisoformat(args.now) if args.now else datetime.now()
        store = Store(args.db)
        engine = Engine(store, Policy(), build_messenger(args.channel))
        sent = engine.tick(now)
        print(f"{len(sent)} message(s) sent at {now:%Y-%m-%d %H:%M}")
        return 0

    from .webhook import serve

    store = Store(args.db)
    engine = Engine(store, Policy(), build_messenger(args.channel))
    serve(engine, args.host, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
