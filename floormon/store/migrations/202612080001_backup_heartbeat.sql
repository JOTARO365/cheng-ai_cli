-- 202612080001_backup_heartbeat.sql
-- T-45: what the backup jobs reported (one row per job and moment) and the restore tests.  A repeated report of the same moment is one row.
-- Idempotent.  Two new tables; nothing existing is changed.
-- NOT YET APPLIED to any database: the migration runner applies it when the server starts, or the owner runs it after reading it.

CREATE TABLE IF NOT EXISTS fm_backup_heartbeat (
    job   text        NOT NULL CHECK (char_length(job) BETWEEN 1 AND 64),
    at    timestamptz NOT NULL,
    size  bigint      NOT NULL CHECK (size >= 0),
    ok    boolean     NOT NULL,
    PRIMARY KEY (job, at)
);

CREATE TABLE IF NOT EXISTS fm_restore_test (
    at     timestamptz PRIMARY KEY,
    passed boolean     NOT NULL
);

REVOKE ALL ON TABLE fm_backup_heartbeat, fm_restore_test FROM PUBLIC;
GRANT SELECT, INSERT ON TABLE fm_backup_heartbeat, fm_restore_test TO fm_control;      -- never update or delete: a report is history
