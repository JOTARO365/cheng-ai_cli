# DB_SETUP.md — cheng_pg PostgreSQL container setup (T-65)

Developer guide for bringing up the CHENG Floor Monitor database container on
the development machine. Production setup (T-74, OS users, secrets rotation,
network hardening) is out of scope here.

---

## License note — CONFIRM WITH COMPANY BEFORE PRODUCTION USE

Docker Desktop is used to run `cheng_pg`. As of 2026, Docker Desktop requires
a paid subscription for companies with more than 250 employees OR more than
$10 million USD in annual revenue. CHENG is an internal enterprise tool; the
company must confirm its Docker Desktop license tier before deploying this
setup on company hardware. See: https://www.docker.com/pricing/

Alternatives that do not require a Docker Desktop license:
- **Podman Desktop** (drop-in replacement, free, rootless)
- **Rancher Desktop** (free, also runs containerd)
- **WSL 2 + Docker Engine** directly (requires WSL mirrored mode; see T-79)

This note must be resolved before T-65 is merged to main. Record the outcome
in this file once confirmed.

---

## Prerequisites

| Requirement | Version confirmed |
|---|---|
| Docker Desktop | 28.5.1 |
| postgres:16 image | locally present (see below) |
| WSL 2 / Windows 11 | ✓ |
| Python venv (psycopg[binary,pool]) | see requirements.txt |

The image must be present locally before first compose up:

```
docker pull postgres:16
```

The exact digest used (`sha256:9e2cf6287f25c3151f4c9421ccce2b17f3e60061c111a29165e0d2cdd9ff0a97`)
is pinned in `deploy/db/docker-compose.yml` to prevent silent upgrades.

---

## Container overview

| Property | Value |
|---|---|
| Container name | `cheng_pg` |
| Image | `postgres:16` (pinned by digest) |
| Port | `127.0.0.1:5434:5432` (local only) |
| Database | `cheng` |
| Superuser | `postgres` |
| Memory limit | 256 MiB (`mem_limit: 256m`) |
| `shared_buffers` | 32 MB |
| Volume | `cheng_pg_data` (Docker VM named volume) |

The port 5433 is **reserved for `xauusd_pg`**. Do not change cheng_pg's port to 5433.

---

## First-time setup

### 1. Generate password files

On Windows (PowerShell):

```powershell
.\scripts\db\generate_passwords.ps1
```

On WSL/Linux (Bash):

```bash
bash scripts/db/generate_passwords.sh
```

This creates 16 files in `deploy/db/secrets/` (one per role).

**Windows/NTFS ACL lock (FX-51 — done 2026-11-29):** `generate_passwords.ps1` now
calls `scripts\db\lock_secrets.ps1` automatically after creating files. That script
removes ACE inheritance and sets three explicit entries only:

| Principal | Access |
|---|---|
| `<COMPUTER>\<user>` (file owner) | Full Control |
| `NT AUTHORITY\SYSTEM` | Full Control |
| `BUILTIN\Administrators` | Full Control |

`BUILTIN\Users` and `NT AUTHORITY\Authenticated Users` are removed. Run
`scripts\db\lock_secrets.ps1` manually if files were created before this fix.

**Note on `chmod 0600` and `/mnt/d`:** `chmod` has no effect on files accessed through
the Windows DrvFs mount (`/mnt/d/...`) in WSL, because DrvFs does not store POSIX
metadata by default. The NTFS ACL above is the actual access control for these files.
The remaining WSL `/mnt` exposure (other local accounts accessing via WSL) will be
addressed in T-74 by setting `wsl.conf` automount options (`metadata,umask=077`).

Files are gitignored. Never commit them. Never print their contents.

### 2. Start the container

```powershell
cd deploy\db
docker compose up -d
docker ps   # cheng_pg should show 127.0.0.1:5434->5432/tcp
```

### 3. Apply the migration

