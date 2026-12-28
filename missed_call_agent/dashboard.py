"""A read-only page the owner can leave open.

Server-rendered HTML, no JavaScript and no build step, so it works on a cheap VPS
and on a phone. It shows today's numbers, the conversations still waiting on a
reply, today's diary, the recent messages and anything stuck in the dead letter
pile.
"""
from __future__ import annotations

import html
from datetime import datetime

STATUS_COLOURS = {
    "sent": "#0f7b3f",
    "queued": "#475467",
    "failed": "#b54708",
    "dead": "#b42318",
    "received": "#475467",
}


def _esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""))


def render(data: dict, business: str = "the clinic", now: datetime | None = None) -> str:
    now = now or datetime.now()
    conversation_rows = "".join(
        "<tr><td>{name}</td><td>{phone}</td><td>{state}</td><td class='muted'>{updated}</td></tr>".format(
            name=_esc(row.get("name") or "unknown"),
            phone=_esc(row.get("phone")),
            state=_esc(row.get("state")),
            updated=_esc((row.get("updated_at") or "")[:16].replace("T", " ")),
        )
        for row in data.get("open_conversations", [])
    ) or "<tr><td colspan='4' class='muted'>Nobody is waiting on a reply.</td></tr>"

    booking_rows = "".join(
        "<tr><td>{when}</td><td>{name}</td><td>{service}</td><td>{status}</td></tr>".format(
            when=_esc((row.get("starts_at") or "")[11:16]),
            name=_esc(row.get("name") or "unknown"),
            service=_esc(row.get("service")),
            status=_esc(row.get("status")),
        )
        for row in data.get("todays_bookings", [])
    ) or "<tr><td colspan='4' class='muted'>No bookings today.</td></tr>"

    message_rows = "".join(
        "<tr><td>{when}</td><td>{name}</td><td>{intent}</td>"
        "<td><span style='color:{colour}'>{status}</span></td><td>{body}</td></tr>".format(
            when=_esc((row.get("at") or "")[11:16]),
            name=_esc(row.get("name") or row.get("to_phone")),
            intent=_esc(row.get("intent")),
            status=_esc(row.get("status")),
            colour=STATUS_COLOURS.get(str(row.get("status")), "#101828"),
            body=_esc((row.get("body") or "")[:120]),
        )
        for row in data.get("recent_messages", [])
    ) or "<tr><td colspan='5' class='muted'>Nothing sent yet today.</td></tr>"

    dead_rows = "".join(
        "<tr><td>{when}</td><td>{to}</td><td>{intent}</td><td>{attempts}</td><td>{error}</td></tr>".format(
            when=_esc((row.get("at") or "")[:16].replace("T", " ")),
            to=_esc(row.get("to_phone")),
            intent=_esc(row.get("intent")),
            attempts=_esc(row.get("attempts")),
            error=_esc((row.get("last_error") or "")[:160]),
        )
        for row in data.get("dead_letters", [])
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>{_esc(business)} - today</title>
<style>
  body {{ margin:0; padding:22px; background:#f4f5f7; color:#101828;
         font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif; }}
  h1 {{ font-size:17px; margin:0 0 2px; text-transform:uppercase; letter-spacing:.03em; }}
  .sub {{ color:#667085; font-size:13px; margin-bottom:18px; }}
  .cards {{ display:flex; gap:14px; flex-wrap:wrap; margin-bottom:22px; }}
  .card {{ background:#fff; border:1px solid #e4e7ec; border-radius:8px; padding:14px 18px; min-width:130px; }}
  .card span {{ display:block; color:#667085; font-size:11px; text-transform:uppercase; letter-spacing:.05em; }}
  .card strong {{ font-size:24px; font-variant-numeric:tabular-nums; }}
  h2 {{ font-size:12px; text-transform:uppercase; letter-spacing:.06em; color:#475467;
        margin:22px 0 6px; }}
  table {{ width:100%; border-collapse:collapse; background:#fff; border:1px solid #e4e7ec;
           border-radius:8px; overflow:hidden; font-size:13px; }}
  th {{ text-align:left; font-weight:600; color:#475467; background:#f9fafb; padding:8px 10px; }}
  td {{ padding:7px 10px; border-top:1px solid #f2f4f7; }}
  .muted {{ color:#667085; }}
</style>
</head>
<body>
  <h1>{_esc(business)} &middot; today</h1>
  <div class="sub">{now:%A %d %B %Y, %H:%M}</div>

  <div class="cards">
    <div class="card"><span>Messages sent today</span><strong>{data.get("sent_today", 0)}</strong></div>
    <div class="card"><span>Waiting on retry</span><strong>{data.get("failed_today", 0)}</strong></div>
    <div class="card"><span>Dead letters</span><strong>{data.get("dead_today", 0)}</strong></div>
    <div class="card"><span>Bookings confirmed</span><strong>{data.get("confirmed_total", 0)}</strong></div>
    <div class="card"><span>Bookings recovered</span><strong>{data.get("rescheduled_total", 0)}</strong></div>
  </div>

  <h2>Waiting on a reply</h2>
  <table><tr><th>Customer</th><th>Number</th><th>State</th><th>Last activity</th></tr>{conversation_rows}</table>

  <h2>Today's diary</h2>
  <table><tr><th>Time</th><th>Customer</th><th>Service</th><th>Status</th></tr>{booking_rows}</table>

  <h2>Recent messages</h2>
  <table><tr><th>Time</th><th>To</th><th>Why</th><th>Status</th><th>Message</th></tr>{message_rows}</table>

  {f'<h2>Dead letters</h2><table><tr><th>Created</th><th>To</th><th>Why</th><th>Attempts</th><th>Last error</th></tr>{dead_rows}</table>' if dead_rows else ''}
</body>
</html>
"""
