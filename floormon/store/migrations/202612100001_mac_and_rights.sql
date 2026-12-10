-- 202612100001_mac_and_rights.sql
-- Owner decisions 2026-12-10 on managing a device's MAC (T-90): when it was learned and who confirmed it (on fm_device), and a per-account right to confirm or clear it
-- (the owner always may; anyone else only with a grant).  A MAC is never typed in by a person: it is cleared and learned again.  Idempotent; nothing is removed.

ALTER TABLE fm_device ADD COLUMN IF NOT EXISTS mac_learned_ts   timestamptz;
ALTER TABLE fm_device ADD COLUMN IF NOT EXISTS mac_confirmed_by text        NOT NULL DEFAULT '' CHECK (char_length(mac_confirmed_by) <= 64);
ALTER TABLE fm_device ADD COLUMN IF NOT EXISTS mac_confirmed_ts timestamptz;

CREATE TABLE IF NOT EXISTS fm_right_grant (
    username   text        NOT NULL CHECK (username ~ '^[a-z0-9][a-z0-9._-]{2,31}$'),
    right_name text        NOT NULL CHECK (right_name IN ('mac.manage')),
    granted_by text        NOT NULL CHECK (char_length(granted_by) <= 64),
    granted_ts timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (username, right_name)
);

REVOKE ALL ON TABLE fm_right_grant FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON TABLE fm_right_grant TO fm_control;          -- who granted and revoked is in the audit log