```powershell
# PowerShell — reads password from file, never echoes it
$suPw = [System.IO.File]::ReadAllText("deploy\db\secrets\pg_superuser_password").Trim()
Get-Content floormon\store\migrations\202411260001_t65_roles_grants.sql -Raw |
  docker exec -i -e "PGPASSWORD=$suPw" cheng_pg psql -h 127.0.0.1 -U postgres -d cheng
```

### 4. Set role passwords

```powershell
# Same approach — reads each role's password from file
$roles = @("fm_control","fm_exec_accounts","fm_exec_workspace",
  "fm_exec_notify","fm_exec_probe","fm_audit_writer","fm_analyst_ro",
  "fm_migrator","fm_dept_it","fm_dept_management","fm_dept_sales",
  "fm_dept_accounting","fm_dept_purchasing","fm_dept_hr","fm_dept_production")
foreach ($role in $roles) {
  $pw = [System.IO.File]::ReadAllText("deploy\db\secrets\${role}_password").Trim()
  $sql = "ALTER ROLE $role WITH PASSWORD '$pw';"
  docker exec -e "PGPASSWORD=$suPw" cheng_pg psql -h 127.0.0.1 -U postgres -d cheng -c "$sql"
}
```

### 5. Verify

```powershell
& .venv\Scripts\pytest.exe tests\floormon\test_db_roles.py -v
# Expected: 12 passed
```

---

## Running the server with PostgreSQL

The server keeps statuses and incidents in memory unless `FM_STORE=postgres`.

1. Start the container (`docker start cheng_pg` after a reboot).
2. Apply pending migrations once (superuser password is read from the file):

```powershell
.\.venv\Scripts\python.exe -m floormon.store.migration_runner --password-file deploy\db\secrets\pg_superuser_password
```

3. Start the server:

```powershell
$env:FM_STORE = "postgres"
.\.venv\Scripts\python.exe -m floormon.server.run
```

It logs in as `fm_control` (`deploy/db/secrets/fm_control_password`) and refuses to
start if the database cannot be reached. Settings: `FM_PG_HOST`, `FM_PG_PORT`,
`FM_PG_DB`, `FM_PG_USER`, `FM_PG_PASS_FILE`.

Behaviour: after a restart it continues from the stored statuses and open incidents.
While the database is unreachable it keeps running, retries each change on the next
probe cycle, and each store call can block the server for up to about 3 s.
Not covered: incidents of devices that are no longer monitored stay open;
history rows go to a default partition after 2026-12.

---

## pg_hba.conf security design

The custom `deploy/db/pg_hba.conf` enforces:

| Connection type | Rule |
|---|---|
| Local Unix socket | `reject` — no local socket access from inside container |
| TCP from `127.0.0.1` | `scram-sha-256` |
| TCP from `::1` (IPv6 loopback) | `scram-sha-256` |
| TCP from `172.16.0.0/12` (Docker bridge) | `scram-sha-256` |
| TCP from any other address | `reject` |

**No `trust` entries.** This satisfies AUDIT A-29.

The pg_hba.conf is installed via `deploy/db/initdb/01_configure_hba.sh` (a
Docker init script), which runs after the database is created on first
initialization. This avoids a chicken-and-egg problem: PostgreSQL's entrypoint
uses local socket connections during initdb; installing the strict pg_hba.conf
before that would prevent the `cheng` database from being created.

---

## Role design

Roles follow the principle of least privilege (AF §5.26, AUDIT A-29/A-62):

| Role | Purpose | Grants |
|---|---|---|
| `fm_control` | Control plane / IT dashboard | CONNECT, BYPASSRLS, all working tables |
| `fm_exec_accounts` | Account executor | CONNECT, INSERT+SELECT on result tables |
| `fm_exec_workspace` | Workspace executor | CONNECT, INSERT+SELECT on result tables |
| `fm_exec_notify` | Notification executor | CONNECT, INSERT+SELECT on result tables |
| `fm_exec_probe` | Probe executor | CONNECT, INSERT+SELECT on result tables |
| `fm_audit_writer` | Audit event writer | CONNECT, INSERT only on audit tables (REVOKE UPDATE/DELETE + trigger) |
| `fm_analyst_ro` | Read-only analyst | CONNECT, SELECT on views only (not base tables) |
| `fm_migrator` | Migration runner | CONNECT, ALL on schema (DDL during migration only) |
| `fm_dept_*` (7 roles) | Department-scoped access | CONNECT, SELECT+INSERT on dept tables (RLS-filtered by `current_user`) |

