-- 202411260002_t02_fm_schema.sql
-- T-02: Core FM schema — fm_status, fm_status_history, fm_incident,
--       fm_lease, fm_run, fm_run_step, fm_audit (hash chain + append-only trigger).
--
-- Owner: T-02 (db-worker). Do not modify after merging (checksum tracked).
-- Idempotent: safe to run again (uses IF NOT EXISTS / DO blocks throughout).
--
-- References: AF §5.1, §5.4, §5.26, AUDIT A-47, TASKS T-02.

-- ─────────────────────────────────────────────
-- 1. fm_status — latest status per device
-- ─────────────────────────────────────────────
-- WHY upsert-only: probe results update this constantly; history goes to
-- fm_status_history (append-only) so we never lose transitions.

CREATE TABLE IF NOT EXISTS fm_status (
    device_id   text        PRIMARY KEY,
    status      text        NOT NULL,     -- OK | WARN | DOWN | UNKNOWN (§5.1)
    since       timestamptz NOT NULL DEFAULT now(),
    detail      text
);

GRANT SELECT, INSERT, UPDATE ON TABLE fm_status TO fm_control;
GRANT SELECT                  ON TABLE fm_status TO fm_analyst_ro;

-- ─────────────────────────────────────────────
-- 2. fm_status_history — monthly partition
-- ─────────────────────────────────────────────
-- WHY RANGE on recorded_at: each month becomes its own segment; old months
-- can be detached and archived without touching newer data.

CREATE TABLE IF NOT EXISTS fm_status_history (
    id          bigserial,
    device_id   text        NOT NULL,
    status      text        NOT NULL,
    since       timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    detail      text,
    PRIMARY KEY (id, recorded_at)       -- partition key must be in PK
) PARTITION BY RANGE (recorded_at);

-- Initial partition for 2026-11; expand monthly (T-64/T-65 maintenance job).
CREATE TABLE IF NOT EXISTS fm_status_history_202611
    PARTITION OF fm_status_history
    FOR VALUES FROM ('2026-11-01') TO ('2026-12-01');

-- Catch-all future partition (removed once monthly job is in place).
CREATE TABLE IF NOT EXISTS fm_status_history_202612
    PARTITION OF fm_status_history
    FOR VALUES FROM ('2026-12-01') TO ('2027-01-01');

CREATE INDEX IF NOT EXISTS idx_fm_status_history_device
    ON fm_status_history (device_id, recorded_at DESC);

GRANT SELECT, INSERT ON TABLE fm_status_history TO fm_control;
GRANT SELECT         ON TABLE fm_status_history TO fm_analyst_ro;

-- ─────────────────────────────────────────────
-- 3. fm_incident — incident records (§5.4)
-- ─────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS fm_incident (
    incident_id     uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    root_device_id  text,                       -- nullable: multi-root or unknown
    affected        text[]      NOT NULL DEFAULT '{}',
    status          text        NOT NULL DEFAULT 'open',  -- open | acknowledged | closed
    summary         text        NOT NULL,
    probable_cause  text,
    opened_at       timestamptz NOT NULL DEFAULT now(),
    acknowledged_at timestamptz,
    closed_at       timestamptz,
    detail          jsonb
);

CREATE INDEX IF NOT EXISTS idx_fm_incident_status
    ON fm_incident (status, opened_at DESC);

GRANT SELECT, INSERT, UPDATE ON TABLE fm_incident TO fm_control;
GRANT SELECT                  ON TABLE fm_incident TO fm_analyst_ro;

-- ─────────────────────────────────────────────
-- 4. fm_lease — scheduler lease (§5.26)
-- ─────────────────────────────────────────────
-- WHY compare-and-set via UPDATE … WHERE: atomic acquisition without locks;
-- a worker that misses the heartbeat window loses the lease automatically.

