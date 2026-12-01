# STORE_DESIGN.md — T-02 Store Layer Design Decisions

Date: 2026-11-26 · Owner: T-02 (db-worker) · References: AF §5.26, §5.27, TASKS T-02

---

## 1. psycopg3 (psycopg) — decision rationale

**Chosen: psycopg3 (`psycopg[binary,pool]`)**

Reasons:
- Architecture (AF §5.26) explicitly requires psycopg3 for async-ready connection pool.
- psycopg3's `ConnectionPool` from `psycopg_pool` is simpler to manage than
  creating threads around psycopg2 connections manually.
- psycopg3's binary protocol is faster for large JSONB payloads (fm_audit.detail).
- Future upgrade to full async (`psycopg3 async` + `AsyncConnectionPool`) is a one-line
  swap of pool type, keeping the Store interface unchanged.

**NOT used: psycopg2** — different package, lacks native async/pool, deviates from
the architecture freeze.

**Installation (requires explicit approval, then run once in .venv):**
```
.venv\Scripts\pip.exe install "psycopg[binary,pool]"
```

---

## 2. Sync vs async Store interface — decision

**Chosen: sync Store interface, called via `asyncio.to_thread()` from the asyncio
control plane.**

Rationale:
- Existing `Database` (storage/db.py) is sync. `Store` protocol must be compatible
  with both so T-07 can pass either to `RuleEngine` without changes.
- `asyncio.to_thread()` moves blocking DB calls off the event loop with ~zero
  boilerplate at the call site.
- Keeps Store code simple and directly testable without an event loop in tests.
- psycopg3 `ConnectionPool` is thread-safe; multiple threads can call `pool.getconn()`
  concurrently (pool handles serialization internally).

**Future path:** When T-07 or later work shows the thread-pool overhead matters,
replace `ConnectionPool` with `AsyncConnectionPool` and change the protocol to
`async def`. The Store's SQL and business logic stay unchanged.

---

## 3. Migration runner — decision (updated FX-56, 2026-11-26)

**Source of truth: `floormon/store/migration_runner.py` (Python module)**

The original bash-only runner (`scripts/db/run_migration.sh`) had three bugs
found in Gate A round 2 (AUDIT G-A10 / FX-56):
1. `psql -f` without `-v ON_ERROR_STOP=1` returned exit code 0 on SQL failure,
   recording a partially-applied migration as fully applied.
2. No `--single-transaction` — if the SQL partially executed before a failure,
   the applied portion was committed but the log entry was not, leaving orphaned
   schema changes with no way to detect them on the next run.
3. Filename and checksum were string-interpolated into SQL text (`'${filename}'`)
   rather than passed as psycopg parameters.

**New design:**
- `floormon/store/migration_runner.py` is the canonical runner (Python,
  psycopg3).  It is directly callable from tests on Windows and WSL.
- `scripts/db/run_migration.sh` is a thin bash wrapper that resolves credentials
  and delegates to the Python module via `exec python -m floormon.store.migration_runner`.
- Each migration file + its `_fm_migration_log` row are committed in **one
  transaction**.  If the SQL fails, the transaction rolls back and the file is
  not recorded; if the log INSERT fails, the whole migration is retried next run.
- Filenames and checksums are always passed as psycopg bound parameters (never
  interpolated into SQL).
- Tests call `run_migrations(dsn, migrations_dir)` directly; no bash required.

**NOT used: Alembic** — adds ORM-shaped config, version-file convention, and
dependency overhead not justified for this project's migration frequency.

---

## 4. Table ownership and scope (per AF §5.26, AUDIT A-23)

T-02 creates and owns the following tables:

| Table | Purpose |
|---|---|
| `fm_status` | Latest status per device (upserted on every probe result) |
| `fm_status_history` | Monthly-partitioned history (append-only INSERT via trigger) |
| `fm_incident` | Open/acknowledged/closed incidents (schema per §5.4) |
| `fm_lease` | Scheduler lease (resource lock via compare-and-set UPDATE) |
| `fm_run` | Run-level tracking (one row per orchestrator run) |
| `fm_run_step` | Step-level tracking within a run |
| `fm_audit` | Audit log: INSERT-only + hash chain + trigger (AUDIT A-47) |

Tables NOT created here (owned by their task):
- `fm_outbox` → T-07
- `fm_approval`, `fm_approval_result` → T-61
- `fm_user`, `fm_session` → T-42
- `fm_report` → T-71
- `fm_device`, `fm_device_event`, `fm_device_location` → T-89, T-92

---

## 5. fm_audit hash chain design

Each row in `fm_audit` carries:
- `prev_hash`: the `row_hash` of the immediately preceding row (NULL for the first row).
- `row_hash`: SHA-256 of `prev_hash || event_ts::text || actor || action || detail::text`.

The chain is set by the application layer (`PgStore.write_audit`), which reads the
latest `row_hash` inside the same transaction before inserting. The DB cannot
compute it via a trigger because triggers cannot safely read the max row_hash
concurrently without serialization.

**Limitation (AUDIT A-47):** The hash chain proves post-hoc tamper detection but
does not prevent concurrent inserts from creating forks. External head-hash pinning
(SEC-7) is the complementary control.

---

## 6. fm_status_history partitioning

Partitioned by RANGE on `recorded_at` (monthly). An initial partition for 2026-11
is created by the migration. Future partitions must be created before the month
starts (a maintenance job, T-64/T-65).

The partition naming convention: `fm_status_history_YYYYMM`.

---

## 7. Store protocol compatibility with existing Database

The `Store` typing.Protocol exposes the minimum interface that `RuleEngine` and
`check_node` use:

```
get_node, list_nodes, upsert_node, record_event, record_alert
```

`PgStore` implements these by writing to the PostgreSQL tables.
`Database` (SQLite) already implements these natively.

T-07 (collector runner) will choose which implementation to pass to `RuleEngine`
based on whether PostgreSQL is reachable. No changes to `RuleEngine` are needed.

Additional FM-specific methods (`upsert_device_status`, `get_device_status`,
`open_incident`, `update_incident`, `close_incident`, `get_incident`,
`list_incidents`, `acquire_lease`, `release_lease`, `write_audit`) are on
`PgStore` and are NOT in the `Store` protocol (SQLite `Database` does not implement
them; they are only called from FM-specific code paths).
