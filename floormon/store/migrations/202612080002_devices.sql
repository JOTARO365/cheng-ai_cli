-- 202612080002_devices.sql
-- T-89 / T-46 / T-92 (schema from AF section 5.32): the one table of device identity (fm_device), its history (fm_device_event, INSERT-only), where each device is now
-- (fm_device_location) and the asset extension (fm_asset, FK to fm_device).  Idempotent.  Four new tables; nothing existing is changed.
-- The system never writes to the network from these tables.  Retention of fm_device_event and fm_device_location is a separate job (AF A-80), not built yet.
-- NOT YET APPLIED to any database: the migration runner applies it when the server starts, or the owner runs it after reading it.

CREATE TABLE IF NOT EXISTS fm_device (
    device_id            text        PRIMARY KEY CHECK (device_id ~ '^[A-Za-z0-9._-]{1,64}$'),
    mac                  text        CHECK (mac IS NULL OR mac ~ '^[0-9a-f]{2}(:[0-9a-f]{2}){5}$'),
    name                 text        NOT NULL DEFAULT '' CHECK (char_length(name) <= 120),
    kind                 text        NOT NULL CHECK (kind ~ '^[a-z_]{2,24}$'),
    dept                 text        NOT NULL DEFAULT '' CHECK (char_length(dept) <= 40),
    ot                   boolean     NOT NULL DEFAULT false,
    ticket_on_move       boolean     NOT NULL DEFAULT false,      -- set per device: only these get a ticket opened by the system when they are found elsewhere (no spam)
    expected_location_id text        NOT NULL DEFAULT '' CHECK (char_length(expected_location_id) <= 64),
    expected_ip          inet,
    ip_assignment        text        NOT NULL DEFAULT 'dhcp' CHECK (ip_assignment IN ('static', 'dhcp_reservation', 'dhcp')),
    state                text        NOT NULL DEFAULT 'normal' CHECK (state IN ('normal', 'moving', 'lost', 'found_unlocated', 'relocated_stale_ip', 'relocated_ok', 'ip_conflict', 'zone_breach', 'resolved')),
    last_seen_ts         timestamptz,
    last_seen_ip         inet,
    last_seen_location   text        NOT NULL DEFAULT '' CHECK (char_length(last_seen_location) <= 64),
    -- what the relocation checker (T-90) needs to carry across a restart; without these it would start again from "normal" and forget a lost device
    lost_since           timestamptz,
    moving_until         timestamptz,
    fails                integer     NOT NULL DEFAULT 0 CHECK (fails >= 0 AND fails <= 1000),
    oks                  integer     NOT NULL DEFAULT 0 CHECK (oks >= 0 AND oks <= 1000),
    stale_told           boolean     NOT NULL DEFAULT false,
    created              timestamptz NOT NULL DEFAULT now(),
    updated              timestamptz NOT NULL DEFAULT now()
);
-- one identity per MAC: the same MAC imported twice is the same row (a randomised MAC is refused by the code before it gets here)
CREATE UNIQUE INDEX IF NOT EXISTS uq_fm_device_mac ON fm_device (mac) WHERE mac IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_fm_device_state ON fm_device (state) WHERE state <> 'normal';

CREATE TABLE IF NOT EXISTS fm_device_event (
    event_id  bigserial   PRIMARY KEY,
    device_id text        NOT NULL REFERENCES fm_device (device_id),
    kind      text        NOT NULL CHECK (kind IN ('lost', 'found', 'relocated', 'ip_mismatch', 'ip_conflict', 'resolved', 'moving', 'declared', 'zone_breach', 'returned', 'zone_cleared', 'found_unlocated')),
    at        timestamptz NOT NULL,
    detail    jsonb       NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_fm_device_event_device ON fm_device_event (device_id, at DESC);

CREATE TABLE IF NOT EXISTS fm_device_location (
    device_id   text        PRIMARY KEY REFERENCES fm_device (device_id),
    source      text        NOT NULL CHECK (source IN ('device', 'declared', 'user_reported', 'unknown')),
    confidence  real        NOT NULL DEFAULT 0 CHECK (confidence >= 0 AND confidence <= 1),
    location_id text        NOT NULL DEFAULT '' CHECK (char_length(location_id) <= 64),
    confirmed   boolean     NOT NULL DEFAULT false,
    observed_ts timestamptz NOT NULL,
    expires_ts  timestamptz
);

CREATE TABLE IF NOT EXISTS fm_asset (
    device_id     text        PRIMARY KEY REFERENCES fm_device (device_id),
    owner_ref     text        NOT NULL DEFAULT '' CHECK (char_length(owner_ref) <= 60),
    serial        text        NOT NULL DEFAULT '' CHECK (char_length(serial) <= 60),
    model         text        NOT NULL DEFAULT '' CHECK (char_length(model) <= 80),
    os_version    text        NOT NULL DEFAULT '' CHECK (char_length(os_version) <= 60),
    warranty_until date,
    last_patch_ts timestamptz,
    source        text        NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'csv', 'sheets', 'osquery', 'google_device', 'discovery')),
    note          text        NOT NULL DEFAULT '' CHECK (char_length(note) <= 200),
    updated       timestamptz NOT NULL DEFAULT now()
);

REVOKE ALL ON TABLE fm_device, fm_device_event, fm_device_location, fm_asset FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE fm_device, fm_device_location, fm_asset TO fm_control;
GRANT SELECT, INSERT ON TABLE fm_device_event TO fm_control;                         -- history: never updated, never deleted by the application
GRANT USAGE ON SEQUENCE fm_device_event_event_id_seq TO fm_control;
