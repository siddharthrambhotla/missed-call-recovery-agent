# Missed-call and appointment reminder agent

A missed call is the cheapest booking a clinic loses. I built this to close that
gap. When a call goes unanswered, or an appointment is coming up, the customer
gets a text or a WhatsApp message straight away, can confirm, move or cancel with
one word, and the ones who go quiet get chased before the slot is wasted.

I wrote it for one business at a time: a dental clinic, a salon, a physio, a
letting agent or a home-service outfit with a phone number and a booking diary.
It runs as one small service, keeps its own state in SQLite or Postgres, and puts
the diary on the business's own Google Calendar.

## Run the demo first

Nothing to install beyond Python 3.10 or newer. No account with anyone, no API
key, no network.

```bash
python3 -m missed_call_agent.cli demo
```

The demo replays a day at a sample dental practice from
`sample_data/clinic_day.json`: a missed call from a patient who already has a
booking, a reschedule, a cancellation that gets recovered, an unknown number that
needs a person, a no-show, and the follow-ups that go out when people stop
replying. It prints every message the agent would send, then the diary at the end
of the day.

```
09:12  missed_call  missed call from Priya Nair (has a booking tomorrow)
    -> [whatsapp] Priya Nair: Hi Priya, sorry we missed your call to Riverside Dental.
       You're still booked in for cleaning on Wed 30 Dec, 10:00 AM.
       Reply YES to confirm, 2 to move it, 3 to cancel.
09:20  message      Priya replies
    <- [inbound] yes
    -> [whatsapp] Priya Nair: Thanks Priya, you're confirmed for cleaning on Wed 30 Dec, 10:00 AM.
```

## What happens, step by step

**A call is missed.** Twilio calls the voice webhook when the call ends. If the
status is no-answer, busy, failed or canceled, the agent records a missed-call
event and texts the caller within seconds. If they already have a booking in the
next three days the message names it and offers confirm, move or cancel. If they
are not a customer yet, the message offers a callback, a booking or a way out.

**A booking is due.** The worker runs every minute. Inside the reminder window,
24 hours by default, an unconfirmed booking gets a confirmation request. Only
once: the timestamp is stored on the appointment.

**The customer confirms.** A reply of yes, y, ok or 1 marks the appointment
confirmed, sends a short acknowledgement and writes the event to the calendar.

**The customer wants to move.** The agent offers the next three free slots. Free
means inside opening hours, not already booked with the business, and not busy in
Google Calendar. A reply of 1, 2 or 3 moves the booking, patches the calendar
event and resets the reminder.

**The customer cancels.** The booking is marked cancelled, the calendar event is
deleted, and the same three slots are offered anyway, because a cancellation is
the cheapest booking to win back.

**The customer goes quiet.** After a few hours a nudge goes out, then a second
one. After that the conversation is marked lost so nobody keeps texting a person
who is not answering.

**The customer does not turn up.** A booking that passed its time unconfirmed is
marked as a no-show and a recovery message goes out the same day.

**Anyone says stop.** The customer is flagged, the conversation closes, and no
further message is sent from any path, including reminders.

## Architecture

```
                    Twilio / WhatsApp
                           |
                           v
   webhook.py  --->  engine.py  --->  store (SQLite or Postgres)
   (HTTP in)          |  |  |
                      |  |  +---->  calendar (local or Google)
                      |  +------->  delivery.py  --->  adapters (Twilio, WhatsApp, console)
                      |
   dashboard.py  <----+   read only page for the owner
```

Five pieces, and each one has one job:

- **`webhook.py`** turns provider payloads into events and answers Twilio with
  TwiML. It verifies the Twilio signature when a token is configured.
- **`engine.py`** holds the state machine. It decides what to say and in what
  order, and it never talks to a provider or a calendar directly.
- **`store/`** persists customers, appointments, events, messages and
  conversation state, behind one interface with SQLite and Postgres drivers.
- **`delivery.py`** sends, retries and gives up. A provider outage never loses a
  customer.
- **`adapters/`** and **`calendar/`** are the only code that knows a vendor
  exists.

The adapters sit behind interfaces because providers change and businesses
differ: a salon uses WhatsApp, a physio uses SMS, one clinic keeps its diary in
Google Calendar and the next one has no calendar at all. Everything above the
interface works the same either way, and every adapter can be tested against a
fake provider with no account.

## Messaging providers

| Adapter | Needs | What it does |
| --- | --- | --- |
| `console` | nothing | prints the message, used by the demo |
| `file` | `OUTBOX_PATH` | appends a line per message for a person to send |
| `twilio` | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` | SMS out, missed-call detection in, signature checked |
| `whatsapp` | `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN` | text and template messages, webhook verification |

Pick one with `MESSAGING_CHANNEL`. Twilio and WhatsApp both need a paid account
and a verified sender; nothing else does.

Twilio setup, on the number:

- Voice, "A call comes in" and "Call status changes": `https://your-host/webhooks/twilio/voice`
- Messaging, "A message comes in": `https://your-host/webhooks/twilio/sms`

Meta setup, in the app dashboard: callback URL `https://your-host/webhooks/whatsapp`,
the same verify token as `WHATSAPP_VERIFY_TOKEN`, subscribed to `messages`.
WhatsApp only delivers free text inside a 24 hour window, so outside it the
adapter sends an approved template instead (`WHATSAPP_TEMPLATE_NAME`).