CREATE TABLE IF NOT EXISTS fm_lease (
    resource     text        PRIMARY KEY,
    holder       text        NOT NULL,
    expires_ts   timestamptz NOT NULL,
    heartbeat_ts timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE fm_lease TO fm_control;

-- ─────────────────────────────────────────────
-- 5. fm_run / fm_run_step — run tracking (§5.20)
-- ─────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS fm_run (
    run_id      uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    run_type    text        NOT NULL,
    status      text        NOT NULL DEFAULT 'running',  -- running | done | failed | cancelled
    started_at  timestamptz NOT NULL DEFAULT now(),
    ended_at    timestamptz,
    detail      jsonb
);

CREATE TABLE IF NOT EXISTS fm_run_step (
    step_id     bigserial   PRIMARY KEY,
    run_id      uuid        NOT NULL REFERENCES fm_run(run_id) ON DELETE CASCADE,
    step_name   text        NOT NULL,
    status      text        NOT NULL DEFAULT 'pending',  -- pending | running | done | failed
    started_at  timestamptz,
    ended_at    timestamptz,
    detail      jsonb
);

CREATE INDEX IF NOT EXISTS idx_fm_run_step_run
    ON fm_run_step (run_id, step_id);

GRANT SELECT, INSERT, UPDATE ON TABLE fm_run      TO fm_control;
GRANT SELECT, INSERT, UPDATE ON TABLE fm_run_step TO fm_control;

-- ─────────────────────────────────────────────
-- 6. fm_audit — append-only audit log + hash chain (AUDIT A-47)
-- ─────────────────────────────────────────────
-- WHY two-layer protection (REVOKE + trigger):
--   - REVOKE blocks fm_audit_writer from UPDATE/DELETE at the grant level.
--   - Trigger blocks even superuser (or future roles that gain broader grants).
--   See T-65 notes and DB_SETUP.md §Audit append-only defense.
-- WHY hash chain: each row's row_hash covers prev_hash + ts + actor + action +
--   detail, forming a Merkle chain for post-hoc tamper detection (AUDIT A-47).

CREATE TABLE IF NOT EXISTS fm_audit (
    id          bigserial   PRIMARY KEY,
    event_ts    timestamptz NOT NULL DEFAULT now(),
    actor       text        NOT NULL,
    action      text        NOT NULL,
    detail      jsonb,
    prev_hash   text,                   -- NULL for the very first row
    row_hash    text        NOT NULL    -- SHA-256(prev_hash||event_ts||actor||action||detail)
);

-- REVOKE destructive operations from fm_audit_writer (INSERT only).
REVOKE ALL      ON TABLE fm_audit FROM fm_audit_writer;
GRANT  INSERT   ON TABLE fm_audit TO   fm_audit_writer;
GRANT  SELECT   ON TABLE fm_audit TO   fm_control;
GRANT  USAGE    ON SEQUENCE fm_audit_id_seq TO fm_audit_writer;

-- fm_analyst_ro gets a view, not the raw table (mirror of T-65 pattern).
CREATE OR REPLACE VIEW fm_audit_summary AS
    SELECT id, event_ts, actor, action
    FROM fm_audit
    ORDER BY id DESC;

GRANT SELECT ON fm_audit_summary TO fm_analyst_ro;

-- Trigger: prevent UPDATE or DELETE on fm_audit rows.
CREATE OR REPLACE FUNCTION fn_fm_audit_write_only()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- WHY trigger not just REVOKE: superuser can override REVOKE; trigger cannot
    -- be bypassed without an auditable ALTER TABLE ... DISABLE TRIGGER.
    RAISE EXCEPTION 'fm_audit is append-only: % on row % is forbidden',
        TG_OP, OLD.id;
END;
$$;

DROP TRIGGER IF EXISTS trg_fm_audit_no_modify ON fm_audit;
CREATE TRIGGER trg_fm_audit_no_modify
    BEFORE UPDATE OR DELETE ON fm_audit
    FOR EACH ROW EXECUTE FUNCTION fn_fm_audit_write_only();
