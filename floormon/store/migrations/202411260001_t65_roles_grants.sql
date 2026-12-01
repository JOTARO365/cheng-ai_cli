-- 202411260001_t65_roles_grants.sql
-- T-65: PostgreSQL roles, grants, and T-65 test template objects.
-- Migration runner (T-02) tracks this file by checksum; do not modify after merging.
--
-- SCOPE: roles + grants + example test tables only.
-- Real fm_audit, fm_status etc. belong to T-02 (which also owns the migration runner).
-- 'netops' role intentionally omitted (future, A-69, not created in this round).
--
-- Idempotent: safe to run again (uses IF NOT EXISTS / DO blocks throughout).

-- ─────────────────────────────────────────────
-- 1. Roles (no passwords here — set by scripts/db/setup_roles.sh)
-- ─────────────────────────────────────────────

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_control') THEN
    CREATE ROLE fm_control WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_exec_accounts') THEN
    CREATE ROLE fm_exec_accounts WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_exec_workspace') THEN
    CREATE ROLE fm_exec_workspace WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_exec_notify') THEN
    CREATE ROLE fm_exec_notify WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_exec_probe') THEN
    CREATE ROLE fm_exec_probe WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_audit_writer') THEN
    CREATE ROLE fm_audit_writer WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_analyst_ro') THEN
    CREATE ROLE fm_analyst_ro WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_migrator') THEN
    CREATE ROLE fm_migrator WITH LOGIN;
  END IF;
END $$;

-- Department roles (7 departments per ARCHITECTURE §5.26 / TASKS T-65)
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_dept_it') THEN
    CREATE ROLE fm_dept_it WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_dept_management') THEN
    CREATE ROLE fm_dept_management WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_dept_sales') THEN
    CREATE ROLE fm_dept_sales WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_dept_accounting') THEN
    CREATE ROLE fm_dept_accounting WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_dept_purchasing') THEN
    CREATE ROLE fm_dept_purchasing WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_dept_hr') THEN
    CREATE ROLE fm_dept_hr WITH LOGIN;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fm_dept_production') THEN
    CREATE ROLE fm_dept_production WITH LOGIN;
  END IF;
END $$;

-- ─────────────────────────────────────────────
-- 2. Enable required extensions
-- ─────────────────────────────────────────────

-- pg_trgm: trigram similarity for Thai-aware text search (see ARCHITECTURE §5.26).
-- Ships with postgresql-contrib in the postgres:16 Docker image.
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ─────────────────────────────────────────────
-- 3. Database and schema grants
-- ─────────────────────────────────────────────

GRANT CONNECT ON DATABASE cheng TO
  fm_control, fm_exec_accounts, fm_exec_workspace, fm_exec_notify, fm_exec_probe,
  fm_audit_writer, fm_analyst_ro, fm_migrator,
  fm_dept_it, fm_dept_management, fm_dept_sales, fm_dept_accounting,
  fm_dept_purchasing, fm_dept_hr, fm_dept_production;

GRANT USAGE ON SCHEMA public TO
  fm_control, fm_exec_accounts, fm_exec_workspace, fm_exec_notify, fm_exec_probe,
  fm_audit_writer, fm_analyst_ro, fm_migrator,
  fm_dept_it, fm_dept_management, fm_dept_sales, fm_dept_accounting,
  fm_dept_purchasing, fm_dept_hr, fm_dept_production;

-- fm_migrator: needs DDL rights to create tables during migration.
-- Used ONLY during migration; not used at runtime (AF §5.26).
GRANT ALL PRIVILEGES ON DATABASE cheng TO fm_migrator;
GRANT ALL PRIVILEGES ON SCHEMA public TO fm_migrator;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT ALL ON TABLES TO fm_migrator;

-- ─────────────────────────────────────────────
-- 4. T-65 example test tables (not production tables)
--    Used by tests/floormon/test_db_roles.py for acceptance validation.
--    Real tables (fm_audit, fm_status, etc.) belong to T-02.
-- ─────────────────────────────────────────────

-- 4a. Append-only test table (models fm_audit behavior)
CREATE TABLE IF NOT EXISTS fm_t65_test_audit (
  id          bigserial PRIMARY KEY,
  event_ts    timestamptz NOT NULL DEFAULT now(),
  actor       text        NOT NULL,
  action      text        NOT NULL,
  detail      jsonb
);

-- REVOKE destructive operations from fm_audit_writer (INSERT only).
-- WHY REVOKE before GRANT: ensures clean slate on re-run.
REVOKE ALL ON TABLE fm_t65_test_audit FROM fm_audit_writer;
GRANT INSERT ON TABLE fm_t65_test_audit TO fm_audit_writer;
-- fm_control reads audit for dashboard; cannot modify.
GRANT SELECT ON TABLE fm_t65_test_audit TO fm_control;

-- Trigger prevents UPDATE/DELETE even by roles with higher grants (defense-in-depth).
-- REVOKE handles fm_audit_writer; trigger handles superuser and future mistakes.
CREATE OR REPLACE FUNCTION fn_t65_audit_write_only()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  -- WHY trigger not just REVOKE: superuser can override REVOKE; trigger cannot be bypassed
  -- (except by disabling it, which is an auditable superuser action).
  RAISE EXCEPTION 'fm_t65_test_audit is append-only: % on row % is forbidden',
    TG_OP, OLD.id;
