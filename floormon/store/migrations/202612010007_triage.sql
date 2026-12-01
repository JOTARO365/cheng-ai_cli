-- 202612010007_triage.sql
-- What the AI proposed for a ticket, and what IT decided about it.
-- Idempotent.  One new table.

CREATE TABLE IF NOT EXISTS fm_ticket_triage (
    triage_id    bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ticket_id    bigint      NOT NULL REFERENCES fm_ticket (ticket_id),
    status       text        NOT NULL CHECK (status IN ('proposed', 'approved', 'rejected',
                                                        'superseded')),
    verdict      text        NOT NULL CHECK (verdict IN ('ai', 'human')),
    action       text        NOT NULL DEFAULT '',
    body         jsonb       NOT NULL,          -- the proposal as checked by the server
    provider     text        NOT NULL,
    model        text        NOT NULL DEFAULT '',
    requested_by text        NOT NULL,
    created_at   timestamptz NOT NULL,
    decided_by   text        NOT NULL DEFAULT '',
    decided_at   timestamptz,
    reply        text        NOT NULL DEFAULT '' CHECK (char_length(reply) <= 2000)
);

-- One proposal waits per ticket.
CREATE UNIQUE INDEX IF NOT EXISTS uq_fm_ticket_triage_waiting ON fm_ticket_triage (ticket_id)
    WHERE status = 'proposed';
CREATE INDEX IF NOT EXISTS idx_fm_ticket_triage_ticket ON fm_ticket_triage (ticket_id, triage_id);

-- Only the server's role; proposals and decisions are kept, never deleted.
REVOKE ALL ON TABLE fm_ticket_triage FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE fm_ticket_triage TO fm_control;
