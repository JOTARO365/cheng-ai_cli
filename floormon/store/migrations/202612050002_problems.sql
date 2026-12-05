-- 202612050002_problems.sql
-- T-99: problem management records.  One row per problem; the record is a JSON document and every update
-- must name the revision it read (optimistic check), so two people cannot overwrite each other.
-- Idempotent.  One new table; nothing existing is changed.
-- NOT YET APPLIED to any database: the owner runs the migration after reading it.

CREATE TABLE IF NOT EXISTS fm_problem (
    problem_id text        PRIMARY KEY CHECK (problem_id ~ '^[0-9a-f]{12}$'),
    rev        integer     NOT NULL CHECK (rev >= 1),
    state      text        NOT NULL CHECK (char_length(state) BETWEEN 1 AND 20),
    signal_key text        NOT NULL DEFAULT '',
    doc        jsonb       NOT NULL,
    created    timestamptz NOT NULL,
    updated    timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fm_problem_state ON fm_problem (state, updated);
CREATE INDEX IF NOT EXISTS idx_fm_problem_signal ON fm_problem (signal_key) WHERE signal_key <> '';

REVOKE ALL ON TABLE fm_problem FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE fm_problem TO fm_control;      -- never delete: a problem is history