**`netops` role is intentionally absent** — future, A-69.

**T-74 note (FX-51 done):** Password files are now NTFS-locked to the developer
account via `scripts\db\lock_secrets.ps1` (owner + SYSTEM + Administrators only).
T-74 will transfer ownership to the appropriate `fm-*` OS users and configure WSL
automount metadata so `chmod 0600` is effective on `/mnt/d` paths — until then, WSL
access from other local accounts is not blocked at the filesystem level.

---

## Row-Level Security

The `fm_dept_*` roles use RLS on `fm_t65_test_dept_data` (and future production
tables). The policy uses `current_user`, NOT a session GUC:

```sql
CREATE POLICY fm_dept_rls ON fm_t65_test_dept_data
  FOR ALL
  USING (dept = replace(current_user, 'fm_dept_', ''));
```

**WHY `current_user` not a GUC:** A session variable set via `SET fm.dept='sales'`
can be called by any authenticated user and is not revocable. `current_user` is
bound to the authenticated role and cannot be spoofed without re-authentication.
This directly closes the AUDIT A-48 finding.

`FORCE ROW LEVEL SECURITY` ensures RLS applies even to the table owner.
`fm_control` has `BYPASSRLS` for the cross-department IT dashboard view.

---

## Audit append-only defense

Audit tables (modeled by `fm_t65_test_audit`) use two independent protections:

1. **REVOKE**: `fm_audit_writer` has only `INSERT` on audit tables. This blocks
   ordinary UPDATE/DELETE from the application role.
2. **Trigger**: `trg_t65_audit_no_modify` raises an exception for any `UPDATE`
   or `DELETE` on the audit table. This blocks even superuser and future roles
   that might accidentally receive broader grants.

Both are required: REVOKE alone can be bypassed by granting extra privileges;
the trigger cannot be bypassed without an auditable `ALTER TABLE ... DISABLE TRIGGER`.

---

## Backup and restore

### Backup (run from WSL or Git Bash)

```bash
bash scripts/db/backup.sh /d/cheng_backups
# Creates: /d/cheng_backups/cheng_YYYYMMDD_HHMMSS.sql.gz
```

Destination `/d/cheng_backups` is on the Windows host D: drive — OUTSIDE the
Docker VM disk. If Docker Desktop is reinstalled, the backup survives.

### Restore rehearsal

```bash
bash scripts/db/restore_rehearsal.sh /d/cheng_backups/cheng_YYYYMMDD_HHMMSS.sql.gz
```

Creates a temporary database `cheng_restore_test`, restores into it, spot-checks
table count, then drops it. Prints timing for MEASUREMENTS.md.

### Measured timings (M-8, 2026-11-26)

| Metric | Value |
|---|---|
| RAM at idle (after migration) | ~41 MiB / 256 MiB limit |
| pg_dump time | <1s (empty-ish schema) |
| Restore time | <1s (4 tables) |
| Backup file size | ~4 KiB (compressed) |

See `docs/MEASUREMENTS.md` row M-8 for the full record.

---

## Stopping / removing the container

**Stop only** (data preserved):

```powershell
cd deploy\db
docker compose stop
```

**Remove container AND volume** (data lost — use only to reinitialize):

```powershell
cd deploy\db
docker compose down -v
```

**Never touch `xauusd_pg`** (port 5433, separate project).

---

## Files created by T-65

