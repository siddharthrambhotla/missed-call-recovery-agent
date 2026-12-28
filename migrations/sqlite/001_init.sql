-- Core tables for the missed-call agent.
CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL UNIQUE,
    channel TEXT NOT NULL DEFAULT 'sms',
    opted_out INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS appointments (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    service TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'booked',
    reminder_sent_at TEXT,
    followups_sent INTEGER NOT NULL DEFAULT 0,
    external_event_id TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    phone TEXT NOT NULL,
    at TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    to_phone TEXT NOT NULL,
    channel TEXT NOT NULL,
    body TEXT NOT NULL,
    intent TEXT NOT NULL,
    at TEXT NOT NULL,
    customer_id TEXT,
    appointment_id TEXT,
    provider_id TEXT,
    direction TEXT NOT NULL DEFAULT 'outbound'
);

CREATE TABLE IF NOT EXISTS conversations (
    phone TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'new',
    appointment_id TEXT,
    slots TEXT NOT NULL DEFAULT '[]',
    last_outbound_at TEXT,
    followups INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
