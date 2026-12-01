-- 202612010005_work_approvals.sql
-- Approval of work order steps that interrupt service, and which SLA warning a
-- ticket has already sent.
-- Idempotent.  One new column (with a default) and one new table.

ALTER TABLE fm_ticket ADD COLUMN IF NOT EXISTS sla_notified text NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS fm_work_approval (
    approval_id   bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    wo_id         bigint      NOT NULL REFERENCES fm_work_order (wo_id),
    step_index    integer     NOT NULL,
    step_key      text        NOT NULL DEFAULT '',   -- what exactly was asked for
    device_id     text        NOT NULL DEFAULT '',
    impact        text        NOT NULL DEFAULT '',
    reason        text        NOT NULL DEFAULT '' CHECK (char_length(reason) <= 500),
    status        text        NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled',
                                    'used', 'expired')),
    requested_by  text        NOT NULL,
    created_at    timestamptz NOT NULL,
    expires_at    timestamptz NOT NULL,
    decided_by    text        NOT NULL DEFAULT '',
    decided_at    timestamptz,
    decision_note text        NOT NULL DEFAULT '' CHECK (char_length(decision_note) <= 500),
    self_approved boolean     NOT NULL DEFAULT false,
    used_at       timestamptz
);

-- One request in play per step.
CREATE UNIQUE INDEX IF NOT EXISTS uq_fm_work_approval_open ON fm_work_approval (wo_id, step_index)
    WHERE status IN ('pending', 'approved');
CREATE INDEX IF NOT EXISTS idx_fm_work_approval_status ON fm_work_approval (status, created_at);

-- Only the server's role; decisions are kept, never deleted.
REVOKE ALL ON TABLE fm_work_approval FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE fm_work_approval TO fm_control;
