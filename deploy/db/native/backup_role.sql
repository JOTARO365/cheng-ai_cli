-- The role that takes backups and runs restore tests (T-100).  Created by scripts\db\create_backup_role.ps1,
-- which sets :pw from the password file (never on a command line).
-- It can read everything (tables, sequences, row-level security bypassed) so a dump is complete, and create
-- a scratch database for the restore test.  It cannot change or delete data in the live database.
CREATE ROLE fm_backup LOGIN PASSWORD :'pw' BYPASSRLS CREATEDB NOSUPERUSER NOCREATEROLE;
GRANT pg_read_all_data TO fm_backup;
GRANT CONNECT ON DATABASE vissanix_uat TO fm_backup;
