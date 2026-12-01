"""floormon/lanes/runner.py — LaneRunner: isolated subprocess lane execution (T-80).

Calls the lane wrapper via:
    wsl.exe -d Ubuntu -u fm-claude --exec /usr/local/sbin/fm-lane-claude
using asyncio.create_subprocess_exec (never a shell).  The job JSON is written
to the wrapper's stdin.

WHY --exec: fm-claude has a nologin shell; `wsl.exe -u fm-claude -- cmd` runs
cmd through that shell and fails with "This account is currently not available".

WHY stdin: once /mnt is locked down fm-claude cannot read Windows temp files.

WHY no shell: shell=True allows shell metacharacter injection if any argument
contains special characters.  create_subprocess_exec passes each arg as a
separate element so the OS/kernel handles quoting — no shell interprets them.

Security notes:
- User text (prompt content) travels inside the job on stdin; it is never an
  argv element and is never written to the Windows disk.
- Template IDs are validated against the registry before use.
- Output is capped at FM_LANE_MAX_OUTPUT_BYTES.
- The wrapper enforces the job timeout inside WSL (it signals the CLI's process
  group).  The runner waits a little longer, then kills wsl.exe as a backstop.

TRIAL-GRADE ISOLATION NOTE:
  Any process running as the same Windows user that launched WSL can run
  `wsl -u root`.  This is trial-grade; full isolation needs a separate Windows
  service account.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import UUID, uuid4

log = logging.getLogger(__name__)

UTC = timezone.utc

# Default constants (overridable via env or constructor)
_DEFAULT_TIMEOUT_SEC = int(os.getenv("FM_LANE_TIMEOUT_SEC", "60"))
_DEFAULT_MAX_OUTPUT = int(os.getenv("FM_LANE_MAX_OUTPUT_BYTES", "524288"))  # 512 KB
_DEFAULT_MAX_CALLS_PER_HOUR = int(os.getenv("FM_CLAUDE_MAX_CALLS_PER_HOUR", "20"))
# Extra wait beyond the job timeout so the wrapper can stop the CLI and report.
_DEFAULT_KILL_GRACE_SEC = 15.0
_MAX_JOB_BYTES = 2 * 1024 * 1024   # same default as the wrapper
_STDERR_KEEP_BYTES = 4096

# Path to the lane templates — JSON so stdlib json suffices (no PyYAML dependency)
_TEMPLATES_PATH = Path(__file__).parent / "lane_templates.json"

# WSL invocation (never shell): wsl.exe -d Ubuntu -u fm-claude --exec <wrapper>
_WSL_EXE = "wsl.exe"
_WSL_ARGS_PREFIX = ["-d", "Ubuntu", "-u", "fm-claude", "--exec"]
# wsl.exe messages meaning the lane user or the wrapper does not exist.
_NOT_INSTALLED_MARKERS = (b"getpwnam(", b"execvpe(")
_WRAPPER_PATH = "/usr/local/sbin/fm-lane-claude"


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass
class LaneResult:
    """Return value of LaneRunner.result()."""
    job_id: UUID
    ok: bool
    kind: str
    # For kind="claude": model's text reply
    result_text: str = ""
    # Parsed usage dict from wrapper (in/out/cost_usd)
    usage: dict[str, Any] = field(default_factory=dict)
    # For kind="health": whether CLI is logged in
    logged_in: bool | None = None
    plan_line: str = ""
    # Error info (when ok=False)
    error_code: str = ""
    error_detail: str = ""
    # Was output truncated?
    truncated: bool = False
    # Raw wrapper output (for debugging, stripped of secrets)
    raw_output: str = ""


class LaneError(RuntimeError):
    """Raised when a lane job fails at the infrastructure level (not an LLM error)."""
    def __init__(self, msg: str, code: str = "error") -> None:
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------------------
# Template registry
# ---------------------------------------------------------------------------

def _load_templates(path: Path) -> dict[str, dict]:
    """Load lane_templates.json; return {template_id: template_dict}.

    WHY json not yaml: PyYAML is not guaranteed to be installed in the project
    venv.  stdlib json requires no extra dependency and is sufficient for the
    simple flat structure of the template registry.
    """
    with path.open() as fh:
        data = json.load(fh)
    templates = data.get("templates", {})
    if not isinstance(templates, dict):
        raise ValueError("lane_templates.json: 'templates' must be a mapping")
    return templates


# ---------------------------------------------------------------------------
# LaneRunner
# ---------------------------------------------------------------------------

class LaneRunner:
    """Submit jobs to lane wrappers via create_subprocess_exec.

    Usage:
        runner = LaneRunner()
        job_id = await runner.submit("claude.analyze", prompt="Analyse this...")
        result = await runner.result(job_id)

    The audit_callback is called with (job_id, template_id, ok, error_code) after
    every run, regardless of success or failure.
    """

    def __init__(
        self,
        *,
        templates_path: Path = _TEMPLATES_PATH,
        timeout_sec: int = _DEFAULT_TIMEOUT_SEC,
        max_output_bytes: int = _DEFAULT_MAX_OUTPUT,
        audit_callback: Callable[[UUID, str, bool, str], None] | None = None,
        kill_grace_sec: float = _DEFAULT_KILL_GRACE_SEC,
        # Injected for testing: replaces wsl.exe call with a fake wrapper
        _test_wrapper_cmd: list[str] | None = None,
    ) -> None:
        self._templates: dict[str, dict] = _load_templates(templates_path)
        self._timeout_sec = timeout_sec
        self._max_output_bytes = max_output_bytes
        self._audit_callback = audit_callback
        self._kill_grace_sec = kill_grace_sec
        # _pending: job_id -> (template_id, job JSON bytes, timeout seconds)
        self._pending: dict[UUID, tuple[str, bytes, int]] = {}
        # For testing: substitute a fake wrapper command
        self._test_wrapper_cmd = _test_wrapper_cmd

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def submit(
        self,
        template_id: str,
        *,
        prompt: str = "",
        system_prompt: str = "",
        model: str | None = None,
        kind: str = "claude",
        timeout_sec: int | None = None,
        auth_mode: str = "subscription",
    ) -> UUID:
        """Build a job and return a job_id (does not start the subprocess yet).

        Args:
            template_id: Must be in the template registry.
            prompt:       Text prompt (sent on stdin, never in argv).
            system_prompt: Optional system prompt text (sent on stdin).
            model:        Override model from template.
            kind:         Job kind ("claude", "health", "login_start", "login_finish").
            timeout_sec:  Override default timeout.
            auth_mode:    "subscription" (default, no --bare) or "api_key" (--bare +
                          ANTHROPIC_API_KEY).  The wrapper reads this field.

        Returns:
            UUID job_id.

        Raises:
            LaneError: unknown template, bad auth_mode, or job over the size limit.
        """
        if template_id not in self._templates:
            raise LaneError(
                f"template {template_id!r} not in lane registry "
                f"(known: {sorted(self._templates)})",
                code="unknown_template",
            )

        if auth_mode not in ("subscription", "api_key"):
            raise LaneError(
                f"auth_mode must be 'subscription' or 'api_key', got {auth_mode!r}",
                code="bad_auth_mode",
            )

        tmpl = self._templates[template_id]
        job_id = uuid4()
        timeout = int(timeout_sec or tmpl.get("timeout_sec", self._timeout_sec))

        job = {
            "job_id": str(job_id),
            "kind": kind,
            "template_id": template_id,
            "prompt": prompt,
            "system_prompt": system_prompt,
            "model": model or tmpl.get("model", "claude-opus-4-5"),
            "max_turns": tmpl.get("max_turns", 1),
            "timeout_sec": timeout,
            # auth_mode: wrapper reads this to decide whether to pass --bare.
            # "subscription" = no --bare (use OAuth session in ~/.claude/.credentials.json)
            # "api_key"      = --bare + ANTHROPIC_API_KEY env var
            "auth_mode": auth_mode,
        }
        # ensure_ascii (the default) keeps the payload valid whatever the text holds.
        payload = json.dumps(job).encode("ascii")
        if len(payload) > _MAX_JOB_BYTES:
            raise LaneError(
                f"job is {len(payload)} bytes; the limit is {_MAX_JOB_BYTES}",
                code="job_too_large",
            )

        self._pending[job_id] = (template_id, payload, timeout)
        return job_id

    async def result(self, job_id: UUID) -> LaneResult:
        """Execute the job and return its result.

        Raises:
            LaneError: if the job_id is unknown or already consumed.
        """
        if job_id not in self._pending:
            raise LaneError(f"unknown job_id {job_id}", code="not_found")

        template_id, payload, timeout = self._pending.pop(job_id)
        return await self._run_job(job_id, template_id, payload, timeout)

    async def cancel(self, job_id: UUID) -> None:
        """Drop a pending job (noop if already consumed)."""
        self._pending.pop(job_id, None)

    # ------------------------------------------------------------------
    # Internal execution
    # ------------------------------------------------------------------

    async def _run_job(
        self,
        job_id: UUID,
        template_id: str,
        payload: bytes,
        timeout: int,
    ) -> LaneResult:
        """Spawn the wrapper and collect its output.

        Output is streamed with a size cap: when stdout exceeds
        max_output_bytes + 64 KB the process is killed immediately so
        the caller never buffers more than cap + slack bytes.
        Audit is fired exactly once per run via the finally block.
        """
        cmd = self._build_cmd()
        log.debug("lane[%s] cmd: %s", job_id.hex[:8], cmd)

        proc: asyncio.subprocess.Process | None = None
        ok = True
        error_code = ""
        lr: LaneResult

        try:
            # start_new_session=True: creates a new process group/session so
            # killing the process also kills its children (Linux: killpg;
            # Windows: CREATE_NEW_PROCESS_GROUP + taskkill /T).
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            try:
                raw_bytes, truncated, err_bytes = await asyncio.wait_for(
                    self._communicate(proc, payload, self._max_output_bytes),
                    timeout=timeout + self._kill_grace_sec,
                )
            except asyncio.TimeoutError:
                # Kill the entire process tree on timeout
                await _kill_tree(proc)
                ok = False
                error_code = "timeout"
                lr = LaneResult(
                    job_id=job_id, ok=False, kind="claude",
                    error_code="timeout",
                    error_detail=f"job exceeded {timeout}s timeout",
                )
                # Audit fires exactly once — in the finally block below
                return lr

            raw_text = raw_bytes.decode("utf-8", errors="replace")
            lr = self._parse_wrapper_output(job_id, raw_text, truncated)
            if lr.error_code == "parse_error" and any(
                marker in err_bytes for marker in _NOT_INSTALLED_MARKERS
            ):
                lr = LaneResult(
                    job_id=job_id, ok=False, kind="claude",
                    error_code="not_installed",
                    error_detail="lane user or wrapper is not installed in WSL",
                )
            if not lr.ok:
                ok = False
                error_code = lr.error_code

        except Exception as exc:
            log.error("lane[%s] infrastructure error: %s", job_id.hex[:8], exc)
            ok = False
            error_code = "error"
            lr = LaneResult(
                job_id=job_id, ok=False, kind="claude",
                error_code="error", error_detail=str(exc)[:200],
            )
        finally:
            # Exactly one audit per run regardless of path taken
            self._fire_audit(job_id, template_id, ok, error_code)

        return lr

    @classmethod
    async def _communicate(
        cls, proc: asyncio.subprocess.Process, payload: bytes, cap: int
    ) -> tuple[bytes, bool, bytes]:
        """Send the job on stdin while reading the capped output."""

        async def feed() -> None:
            assert proc.stdin is not None
            try:
                proc.stdin.write(payload)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass   # the wrapper exited early; its output says why
            finally:
                proc.stdin.close()

        feeder = asyncio.ensure_future(feed())
        try:
            return await cls._read_capped(proc, cap)
        finally:
            feeder.cancel()

    @staticmethod
    async def _read_capped(
        proc: asyncio.subprocess.Process, cap: int
    ) -> tuple[bytes, bool, bytes]:
        """Stream stdout up to cap + 64 KB, then kill the process.

        Returns (stdout, truncated, first few KB of stderr).  The rest of stderr
        is drained and discarded so the child never blocks on a full pipe.

        WHY 64 KB slack: the JSON final line from the wrapper may start just
        before the cap; we allow a small window so we can still parse it.
        If the total exceeds cap + slack we know it is garbage and kill.
        """
        slack = 65536  # 64 KB
        limit = cap + slack
        chunks: list[bytes] = []
        err_head = bytearray()
        total = 0
        truncated = False

        assert proc.stdout is not None
        assert proc.stderr is not None

        async def drain_stderr() -> None:
            while True:
                piece = await proc.stderr.read(4096)  # type: ignore[union-attr]
                if not piece:
                    return
                room = _STDERR_KEEP_BYTES - len(err_head)
                if room > 0:
                    err_head.extend(piece[:room])

        drain_task = asyncio.ensure_future(drain_stderr())

        try:
            while True:
                chunk = await proc.stdout.read(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > limit:
                    truncated = True
                    # Kill process tree — stop reading immediately
                    await _kill_tree(proc)
                    break
            # Give stderr a moment to arrive before giving up on it.
            await asyncio.wait({drain_task}, timeout=1.0)
        finally:
            drain_task.cancel()

        return b"".join(chunks), truncated, bytes(err_head)

    def _build_cmd(self) -> list[str]:
        """Build the subprocess argv list (the job itself goes on stdin).

        In tests, _test_wrapper_cmd replaces the wsl.exe invocation.
        """
        if self._test_wrapper_cmd is not None:
            return list(self._test_wrapper_cmd)
        return [_WSL_EXE] + _WSL_ARGS_PREFIX + [_WRAPPER_PATH]

    @staticmethod
    def _parse_wrapper_output(
        job_id: UUID, raw: str, truncated: bool
    ) -> LaneResult:
        """Parse JSON from wrapper stdout into LaneResult."""
        raw = raw.strip()
        try:
            d = json.loads(raw)
        except json.JSONDecodeError:
            return LaneResult(
                job_id=job_id, ok=False, kind="claude",
                error_code="parse_error",
                error_detail=f"wrapper output not JSON: {raw[:200]}",
                raw_output=raw[:500],
                truncated=truncated,
            )

        ok: bool = bool(d.get("ok", False))
        kind: str = str(d.get("kind", "claude"))
        lr = LaneResult(job_id=job_id, ok=ok, kind=kind, truncated=truncated)

        if ok:
            lr.result_text = str(d.get("result", ""))
            raw_usage = d.get("usage", {})
            if isinstance(raw_usage, dict):
                lr.usage = raw_usage
            lr.logged_in = d.get("logged_in")
            lr.plan_line = str(d.get("plan_line", ""))
        else:
            lr.error_code = str(d.get("error", "error"))
            lr.error_detail = str(d.get("detail", ""))

        lr.raw_output = raw[:500]
        return lr

    def _fire_audit(
        self, job_id: UUID, template_id: str, ok: bool, error_code: str
    ) -> None:
        """Call the audit callback if one is registered."""
        if self._audit_callback is not None:
            try:
                self._audit_callback(job_id, template_id, ok, error_code)
            except Exception as exc:
                log.warning("lane audit callback error: %s", exc)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """Kill the wrapper process and its entire process tree (best-effort).

    The subprocess is started with start_new_session=True so it is a process
    group leader.  On Linux/macOS we send SIGKILL to the whole process group;
    on Windows we use taskkill /T to terminate the tree.

    WHY taskkill on Windows: proc.kill() calls TerminateProcess on the direct
    child (wsl.exe) but WSL sub-processes (the actual `claude` binary) become
    orphans.  taskkill /F /T /PID kills the entire tree rooted at that PID.
    """
    pid = proc.pid

    # --- platform-specific tree kill ---
    import platform
    import subprocess as _sub

    if platform.system() == "Windows":
        try:
            # /F = force, /T = include child tree
            _sub.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True, timeout=5,
            )
        except Exception:
            pass
    else:
        import os
        import signal
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, AttributeError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass

    # Always attempt a direct kill as a belt-and-suspenders fallback
    try:
        proc.kill()
    except ProcessLookupError:
        pass

    try:
        await asyncio.wait_for(proc.wait(), timeout=5.0)
    except (asyncio.TimeoutError, ProcessLookupError):
        pass
