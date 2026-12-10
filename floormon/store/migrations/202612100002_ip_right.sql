-- 202612100002_ip_right.sql
-- The IP plan page (SET-IP, owner approved 2026-12-10): a second per-account right, to edit the plan.  Same table as the MAC right.  Idempotent; nothing is removed.

ALTER TABLE fm_right_grant DROP CONSTRAINT IF EXISTS fm_right_grant_right_name_check;
ALTER TABLE fm_right_grant ADD CONSTRAINT fm_right_grant_right_name_check CHECK (right_name IN ('mac.manage', 'ip.manage'));
