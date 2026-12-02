-- 202612020001_approvals.sql
-- T-61 (SEC-1): approvals bound to a hash of what was asked for, used once, and the
-- result of each approved action.  See docs/APPROVALS.md.
-- Idempotent.  Two new tables; nothing existing is changed.
-- NOT YET APPLIED to any database: the owner runs the migration after reading it.

CREATE TABLE IF NOT EXISTS fm_approval (
    approval_id    text        PRIMARY KEY CHECK (approval_id ~ '^[0-9a-f]{32}$'),
    action_type    text        NOT NULL CHECK (char_length(action_type) BETWEEN 1 AND 80),
    args_canonical text        NOT NULL CHECK (char_length(args_canonical) <= 8000),
    args_hash      text        NOT NULL CHECK (args_hash ~ '^[0-9a-f]{64}$'),
    requester_sub  text        NOT NULL,
    requester_kind text        NOT NULL CHECK (requester_kind IN ('human', 'human-anon', 'system')),
    risk           text        NOT NULL CHECK (risk IN ('R1', 'R2', 'R3')),
    approvers      jsonb       NOT NULL DEFAULT '[]'::jsonb,   -- [{sub, role, ts}], appended only
    target_ref     text        NOT NULL DEFAULT '',
    created        timestamptz NOT NULL,
    expires        timestamptz NOT NULL,
    rejected_by    text        NOT NULL DEFAULT '',
    rejected_ts    timestamptz,
    used_ts        timestamptz,
    nonce          text        NOT NULL UNIQUE CHECK (nonce ~ '^[0-9a-f]{32}$'),
    CHECK (expires > created)
);

CREATE INDEX IF NOT EXISTS idx_fm_approval_requester ON fm_approval (requester_sub, created);

-- Every change of state of an approved action.  Insert-only: a row is never changed or deleted.
-- The approval id is the idempotency key: an executor looks here before it does anything.
CREATE TABLE IF NOT EXISTS fm_approval_result (
    result_id   bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    approval_id text        NOT NULL REFERENCES fm_approval (approval_id),
    state       text        NOT NULL CHECK (state IN ('executing', 'done', 'failed', 'unknown')),
    ts          timestamptz NOT NULL,
    note        text        NOT NULL DEFAULT '' CHECK (char_length(note) <= 500)
);

CREATE INDEX IF NOT EXISTS idx_fm_approval_result_approval ON fm_approval_result (approval_id, result_id);

REVOKE ALL ON TABLE fm_approval FROM PUBLIC;
REVOKE ALL ON TABLE fm_approval_result FROM PUBLIC;
-- The server's role may create approvals and add approvers / mark one used, never delete.
GRANT SELECT, INSERT, UPDATE ON TABLE fm_approval TO fm_control;
GRANT SELECT, INSERT ON TABLE fm_approval_result TO fm_control;
-- The executor's own read-only / insert-only role is added with T-63.