| File | Purpose |
|---|---|
| `deploy/db/docker-compose.yml` | Container definition |
| `deploy/db/pg_hba.conf` | Strict auth rules (scram-sha-256 only) |
| `deploy/db/initdb/01_configure_hba.sh` | Installs pg_hba.conf after initdb |
| `deploy/db/secrets/` | Password files (gitignored; NTFS-locked owner+SYSTEM+Admins — FX-51 done) |
| `scripts/db/generate_passwords.sh` | Generate secrets (WSL/bash) |
| `scripts/db/generate_passwords.ps1` | Generate secrets (Windows) — calls lock_secrets.ps1 |
| `scripts/db/lock_secrets.ps1` | Lock secrets ACLs (Windows/NTFS) — idempotent, run after creating files |
| `scripts/db/setup_roles.sh` | Set role passwords (WSL/bash) |
| `scripts/db/run_migration.sh` | Idempotent migration runner with checksum |
| `scripts/db/backup.sh` | pg_dump to host filesystem |
| `scripts/db/restore_rehearsal.sh` | Restore rehearsal with timing |
| `floormon/store/migrations/202411260001_t65_roles_grants.sql` | T-65 migration |
| `tests/floormon/test_db_roles.py` | Acceptance tests (12 tests) |
| `docs/MEASUREMENTS.md` | M-8 appended (RAM + timing) |

## Audit log (2026-12-01)
With `FM_STORE=postgres` the server also reads `deploy/db/secrets/fm_audit_writer_password` and inserts `fm_audit` rows through that role (`FM_PG_AUDIT_USER`, `FM_PG_AUDIT_PASS_FILE`). `fm_control` can only read the table; rows cannot be updated or deleted. No migration was needed. The hash chain detects edits to existing rows; it does not stop someone who holds the superuser password from rebuilding it.

## Accounts (2026-12-01)
Migration `202612010002_accounts.sql` (applied to cheng 2026-12-01, owner approved) adds `fm_user` and `fm_session`. The migration grants them to `fm_control` only; `fm_migrator` also has full rights through the T-65 default privileges, like every new table. `fm_analyst_ro` and `fm_audit_writer` cannot read them (checked). See docs/ACCOUNTS.md.
Migration `202612010003_google_login.sql` adds `email` and `google_sub` to `fm_user` (applied to cheng 2026-12-01, owner approved).

