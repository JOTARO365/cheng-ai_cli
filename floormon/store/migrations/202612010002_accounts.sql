-- 202612010002_accounts.sql
-- T-42: users (user name + password, owner decision 2026-12-01) and sessions.
-- Idempotent.  New objects only.

CREATE TABLE IF NOT EXISTS fm_user (
    username      text        PRIMARY KEY
                  CHECK (username ~ '^[a-z0-9][a-z0-9._-]{2,31}$'),
    name          text        NOT NULL,
    role          text        NOT NULL
                  CHECK (role IN ('owner', 'it_admin', 'it_staff', 'dept_member', 'guest')),
    dept          text,
    status        text        NOT NULL DEFAULT 'active'
                  CHECK (status IN ('active', 'disabled')),
    password_hash text        NOT NULL,          -- scrypt; never the password
    must_change   boolean     NOT NULL DEFAULT false,
    created_at    timestamptz NOT NULL DEFAULT now(),
    created_by    text        NOT NULL,
    last_login_at timestamptz
);

CREATE TABLE IF NOT EXISTS fm_session (
    token_hash    text        PRIMARY KEY,       -- SHA-256 of the cookie value
    username      text        NOT NULL REFERENCES fm_user (username) ON DELETE CASCADE,
    created_at    timestamptz NOT NULL,
    expires_at    timestamptz NOT NULL,
    last_seen_at  timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fm_session_user ON fm_session (username);

-- Only the server's role.  No grant to the read-only analyst or department roles:
-- they must never see password hashes or sessions.  Users are disabled, not deleted.
REVOKE ALL ON TABLE fm_user, fm_session FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE fm_user TO fm_control;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE fm_session TO fm_control;
