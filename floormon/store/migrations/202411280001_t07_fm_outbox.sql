-- 202411280001_t07_fm_outbox.sql
-- T-07: fm_outbox — transactional outbox for alerts / notifications.
--
-- Owner: T-07 (server-worker). Do not modify after merging (checksum tracked).
-- Idempotent: safe to run again (uses IF NOT EXISTS throughout).
--
-- References: AF §5.25 ฌ, TASKS T-07.
--
-- Pattern (transactional outbox):
--   Writer inserts a row in the SAME transaction as the state change.
--   Sender reads pending rows, sends, marks sent_at.
--   On restart: rows with sent_at IS NULL are re-sent (at-least-once).
--   Once sent_at is set the row is never re-sent (idempotency at receiver side).

-- ─────────────────────────────────────────────
-- fm_outbox — pending alerts / notifications
-- ─────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS fm_outbox (
    id          bigserial   PRIMARY KEY,
    created_at  timestamptz NOT NULL DEFAULT now(),
    kind        text        NOT NULL,       -- alert | ws_event | notification
    payload     jsonb       NOT NULL,
    sent_at     timestamptz,                -- NULL = not yet sent
    attempts    int         NOT NULL DEFAULT 0,
    -- WHY next_retry: exponential back-off for external delivery channels (email/Line).
    -- For WS events back-off is irrelevant (in-process), but the column is shared.
    next_retry  timestamptz NOT NULL DEFAULT now()
);

-- Index for the sender's read: pending rows first, ordered by id for FIFO delivery.
CREATE INDEX IF NOT EXISTS idx_fm_outbox_pending
    ON fm_outbox (next_retry)
    WHERE sent_at IS NULL;

GRANT SELECT, INSERT, UPDATE ON TABLE fm_outbox TO fm_control;
GRANT USAGE, SELECT ON SEQUENCE fm_outbox_id_seq TO fm_control;
GRANT SELECT ON TABLE fm_outbox TO fm_analyst_ro;
