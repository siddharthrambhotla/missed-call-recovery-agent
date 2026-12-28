-- Indexes the dashboard and the reminder scan rely on.
CREATE INDEX IF NOT EXISTS idx_appointments_starts ON appointments (starts_at, status);
CREATE INDEX IF NOT EXISTS idx_conversations_state ON conversations (state);
CREATE INDEX IF NOT EXISTS idx_events_phone ON events (phone, at);
