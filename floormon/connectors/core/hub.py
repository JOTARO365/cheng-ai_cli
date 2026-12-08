"""The one door to connectors (T-56).  Every call passes the same checks, in this order, and the first that fails stops it:

 1. the connector exists and is switched on          (default off; an off connector is not even listed)
 2. the department may use this action               (default none)
 3. the run's "three legs" rule: a run that has read private/untrusted data may not ask for an action that sends out of the organisation
 4. a write/send action carries an approval the caller can check
 5. the rate limit of that connector
 6. the call itself, with the credential taken from the vault here and nowhere else
 7. the answer is scrubbed of every credential before anything else sees it; a failure counts against the connector's health, and past the limit
    that one connector is closed (the others go on)

Every decision, allowed or not, is written to the audit log as names and numbers — never as the arguments or the answer."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any, Callable

from floormon.connectors.core.config import ConnectorConfig
from floormon.connectors.core.spec import ActionSpec, Connector, ConnectorError

FAILURE_CODES = frozenset({"query_failed"})      # codes a connector uses when what is behind it failed (a database that is down); they count against its health


class Vault:
    """Credentials live here, in the executor's process.  `lend` is the only way out and the Hub is the only caller."""
    def __init__(self, secrets: dict[str, str] | None = None) -> None:
        self._secrets = dict(secrets or {})

    def lend(self, connector_id: str) -> str:
        return self._secrets.get(connector_id, "")

    def values(self) -> list[str]:
        return [v for v in self._secrets.values() if v]


class Run:
    """What one agent run has touched.  Reading private or untrusted data marks it; nothing unmarks it."""
    def __init__(self, run_id: str) -> None:
        self.run_id, self.tainted = run_id, False


def scrub(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        for s in secrets:
            if len(s) >= 4:
                value = value.replace(s, "[credential]")
        return value
    if isinstance(value, dict):
        return {scrub(k, secrets) if isinstance(k, str) else k: scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(v, secrets) for v in value]
    return value


class Hub:
    def __init__(self, connectors: list[Connector], config: dict[str, ConnectorConfig], vault: Vault, *,
                 audit: Callable[..., None] = lambda event, **f: None, approved: Callable[[str, str, str], bool] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._conn = {c.id: c for c in connectors}
        self._config, self._vault, self._audit, self._approved, self._clock = config, vault, audit, approved, clock
        self._calls: dict[str, deque] = defaultdict(deque)
        self._fails: dict[str, int] = defaultdict(int)
        self._closed: set[str] = set()

    # what a department may see: never an off or closed connector, never an action outside its list
    def visible(self, dept: str) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for cid, conn in self._conn.items():
            cfg = self._config.get(cid)
            if cfg is None or not cfg.enabled or cid in self._closed:
                continue
            names = sorted(a for a in cfg.departments.get(dept, ()) if a in conn.actions)
            if names:
                out[cid] = names
        return out

    def _deny(self, run: Run, dept: str, cid: str, action: str, why: str) -> ConnectorError:
        self._audit("connector_denied", run=run.run_id, dept=dept, connector=cid, action=action, why=why)
        return ConnectorError(why)

    def call(self, run: Run, dept: str, cid: str, action: str, args: dict[str, Any] | None = None, approval_id: str = "") -> Any:
        args = args or {}
        conn, cfg = self._conn.get(cid), self._config.get(cid)
        if conn is None or cfg is None or not cfg.enabled:
            raise self._deny(run, dept, cid, action, "not_available")           # the same answer for "off" and "unknown": no hint which it is
        if cid in self._closed:
            raise self._deny(run, dept, cid, action, "connector_closed")
        spec: ActionSpec | None = conn.actions.get(action)
        if spec is None or action not in cfg.departments.get(dept, ()):
            raise self._deny(run, dept, cid, action, "action_not_allowed")
        if not isinstance(args, dict) or set(args) - spec.args:
            raise self._deny(run, dept, cid, action, "bad_args")
        if spec.egress and run.tainted:
            raise self._deny(run, dept, cid, action, "private_data_cannot_leave")   # read private + untrusted text + send out: never in one run
        if spec.risk in ("write", "send") and (not approval_id or self._approved is None or not self._approved(approval_id, cid, action)):
            raise self._deny(run, dept, cid, action, "approval_needed")
        now = self._clock()
        q = self._calls[cid]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= cfg.rate_per_minute:
            raise self._deny(run, dept, cid, action, "rate_limited")
        q.append(now)
        secrets = self._vault.values()
        try:
            result = conn.run(action, dict(args), self._vault.lend(cid))
        except ConnectorError as refusal:
            # The connector looked at the arguments and said no (a bad range, a name not on its list).  That is not a sign it is ill, so it does not count
            # against its health: otherwise anyone able to send bad arguments could close it.  Its codes are fixed words written in its own code.
            if refusal.code in FAILURE_CODES:                  # the connector says the thing behind it failed (a database that is down), not that the question was bad
                self._failed(cid, cfg)
                self._audit("connector_failed", run=run.run_id, dept=dept, connector=cid, action=action, error=refusal.code)
                raise ConnectorError(refusal.code) from None
            self._audit("connector_refused", run=run.run_id, dept=dept, connector=cid, action=action, why=refusal.code)
            raise ConnectorError(refusal.code) from None
        except Exception as exc:  # noqa: BLE001 - whatever the connector did, the run only learns that it failed
            self._failed(cid, cfg)
            self._audit("connector_failed", run=run.run_id, dept=dept, connector=cid, action=action, error=type(exc).__name__)
            raise ConnectorError("connector_failed") from None
        self._fails[cid] = 0
        if spec.reads_private:
            run.tainted = True
        self._audit("connector_called", run=run.run_id, dept=dept, connector=cid, action=action, risk=spec.risk, egress=spec.egress, args=sorted(args), what=conn.label(action, args))
        return scrub(result, secrets)

    def _failed(self, cid: str, cfg: ConnectorConfig) -> None:
        self._fails[cid] += 1
        if self._fails[cid] >= cfg.fail_limit:
            self._closed.add(cid)
            self._audit("connector_closed", connector=cid)

    def check_health(self, cid: str) -> bool:
        """Ask the connector if it is well.  A bad answer closes it, only it."""
        conn, cfg = self._conn.get(cid), self._config.get(cid)
        if conn is None or cfg is None or not cfg.enabled:
            return False
        try:
            ok = bool(conn.health(self._vault.lend(cid)))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            self._closed.add(cid)
            self._audit("connector_closed", connector=cid)
        return ok

    def reopen(self, cid: str) -> None:
        """A person's decision; nothing here reopens a connector by itself."""
        self._closed.discard(cid)
        self._fails[cid] = 0
