-- 202612050001_changes.sql
-- T-98: change management records.  One row per change; the record is a JSON document and every update
-- must name the revision it read (optimistic check), so two people cannot overwrite each other.
-- Idempotent.  One new table; nothing existing is changed.
-- NOT YET APPLIED to any database: the owner runs the migration after reading it.

CREATE TABLE IF NOT EXISTS fm_change (
    change_id     text        PRIMARY KEY CHECK (change_id ~ '^[0-9a-f]{16}$'),
    rev           integer     NOT NULL CHECK (rev >= 1),
    state         text        NOT NULL CHECK (char_length(state) BETWEEN 1 AND 20),
    requester_sub text        NOT NULL,
    doc           jsonb       NOT NULL,
    created       timestamptz NOT NULL,
    updated       timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fm_change_state ON fm_change (state, updated);

REVOKE ALL ON TABLE fm_change FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE fm_change TO fm_control;      -- never delete: a change is history
