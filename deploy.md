# Deploying on a cheap VPS

A 2 GB instance at any provider is enough. The agent is one Python process and a
database file.

## 1. Point a domain at the server

You need a hostname because Twilio and Meta will call it. `agent.example.com`
pointing at the server's IP is fine.

## 2. Install Docker

```bash
curl -fsSL https://get.docker.com | sh
```

## 3. Put the code on the server

```bash
git clone https://github.com/siddharthrambhotla/missed-call-recovery-agent.git
cd missed-call-recovery-agent
cp .env.example .env
```

Fill in `.env` with the business name, the messaging channel and the provider
credentials. Leave `MESSAGING_CHANNEL=console` for a first boot to see the
dashboard fill up with nothing being sent anywhere.

## 4. Start it

```bash
docker compose up -d --build
docker compose logs -f app
```

The app listens on port 8080. The worker container runs `tick` and `drain` every
minute, which is what sends reminders and retries failed messages.

## 5. Put TLS in front of it

Caddy is the shortest path:

```bash
sudo apt-get install -y caddy
```

```
# /etc/caddy/Caddyfile
agent.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

```bash
sudo systemctl reload caddy
```

Twilio and Meta both require https on a public hostname.

## 6. Point the providers at it

Twilio, on the phone number:

- Voice: "A call comes in" to `https://agent.example.com/webhooks/twilio/voice` (HTTP POST)
- Voice: "Call status changes" to the same URL
- Messaging: "A message comes in" to `https://agent.example.com/webhooks/twilio/sms`

If you use the voice escalation, set `VOICE_CHANNEL=twilio`, `VOICE_ESCALATION=on`
and `TWILIO_STATUS_CALLBACK_URL=https://agent.example.com/webhooks/twilio/call-status`
in `.env`. That last URL is where Twilio reports how each outbound call ended, and
the agent uses it to decide whether to keep the booking or write it off.

Meta, in the app dashboard:

- Callback URL `https://agent.example.com/webhooks/whatsapp`
- Verify token: the same string as `WHATSAPP_VERIFY_TOKEN`
- Subscribe to the `messages` field

Google Calendar, once:

```bash
docker compose exec app python -m missed_call_agent.cli google-auth
```

Open the printed URL, approve, then run the command again with `--code` and put
the printed refresh token in `GOOGLE_REFRESH_TOKEN`.

## 7. Check it

```bash
curl https://agent.example.com/health
```

The dashboard is at `https://agent.example.com/dashboard`. Set `DASHBOARD_TOKEN`
to something long if the page should not be open to anyone with the link.

## 8. Backups

The whole state is the database. On SQLite that is one file:

```bash
docker run --rm -v missed-call-recovery-agent_agent-data:/data -v "$PWD":/backup \
  alpine tar czf /backup/agent-$(date +%F).tar.gz -C /data .
```

On Postgres, `pg_dump` on a nightly cron.

## 9. Upgrades

```bash
git pull
docker compose up -d --build
```

Migrations run on boot, so an upgrade is a restart. Running the old version
against a migrated database is the only thing to avoid, which is why the worker
and the app are restarted together.

## What this setup does not include

No metrics server, no log shipping, no alerting on dead letters beyond the
dashboard. If the process dies, Docker restarts it. If the disk fills, nothing
tells you. A real deployment for a paying customer should add a health check from
outside and an alert on the dead letter count.
