-- Quota checks and expiry both use UTC ISO-8601 timestamps from the Worker.
CREATE INDEX IF NOT EXISTS idx_chat_started ON chat_exchanges(started_at);

-- The first scheduled run after rollout starts one grace period. Redeploys
-- must never restart the clock or delete old records during migration.
CREATE TABLE IF NOT EXISTS chat_retention (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  activated_at TEXT NOT NULL
);