END;
$$;

DROP TRIGGER IF EXISTS trg_t65_audit_no_modify ON fm_t65_test_audit;
CREATE TRIGGER trg_t65_audit_no_modify
  BEFORE UPDATE OR DELETE ON fm_t65_test_audit
  FOR EACH ROW EXECUTE FUNCTION fn_t65_audit_write_only();

-- 4b. Result table for fm_exec_* (models action-executor output tables)
CREATE TABLE IF NOT EXISTS fm_t65_test_result (
  id          bigserial PRIMARY KEY,
  created_ts  timestamptz NOT NULL DEFAULT now(),
  exec_type   text        NOT NULL,
  payload     jsonb
);

-- fm_exec_* roles each get INSERT + SELECT on result table (minimum needed).
-- fm_control reads results; fm_analyst_ro sees summary view only (not raw table).
REVOKE ALL ON TABLE fm_t65_test_result FROM
  fm_exec_accounts, fm_exec_workspace, fm_exec_notify, fm_exec_probe;
GRANT INSERT, SELECT ON TABLE fm_t65_test_result TO
  fm_exec_accounts, fm_exec_workspace, fm_exec_notify, fm_exec_probe;
GRANT SELECT ON TABLE fm_t65_test_result TO fm_control;

-- 4c. Source table for fm_analyst_ro view (models case summary)
CREATE TABLE IF NOT EXISTS fm_t65_test_source (
  id      bigserial PRIMARY KEY,
  dept    text NOT NULL,
  status  text NOT NULL,
  note    text
);

-- fm_analyst_ro does NOT get direct table access — view only (AF §5.26).
REVOKE ALL ON TABLE fm_t65_test_source FROM fm_analyst_ro;
GRANT SELECT ON TABLE fm_t65_test_source TO fm_control;

CREATE OR REPLACE VIEW fm_t65_test_summary AS
  SELECT dept, status, count(*) AS cnt
  FROM fm_t65_test_source
  GROUP BY dept, status;

-- fm_analyst_ro sees only the view, not the underlying table.
GRANT SELECT ON fm_t65_test_summary TO fm_analyst_ro;

-- 4d. Dept-partitioned table for RLS testing (models fm_case behavior)
CREATE TABLE IF NOT EXISTS fm_t65_test_dept_data (
  id          bigserial PRIMARY KEY,
  dept        text NOT NULL,
  content     text
);

-- Enable Row-Level Security.
ALTER TABLE fm_t65_test_dept_data ENABLE ROW LEVEL SECURITY;

-- WHY current_user not GUC: SET fm.dept='B' can be called by anyone who has
-- fm_control role. current_user is set by the AUTHENTICATED ROLE, not by a
-- session variable (AUDIT A-48, AF §5.26).
-- Policy: each fm_dept_* role sees only rows where dept = their role suffix.
DROP POLICY IF EXISTS fm_dept_rls ON fm_t65_test_dept_data;
CREATE POLICY fm_dept_rls ON fm_t65_test_dept_data
  FOR ALL
  USING (dept = replace(current_user, 'fm_dept_', ''));

-- fm_control bypasses RLS for cross-dept view (IT dashboard).
-- WHY FORCE ROW LEVEL SECURITY: even the table owner must match a policy
-- (defense-in-depth; without this, owner bypasses RLS silently).
-- WHY BYPASSRLS on fm_control: control plane needs cross-dept visibility
-- for the IT dashboard; this is intentional and documented (AF §5.26).
ALTER TABLE fm_t65_test_dept_data FORCE ROW LEVEL SECURITY;
ALTER ROLE fm_control BYPASSRLS;

-- Grant table access to dept roles and fm_control.
REVOKE ALL ON TABLE fm_t65_test_dept_data FROM
  fm_dept_it, fm_dept_management, fm_dept_sales, fm_dept_accounting,
  fm_dept_purchasing, fm_dept_hr, fm_dept_production;
GRANT SELECT, INSERT ON TABLE fm_t65_test_dept_data TO
  fm_dept_it, fm_dept_management, fm_dept_sales, fm_dept_accounting,
  fm_dept_purchasing, fm_dept_hr, fm_dept_production;
GRANT ALL ON TABLE fm_t65_test_dept_data TO fm_control;

-- Sequences needed for INSERT by exec/dept/audit_writer roles.
GRANT USAGE ON SEQUENCE fm_t65_test_audit_id_seq TO fm_audit_writer;
GRANT USAGE ON SEQUENCE fm_t65_test_result_id_seq TO
  fm_exec_accounts, fm_exec_workspace, fm_exec_notify, fm_exec_probe;
GRANT USAGE ON SEQUENCE fm_t65_test_dept_data_id_seq TO
  fm_dept_it, fm_dept_management, fm_dept_sales, fm_dept_accounting,
  fm_dept_purchasing, fm_dept_hr, fm_dept_production;
