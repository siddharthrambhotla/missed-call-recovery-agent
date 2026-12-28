-- Delivery state on every outbound message, so a provider outage cannot lose a customer.
ALTER TABLE messages ADD COLUMN status TEXT NOT NULL DEFAULT 'queued';
ALTER TABLE messages ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN next_attempt_at TEXT;
ALTER TABLE messages ADD COLUMN last_error TEXT;
ALTER TABLE messages ADD COLUMN sent_at TEXT;

CREATE INDEX IF NOT EXISTS idx_messages_status ON messages (status, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_messages_at ON messages (at);