## Calendar

`CALENDAR=local` keeps the diary in the agent's own database. That is the default
and it needs nothing.

`CALENDAR=google` does two way sync with a real Google Calendar:

- **Pull:** `freeBusy` tells the agent which slots are already taken, including
  events a person added by hand, so it never double books.
- **Push:** confirming, moving or cancelling a booking creates, patches or
  deletes the matching event.

Getting the credentials, once:

1. In Google Cloud, create a project, enable the Calendar API, and create an
   OAuth client of type "Desktop app".
2. Put the client id and secret in `GOOGLE_CLIENT_ID` and
   `GOOGLE_CLIENT_SECRET`.
3. Run `python3 -m missed_call_agent.cli google-auth`, open the printed URL,
   approve, then run it again with `--code <the code Google showed>`.
4. Put the printed refresh token in `GOOGLE_REFRESH_TOKEN`.

The service refreshes access tokens by itself after that. Set
`GOOGLE_CALENDAR_ID` if it is not the primary calendar, and
`GOOGLE_UTC_OFFSET_MINUTES` if the business is not on UTC.

A calendar failure is logged and swallowed. The customer's confirmation is
already stored, and losing it because Google was slow would be worse.

## Storage

`DATABASE_URL` decides:

```
sqlite:///data/agent.db                          a file, the default
postgresql://user:pass@host:5432/agent           Postgres
```

Schema changes are numbered SQL files in `migrations/sqlite` and
`migrations/postgres`, applied on boot and recorded in `schema_migrations`, so an
upgrade is a restart and starting twice is safe. The same queries run on both
drivers; only the placeholder differs.

## Retry queue and dead letters

Every outbound message is written to the database before it is sent. If the
provider fails, the message stays with an attempt count and a next try time:
60 seconds, then 2 minutes, then 4, capped at an hour, with up to 20 percent
jitter so a burst of failures does not become a burst of retries. After five
attempts it moves to dead letters, which the dashboard lists with the last error.

```bash
python3 -m missed_call_agent.cli drain
```

runs the retries. The worker container does that every minute.

## The dashboard

`GET /dashboard` is a read only page with today's messages sent, anything waiting
on a retry, dead letters, bookings confirmed, bookings recovered, the
conversations waiting on a reply, today's diary and the recent messages. It is
server rendered HTML with no JavaScript and refreshes itself every minute.

Set `DASHBOARD_TOKEN` and the page needs `?token=...`, which is the only
protection it has. It is meant for the owner on a phone, not for a team.

## Running it for real

Locally:

```bash
export MESSAGING_CHANNEL=console
python3 -m missed_call_agent.cli serve
```

Then open `http://localhost:8080/dashboard`.

With Docker:

```bash
docker compose up -d --build
```

That starts the app and a worker that runs `tick` and `drain` every minute. Copy
`.env.example` to `.env` first if you want to set anything. `deploy.md` has the
VPS walkthrough: Docker, Caddy for TLS, the Twilio and Meta webhook URLs, Google
credentials, backups and upgrades.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

98 tests, and they run on the standard library alone. What they cover:

- the state machine: missed call with and without a booking, confirm, reschedule,
  cancel, opt out, the reminder window, follow-ups, write-off, no-show recovery
- idempotency: the same webhook twice, at the store and at the engine, and
  different events from the same number
- the retry queue: backoff growth and cap, retry then success, dead letters,
  requeue, inbound rows never sent
- every adapter against a fake provider: Twilio SMS request shape and rejection,
  TwiML, status callbacks, signature valid and invalid, WhatsApp text, template,
  errors, webhook challenge, text, button and list replies
- the calendar: local busy times, Google token caching, freeBusy parsing with a
  timezone offset, create, patch, delete, refused token, the OAuth URL and code
  exchange
- the store: migrations applied once, reminder window boundaries, queue states,
  dashboard counts, and a Postgres suite that runs when `DATABASE_URL` points at
  Postgres
- the web layer: payload translation, signature enforcement, the verification
  handshake, the dashboard page

CI runs the whole suite on Python 3.10 and 3.12, runs the demo, and runs the
suite a second time against a real Postgres service.

## What I have not built yet

- **No staff, rooms or treatment durations.** Slots walk opening hours and skip
  what is busy. It does not know that only one hygienist works Tuesdays, or that
  a root canal needs 90 minutes.
- **No deposits.** No card capture to hold a slot, which is the usual fix for
  no-shows in clinics.
- **No voice handling.** The agent does not answer calls, record them or
  transcribe them, and there is no IVR. A missed call is a status callback.
- **No Outlook or CalDAV calendar.** Google only.
- **No two way customer history sync.** It reads its own bookings and the
  calendar's busy times. It does not import an existing diary from Cliniko,
  Fresha, Dentally or a spreadsheet, so a new deployment starts empty.
- **The dashboard has one password, not accounts.** No roles, no login, no audit
  of who looked.
- **No reporting beyond today.** No weekly numbers, no export, no conversion
  rate over time.
- **Compliance is on the operator.** Opt-out is honoured and quiet hours are
  respected, but WhatsApp template approval, SMS sender registration, and the
  data handling rules for medical customers are the business's job. Nothing here
  is HIPAA certified.
- **One language, one timezone.** Templates are English and quiet hours assume a
  single local time.

## License

MIT.
