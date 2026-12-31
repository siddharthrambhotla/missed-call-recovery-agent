-- Voice escalation, outbound idempotency and the WhatsApp window fallback.
ALTER TABLE messages ADD COLUMN idempotency_key TEXT;
ALTER TABLE messages ADD COLUMN channel_requested TEXT;
ALTER TABLE messages ADD COLUMN outcome TEXT;

-- One row per key. A retry or a duplicate webhook that recomputes the same key
-- cannot insert a second message.
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_idempotency ON messages (idempotency_key);
CREATE INDEX IF NOT EXISTS idx_messages_provider ON messages (provider_id);
