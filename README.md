# Missed-call and appointment reminder agent

A missed call is the cheapest booking a clinic loses. I built this to close that
gap. When a call goes unanswered, or an appointment is coming up, the customer
gets a text or a WhatsApp message straight away, can confirm, move or cancel with
one word, and the ones who go quiet get chased before the slot is wasted.

I wrote it for one business at a time: a dental clinic, a salon, a physio, a
letting agent or a home-service outfit with a phone number and a booking diary.
Everything it does is written to a SQLite file, and it stops the moment someone
says stop.

## Run the demo

Nothing to install beyond Python 3.10 or newer.

```bash
python3 -m missed_call_agent.cli demo
```

The demo replays a day at a sample dental practice from
`sample_data/clinic_day.json`: a missed call from a patient who already has a
booking, a reschedule, a cancellation that gets recovered, an unknown number that
needs a person, a no-show, and the follow-ups that go out when people stop
replying. It prints every message the agent would send, then the diary at the
end of the day.

```
09:12  missed_call  missed call from Priya Nair (has a booking tomorrow)
    -> [whatsapp] Priya Nair: Hi Priya, sorry we missed your call to Riverside Dental.
       You're still booked in for cleaning on Wed 30 Dec, 10:00 AM.
       Reply YES to confirm, 2 to move it, 3 to cancel.
09:20  message      Priya replies
    <- [inbound] yes
    -> [whatsapp] Priya Nair: Thanks Priya, you're confirmed for cleaning on Wed 30 Dec, 10:00 AM.
```

## What it does

**When a call is missed**

- If the caller already has a booking in the next three days, the reply mentions
  it and asks them to confirm, move or cancel.
- If they are not a customer yet, the reply offers a callback, a booking, or a
  way to opt out. A number I have no name for is greeted as "Hi there" rather
  than by its own phone number.
- Anything the agent cannot read, like "do you do implants?", goes to a person
  with a short holding message instead of a guess.

**Before an appointment**

- A confirmation request goes out inside the reminder window, 24 hours by
  default, and only once per booking.
- No answer means a nudge after a few hours, a second nudge, then the booking is
  marked lost so it stops being chased.

**When someone wants to move or cancel**

- Moving offers the next three free slots, worked out from opening hours and the
  bookings already in the diary.
- Cancelling still offers those slots, because a cancellation is the cheapest
  booking to win back.

**When someone does not turn up**

- The slot is marked as a no-show and a recovery message goes out the same day.

**Every message**

- Is written to the database with the reason it was sent, so the owner can see
  what happened to a customer without reading a log file.
- Respects quiet hours, 20:00 to 08:00 by default: a reply due at 23:40 goes out
  at 08:00.
- Stops for good when a customer replies STOP.

## Hooking it up to a real phone line

The engine never talks to a provider. It hands each message to a messenger
adapter, and there are four in `missed_call_agent/adapters.py`:

| Adapter | What it needs | What it is for |
| --- | --- | --- |
| `ConsoleMessenger` | nothing | the demo and the tests |
| `FileOutbox` | a file path | drafting messages for a person to send |
| `TwilioSMS` | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` | SMS in and out |
| `WhatsAppCloud` | `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID` | WhatsApp in and out |

Start the webhook server and point the provider at it:

```bash
export TWILIO_ACCOUNT_SID=... TWILIO_AUTH_TOKEN=... TWILIO_FROM_NUMBER=+1...
python3 -m missed_call_agent.cli serve --db agent.db --channel twilio --port 8080
```

| Route | What to point at it |
| --- | --- |
| `POST /webhooks/twilio/voice` | the Twilio number's voice status callback |
| `POST /webhooks/twilio/sms` | the Twilio number's "a message comes in" webhook |
| `POST /webhooks/whatsapp` | the WhatsApp Cloud API webhook |
| `GET /health` | your uptime check |

Twilio's `X-Twilio-Signature` is checked whenever `TWILIO_AUTH_TOKEN` is set, and
skipped when it is not, so local testing needs no secrets.

The time-based half, meaning reminders, no-shows and follow-ups, runs from cron
every 15 minutes against the same database:

```bash
*/15 * * * * cd /srv/missed-call-agent && python3 -m missed_call_agent.cli tick --db agent.db
```

## Changing how it sounds

Everything the customer reads lives in `missed_call_agent/policy.py`: the
business name, opening hours, how far ahead to remind, how long to wait before a
nudge, how many nudges, slot length, quiet hours, and every message template.
Nothing in the engine hard-codes a sentence, so a business can reword the whole
thing without touching the logic.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Fourteen tests cover the intent parser, the missed-call branches, duplicate
webhook handling, confirm, reschedule, cancel, opt-out, the reminder window and
the no-show recovery.

## How it fits together

```
webhook.py    HTTP in: Twilio and WhatsApp payloads become events
engine.py     decides what to say and moves each conversation to its next state
policy.py     hours, timing and the message templates a business would edit
store.py      SQLite: customers, appointments, events, messages, conversation state
adapters.py   the only place a paid provider is called
cli.py        demo, serve, tick
```

Two things worth knowing if you extend it:

- **Event ids are the idempotency key.** Providers retry webhooks, and the store
  refuses a second event with the same id, so a retry cannot double-text a
  customer.
- **State lives on the conversation, not the message.** Whether "1" means
  "confirm" or "the first slot" depends on what the agent last asked, so the
  conversation row holds the state and the slots that were offered.

## What I have not built yet

- **No calendar sync.** Appointments live in this agent's SQLite file. There is
  no Google Calendar, Cliniko, Fresha or Dentally connector yet, so a real
  deployment either needs one written or the diary needs to be fed in.
- **No voice handling.** Missed calls arrive as a provider status callback. The
  agent does not answer, record or transcribe calls, and there is no IVR.
- **No dashboard.** The owner sees the day through the message log and the
  summary the demo prints. There is no web UI and no export.
- **One language, one timezone.** Templates are English and quiet hours assume a
  single local time. Multi-location and multi-language are not done.
- **Slot booking is naive.** It walks opening hours and skips taken slots. It
  does not know about staff, rooms, per-treatment durations, holidays or buffers
  between appointments.
- **No payment or deposits.** No card capture, which is the usual fix for
  no-shows in clinics.
- **Provider webhooks are the only way in.** No email channel, no Instagram or
  Facebook DMs.
- **Compliance is on the operator.** Opt-out is honoured and quiet hours are
  respected, but WhatsApp template approval, SMS sender registration and data
  retention for medical customers are the business's job.

## License

MIT.
