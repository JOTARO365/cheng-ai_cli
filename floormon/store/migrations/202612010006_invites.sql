-- 202612010006_invites.sql
-- One-time invitation links: a department member sets their own password.
-- Idempotent.  New object only.

CREATE TABLE IF NOT EXISTS fm_invite (
    token_hash  text        PRIMARY KEY,          -- SHA-256 of the token in the link
    username    text        NOT NULL REFERENCES fm_user (username) ON DELETE CASCADE,
    created_by  text        NOT NULL,
    created_at  timestamptz NOT NULL,
    expires_at  timestamptz NOT NULL,
    used_at     timestamptz,
    revoked     boolean     NOT NULL DEFAULT false
);

CREATE INDEX IF NOT EXISTS idx_fm_invite_user ON fm_invite (username);

-- Only the server's role; used and revoked links are kept.
REVOKE ALL ON TABLE fm_invite FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE fm_invite TO fm_control;
