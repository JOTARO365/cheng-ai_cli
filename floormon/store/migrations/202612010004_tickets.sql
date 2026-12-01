-- 202612010004_tickets.sql
-- Tickets and on-site work orders (parts of T-48 and T-25).
-- Idempotent.  New objects only.

CREATE TABLE IF NOT EXISTS fm_ticket (
    ticket_id   bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title       text        NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
    detail      text        NOT NULL DEFAULT '' CHECK (char_length(detail) <= 2000),
    reporter    text        NOT NULL DEFAULT '' CHECK (char_length(reporter) <= 100),
    priority    text        NOT NULL CHECK (priority IN ('P1', 'P2', 'P3', 'P4')),
    status      text        NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'in_progress', 'done', 'cancelled')),
    assignee    text        NOT NULL DEFAULT '',
    device_id   text        NOT NULL DEFAULT '',
    incident_id text        NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL,
    created_by  text        NOT NULL,
    updated_at  timestamptz NOT NULL,
    due_at      timestamptz NOT NULL,
    closed_at   timestamptz
);

-- One live ticket per incident.
CREATE UNIQUE INDEX IF NOT EXISTS uq_fm_ticket_incident ON fm_ticket (incident_id)
    WHERE incident_id <> '' AND status <> 'cancelled';
CREATE INDEX IF NOT EXISTS idx_fm_ticket_status ON fm_ticket (status, due_at);

CREATE TABLE IF NOT EXISTS fm_work_order (
    wo_id       bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ticket_id   bigint      NOT NULL REFERENCES fm_ticket (ticket_id),
    status      text        NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'en_route', 'on_site', 'verifying', 'done',
                                  'escalated', 'cancelled')),
    body        jsonb       NOT NULL,          -- steps, tools, report (never a password)
    version     integer     NOT NULL DEFAULT 1,
    created_at  timestamptz NOT NULL,
    created_by  text        NOT NULL,
    updated_at  timestamptz NOT NULL,
    closed_at   timestamptz
);

-- One unfinished work order per ticket.
CREATE UNIQUE INDEX IF NOT EXISTS uq_fm_work_order_open ON fm_work_order (ticket_id)
    WHERE status NOT IN ('done', 'cancelled');

-- Only the server's role, and nothing is ever deleted: tickets are cancelled.
REVOKE ALL ON TABLE fm_ticket, fm_work_order FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE fm_ticket, fm_work_order TO fm_control;