## Moved to the Windows PostgreSQL service on port 5432 (2026-12-05, T-97)
The database no longer needs Docker. `cheng` and the `fm_*` roles were exported from the container, tried in a separate Windows cluster (port 5434, data in D:\claude_workspace\pgdata\vissanic, rules in `deploy/db/native/pg_hba.conf`) and then loaded into the existing PostgreSQL 15 service on 127.0.0.1:5432 with `scripts/db/restore_into_existing.ps1` (dry run by default; asks for that server's `postgres` password). Role passwords are unchanged. Default port in the app, scripts and tests is now 5432.
- That server also holds other databases and its `postgres` password is not `deploy/db/secrets/pg_superuser_password`, so tests that log in as the superuser (`test_approvals_pg.py`, parts of `test_store.py`) cannot run against it; they fail or skip. Everything that logs in as an `fm_*` role works.
- It listened on `0.0.0.0`: set `listen_addresses = '127.0.0.1'` and the rules in `deploy/db/native/pg_hba.conf`.
- The container `cheng_pg` (stopped, not removed) and the 5434 cluster (stopped) are the way back until the owner is satisfied.

> **สำรองหลังย้ายออกจาก Docker (2026-12-05):** `scripts/db/backup.sh` ใช้ `docker exec` จึงใช้ไม่ได้อีก ให้ใช้ `python -m floormon.backup` ดู docs/BACKUP.md

### Tests that log in as the superuser (2026-12-08)
`test_approvals_pg.py`, `test_change_pg.py` and `test_problem_pg.py` read the superuser password through `tests/floormon/pgsuper.py`. The Windows service on 5432 has its own `postgres` password, so those tests are **skipped** (not failed) until you point them at it: put the password alone on the first line of a file outside the repository and set `FM_TEST_PG_SUPERUSER_FILE` to that file's path. The tests create and drop one scratch database (`t61_`/`t98_`/`t9x_scratch_test`) on that server. Owner 2026-12-08: this server is the UAT database for VISSANIX, so creating and dropping these scratch databases is accepted (only those named *_scratch_test are ever dropped).

## Database renamed: cheng -> vissanix_uat (owner decision 2026-12-08)
The code defaults (`FM_PG_DB`, backup, launcher, migration runner, tests) now say `vissanix_uat`. **The database on the server is renamed by you, not by the code:** stop the VISSANIX server and the backup job, then run `scripts\db\rename_database.ps1` (dry run first, then `-Apply`; it asks for the `postgres` password at the prompt and refuses while anyone is connected). Until you do, set `FM_PG_DB=cheng` or the server will look for a database that does not exist yet. After the rename, give `fm_backup` access with `deploy/db/native/backup_role.sql`. Old names remain in older notes, the container file and history (`cheng_pg`, backup file names): they are not changed. Not tested against the real server.

## Choosing the database address (owner request 2026-12-08)
One setting, `FM_PG_ADDR`, takes `host:port`, for example `192.168.1.1:5432` (host alone means port 5432; IPv6 as `[2001:db8::1]:5432`). The old `FM_PG_HOST` + `FM_PG_PORT` pair still works when it is not set. It is read by the server, the launcher, the backup job and the migration runner (`floormon/store/target.py`).
- The text is checked before anything connects: no user, path, space or option text (so a typed address cannot add connection settings), valid port 1-65535.
- A database on another machine carries the role passwords over the network, so for any address that is not this computer the connection **must use TLS**: `sslmode` defaults to `require`; `FM_PG_SSLMODE` may be `verify-ca` or `verify-full`; `disable`/`allow`/`prefer` are refused. The PostgreSQL server on that machine must have `ssl = on` and a `hostssl ... scram-sha-256` rule in its `pg_hba.conf`. `require` does not prove it is the right server: use `verify-full` with the server's certificate when you can.
- **Not built yet: a screen to type the address.** Changing where all data lives is a sensitive change, so it should go through an approval (R3) and a connection test on a copy before it applies. For now it is set in the environment before the server starts. Not tested against a second machine: only the local one (127.0.0.1:5432, `prefer`).

### Developer .env (2026-12-08)
`floormon.launch`, the server, the backup job, the migration runner and the database tests read `FM_*` names from `.env` at the project root (`floormon/envfile.py`). A value in `.env` **wins** over a machine variable of the same name; other names in the file are ignored here; nothing is loaded when the machine sets `FM_ENV=production` or when there is no `.env` (a server uses the machine's variables). The names that replaced a machine value are logged, never the values. Put password FILES' paths in it, not passwords. Example lines: `.env.example`.

### After the rename: the first role migration (2026-12-08)
`202411260001_t65_roles_grants.sql` names the database `cheng` in two `GRANT ... ON DATABASE` lines. The file cannot be edited (its checksum is logged and a change is refused), so `migration_runner.for_database()` puts the name of the database it is running in at the moment it runs; the database tests use it for their scratch databases. A new install into a database called `vissanix_uat` (or any other name) now works without touching the file.
Database tests with the superuser (run 2026-12-08 on the 5432 server, scratch databases only): 498 passed, 2 skipped, 2 failed. One failure is the server's own `pg_hba.conf`: `test_pg_hba_rejects_local_socket` found `scram-sha-256` for the local socket where the intended rules (`deploy/db/native/pg_hba.conf`) say `reject`: that is a setting of the PostgreSQL service on this machine, for the owner to decide, not a code fault.
Update (later 2026-12-08): `test_store.py` now uses the same helper and the migration name fix; it passes 35 of 35 with the superuser file set. Together with the other database test files only `test_pg_hba_rejects_local_socket` (the machine's own pg_hba.conf) remains failing.
