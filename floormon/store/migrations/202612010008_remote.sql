-- 202612010008_remote.sql
-- Computers that run the agent, and the approved work they are asked to do.
-- Idempotent.  Two new tables.

CREATE TABLE IF NOT EXISTS fm_computer (
    computer_id  bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name         text        NOT NULL CHECK (char_length(name) BETWEEN 1 AND 60),
    code_hash    text        NOT NULL DEFAULT '',  -- one-time registration code, hashed
    code_expires timestamptz,
    token_hash   text        NOT NULL DEFAULT '',  -- the agent's own key, hashed
    hostname     text        NOT NULL DEFAULT '',
    created_by   text        NOT NULL,
    created_at   timestamptz NOT NULL,
    enrolled_at  timestamptz,
    last_seen    timestamptz,
    revoked_at   timestamptz
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_fm_computer_name ON fm_computer (lower(name))
    WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS fm_job (
    job_id        bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ticket_id     bigint      NOT NULL REFERENCES fm_ticket (ticket_id),
    computer_id   bigint      NOT NULL REFERENCES fm_computer (computer_id),
    runbook       text        NOT NULL,
    script        text        NOT NULL,            -- exactly what was approved
    sha256        text        NOT NULL,
    reason        text        NOT NULL DEFAULT '' CHECK (char_length(reason) <= 500),
    status        text        NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled', 'running',
                                    'done', 'failed', 'expired', 'unknown')),
    requested_by  text        NOT NULL,
    created_at    timestamptz NOT NULL,
    expires_at    timestamptz NOT NULL,
    decided_by    text        NOT NULL DEFAULT '',
    decided_at    timestamptz,
    decision_note text        NOT NULL DEFAULT '' CHECK (char_length(decision_note) <= 500),
    self_approved boolean     NOT NULL DEFAULT false,
    claimed_at    timestamptz,
    finished_at   timestamptz,
    exit_code     integer,
    output        text        NOT NULL DEFAULT '' CHECK (char_length(output) <= 8000)
);

-- The same work waits or runs once per computer.
CREATE UNIQUE INDEX IF NOT EXISTS uq_fm_job_open ON fm_job (computer_id, runbook)
    WHERE status IN ('pending', 'approved', 'running');
CREATE INDEX IF NOT EXISTS idx_fm_job_ticket ON fm_job (ticket_id, job_id);
CREATE INDEX IF NOT EXISTS idx_fm_job_computer ON fm_job (computer_id, status);

-- Only the server's role; the record of what ran is kept, never deleted.
REVOKE ALL ON TABLE fm_computer, fm_job FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE fm_computer, fm_job TO fm_control;
