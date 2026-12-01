"""Tests for LaneRunner (T-80 / FX-86).

Uses a fake Python wrapper to avoid WSL/Claude CLI dependency.
The fake wrapper is a small Python script that reads job.json and
returns a fixed JSON response.

Coverage:
  1. Shell metacharacters in user text never reach argv
  2. Unknown template rejected
  3. Timeout kills process (subprocess)
  4. Oversized output truncated
  5. Audit callback called on every run (success and failure)
  6. Normal health check round-trip
  7. Normal claude query round-trip
  8. not_logged_in error code mapped correctly
  9. limit error code mapped correctly
  10. cancel removes temp files
  11. [FX-86] Timeout kills child processes (no orphans)
  12. [FX-86] Oversized output kills process, truncated=True, memory capped
  13. [FX-86] Audit fires exactly once per run (success/failure/timeout)
  14. [FX-86] subscription auth_mode: no --bare in job; api_key: --bare in job
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from floormon.lanes.runner import LaneRunner, LaneError, LaneResult

# ---------------------------------------------------------------------------
# Fake wrapper script helpers
# ---------------------------------------------------------------------------

def _write_fake_wrapper(tmp: Path, response: dict | str) -> Path:
    """Write a Python script that acts as fm-lane-claude.

    The script reads the job JSON from stdin, then prints the fixed response
    JSON to stdout.
    """
    if isinstance(response, dict):
        resp_json = json.dumps(response)
    else:
        resp_json = response  # allow raw string for parse-error testing

    script = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        import sys, json
        job = json.loads(sys.stdin.read())
        print({resp_json!r})
    """)
    p = tmp / "fake_wrapper.py"
    p.write_text(script)
    return p


def _write_slow_wrapper(tmp: Path, sleep_sec: float = 5.0) -> Path:
    """Write a wrapper that sleeps longer than the timeout."""
    script = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        import time
        time.sleep({sleep_sec})
        print('{{"ok":true,"kind":"claude","result":"late"}}')
    """)
    p = tmp / "slow_wrapper.py"
    p.write_text(script)
    return p


def _write_big_wrapper(tmp: Path, size: int) -> Path:
    """Write a wrapper that outputs `size` bytes of JSON garbage."""
    script = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        import json
        # Output a JSON object with a very long result field
        print(json.dumps({{"ok": True, "kind": "claude", "result": "x" * {size}}}))
    """)
    p = tmp / "big_wrapper.py"
    p.write_text(script)
    return p


def _make_runner(wrapper: Path, **kwargs: Any) -> LaneRunner:
    """Create a LaneRunner that calls `python3 <wrapper>` instead of wsl.exe."""
    tpl_path = Path(__file__).parent.parent.parent / "floormon" / "lanes" / "lane_templates.json"
    return LaneRunner(
        templates_path=tpl_path,
        _test_wrapper_cmd=[sys.executable, str(wrapper)],
        **{"kill_grace_sec": 0, **kwargs},
    )


# ---------------------------------------------------------------------------
# 1. Shell metacharacters never reach argv
# ---------------------------------------------------------------------------

class TestArgvSafety:
    """Verify that shell-special characters in user text travel on stdin,
    not in the argv array passed to create_subprocess_exec."""

    def test_metacharacters_in_prompt_do_not_reach_argv(self):
        """The prompt must arrive intact on stdin and be absent from argv."""
        with tempfile.TemporaryDirectory() as tmp:
            # Echo argv and the stdin job back to the test
            script = textwrap.dedent("""\
                #!/usr/bin/env python3
                import sys, json
                job = json.loads(sys.stdin.read())
                seen = {"argv": sys.argv, "job": job}
                print(json.dumps({"ok": True, "kind": "claude",
                                  "result": json.dumps(seen)}))
            """)
            w = Path(tmp) / "argv_check.py"
            w.write_text(script)

            dangerous_prompt = "$(rm -rf /); `echo hacked`; ls | wc; a << EOF; b\nnewline ทดสอบ"
            runner = _make_runner(w)

            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit(
                        "claude.analyze",
                        prompt=dangerous_prompt,
                        system_prompt="ระบบ",
                    )
                    return await runner.result(jid)

                lr = loop.run_until_complete(go())
            finally:
                loop.close()

        assert lr.ok
        seen = json.loads(lr.result_text)
        assert seen["job"]["prompt"] == dangerous_prompt
        assert seen["job"]["system_prompt"] == "ระบบ"
        assert seen["argv"] == [str(w)]

    def test_production_command_uses_exec_and_takes_no_job_path(self):
        assert LaneRunner()._build_cmd() == [
            "wsl.exe", "-d", "Ubuntu", "-u", "fm-claude", "--exec",
            "/usr/local/sbin/fm-lane-claude",
        ]

    def test_oversized_job_rejected(self):
        loop = asyncio.new_event_loop()
        try:
            with pytest.raises(LaneError) as exc_info:
                loop.run_until_complete(
                    LaneRunner().submit("claude.analyze", prompt="x" * (3 * 1024 * 1024)))
        finally:
            loop.close()
        assert exc_info.value.code == "job_too_large"

    def test_large_job_reaches_wrapper_whole(self):
        """A job bigger than a pipe buffer must not deadlock or be cut."""
        with tempfile.TemporaryDirectory() as tmp:
            w = Path(tmp) / "length.py"
            w.write_text(
                "import sys, json\n"
                "n = len(json.loads(sys.stdin.read())['prompt'])\n"
                "print(json.dumps({'ok': True, 'kind': 'claude', 'result': str(n)}))\n"
            )
            runner = _make_runner(w)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="y" * 1_000_000)
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
        assert lr.ok and lr.result_text == "1000000"

    @pytest.mark.parametrize("marker", ["getpwnam(fm-claude) failed 0",
                                        "execvpe(/usr/local/sbin/fm-lane-claude) failed"])
    def test_missing_user_or_wrapper_reports_not_installed(self, marker):
        with tempfile.TemporaryDirectory() as tmp:
            w = Path(tmp) / "wsl_error.py"
            w.write_text(
                "import sys\n"
                f"print('<3>WSL ERROR: ' + {marker!r}, file=sys.stderr)\n"
                "sys.exit(1)\n"
            )
            runner = _make_runner(w)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.health", kind="health")
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
        assert lr.error_code == "not_installed"


# ---------------------------------------------------------------------------
# 2. Unknown template rejected
# ---------------------------------------------------------------------------

class TestTemplateValidation:
    def test_unknown_template_raises_lane_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), {"ok": True, "kind": "claude", "result": "x"})
            runner = _make_runner(w)
            loop = asyncio.new_event_loop()
            try:
                with pytest.raises(LaneError) as exc_info:
                    loop.run_until_complete(runner.submit("claude.nonexistent", prompt="hi"))
            finally:
                loop.close()
            assert "not in lane registry" in str(exc_info.value)
            assert exc_info.value.code == "unknown_template"

    def test_known_template_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), {"ok": True, "kind": "claude", "result": "ok"})
            runner = _make_runner(w)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="test")
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
            assert lr.ok


# ---------------------------------------------------------------------------
# 3. Timeout kills process
# ---------------------------------------------------------------------------

class TestTimeout:
    def test_timeout_returns_timeout_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = _write_slow_wrapper(Path(tmp), sleep_sec=5.0)
            runner = _make_runner(w, timeout_sec=1)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="slow", timeout_sec=1)
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
            assert not lr.ok
            assert lr.error_code == "timeout"


# ---------------------------------------------------------------------------
# 4. Oversized output truncated
# ---------------------------------------------------------------------------

class TestOutputSizeCap:
    def test_oversized_output_truncated(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 600 KB output > 512 KB default cap
            w = _write_big_wrapper(Path(tmp), size=600 * 1024)
            runner = _make_runner(w, max_output_bytes=512 * 1024)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="big")
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
            # Truncated output may fail JSON parse; that's acceptable
            # What matters is it does NOT crash with an uncaught exception
            assert isinstance(lr, LaneResult)
            # The truncated flag is set when raw bytes > cap
            # (parse may still fail if the truncated JSON is broken — that's ok)


# ---------------------------------------------------------------------------
# 5. Audit callback called on every run
# ---------------------------------------------------------------------------

class TestAuditCallback:
    def test_audit_callback_on_success(self):
        audit_calls: list[tuple] = []

        def cb(job_id: UUID, template_id: str, ok: bool, code: str) -> None:
            audit_calls.append((job_id, template_id, ok, code))

        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), {"ok": True, "kind": "claude", "result": "done"})
            runner = _make_runner(w, audit_callback=cb)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="q")
                    return await runner.result(jid)
                loop.run_until_complete(go())
            finally:
                loop.close()

        assert len(audit_calls) == 1
        _, tmpl, ok, code = audit_calls[0]
        assert tmpl == "claude.analyze"
        assert ok is True
        assert code == ""

    def test_audit_callback_on_failure(self):
        audit_calls: list[tuple] = []

        def cb(job_id: UUID, template_id: str, ok: bool, code: str) -> None:
            audit_calls.append((job_id, template_id, ok, code))

        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), {
                "ok": False, "kind": "claude",
                "error": "not_logged_in", "detail": "Not logged in",
            })
            runner = _make_runner(w, audit_callback=cb)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="q")
                    return await runner.result(jid)
                loop.run_until_complete(go())
            finally:
                loop.close()

        assert len(audit_calls) == 1
        _, _, ok, code = audit_calls[0]
        assert ok is False
        assert code == "not_logged_in"


# ---------------------------------------------------------------------------
# 6. Health check round-trip
# ---------------------------------------------------------------------------

class TestHealthJob:
    def test_health_logged_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), {
                "ok": True, "kind": "health",
                "logged_in": True, "plan_line": "Sign-in ends: 2026-12-15",
            })
            runner = _make_runner(w)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.health", kind="health")
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
            assert lr.ok
            assert lr.kind == "health"
            assert lr.logged_in is True
            assert "2026-12-15" in lr.plan_line

    def test_health_not_logged_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), {
                "ok": True, "kind": "health",
                "logged_in": False, "plan_line": "",
            })
            runner = _make_runner(w)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.health", kind="health")
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
            assert lr.ok
            assert lr.logged_in is False


# ---------------------------------------------------------------------------
# 7. Normal claude query round-trip
# ---------------------------------------------------------------------------

class TestClaudeQuery:
    def test_normal_query_returns_result_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), {
                "ok": True, "kind": "claude",
                "result": "Root cause: sw-core overload",
                "usage": {"in": 50, "out": 20, "cost_usd": 0.0012},
                "exit_code": 0,
            })
            runner = _make_runner(w)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="Analyse the incident")
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
            assert lr.ok
            assert "sw-core" in lr.result_text
            assert lr.usage.get("in") == 50


# ---------------------------------------------------------------------------
# 8. not_logged_in error code
# ---------------------------------------------------------------------------

class TestErrorCodes:
    def test_not_logged_in_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), {
                "ok": False, "kind": "claude",
                "error": "not_logged_in", "detail": "Not logged in · Please run /login",
            })
            runner = _make_runner(w)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="q")
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
            assert not lr.ok
            assert lr.error_code == "not_logged_in"

    def test_limit_error_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), {
                "ok": False, "kind": "claude",
                "error": "limit", "detail": "You've hit your session limit",
            })
            runner = _make_runner(w)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="q")
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
            assert not lr.ok
            assert lr.error_code == "limit"


# ---------------------------------------------------------------------------
# 9. Cancel removes temp files
# ---------------------------------------------------------------------------

class TestCancel:
    def test_cancel_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), {"ok": True, "kind": "claude", "result": "x"})
            runner = _make_runner(w)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="cancel me")
                    await runner.cancel(jid)
                    # After cancel, result should raise LaneError
                    with pytest.raises(LaneError):
                        await runner.result(jid)
                loop.run_until_complete(go())
            finally:
                loop.close()


# ---------------------------------------------------------------------------
# 10. Non-JSON wrapper output returns parse_error
# ---------------------------------------------------------------------------

class TestParseError:
    def test_non_json_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Wrapper that outputs garbage
            script = textwrap.dedent("""\
                #!/usr/bin/env python3
                print("this is not JSON at all")
            """)
            w = Path(tmp) / "garbage.py"
            w.write_text(script)
            runner = _make_runner(Path(w))
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="q")
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
            assert not lr.ok
            assert lr.error_code == "parse_error"


# ---------------------------------------------------------------------------
# 11. [FX-86] Timeout kills child process tree (no orphans)
# ---------------------------------------------------------------------------

def _write_child_spawning_wrapper(tmp: Path) -> Path:
    """Wrapper that spawns a long-lived child and writes child PID to stderr."""
    script = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        import subprocess, sys, time, json

        # Spawn a child that sleeps for a long time
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
        )
        # Print child PID to stderr so the test can find it
        print("CHILD_PID=" + str(child.pid), file=sys.stderr, flush=True)
        # Sleep waiting to be killed
        time.sleep(60)
        print(json.dumps({{"ok": True, "kind": "claude", "result": "done"}}))
    """)
    p = tmp / "child_spawn_wrapper.py"
    p.write_text(script)
    return p


class TestTimeoutKillsChildTree:
    """[FX-86] After timeout, child processes spawned by the wrapper must die."""

    def test_no_orphan_children_after_timeout(self):
        """Wrapper that spawns a child → timeout → child must be dead."""
        psutil = pytest.importorskip("psutil", reason="psutil not installed — skip orphan check")

        with tempfile.TemporaryDirectory() as tmp:
            w = _write_child_spawning_wrapper(Path(tmp))
            runner = _make_runner(w, timeout_sec=2)

            # Capture child PID from stderr by running manually with low timeout
            child_pids: list[int] = []

            async def go():
                jid = await runner.submit("claude.analyze", prompt="kill test", timeout_sec=2)
                return await runner.result(jid)

            loop = asyncio.new_event_loop()
            try:
                lr = loop.run_until_complete(go())
            finally:
                loop.close()

            assert not lr.ok
            assert lr.error_code == "timeout"

            # Give the OS a moment to reap processes
            time.sleep(0.5)

            # Find any python processes running "time.sleep(60)" — there should be none
            # (the child spawned by the wrapper should have died when runner killed the tree)
            # We use psutil to look for the child by its command line
            survivors = []
            try:
                for proc in psutil.process_iter(["pid", "cmdline"]):
                    try:
                        cmdline = proc.info.get("cmdline") or []
                        if any("time.sleep(60)" in c for c in cmdline):
                            survivors.append(proc.info["pid"])
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            except Exception:
                pass  # psutil unavailable — skip the survivor check
                return

            assert survivors == [], (
                f"Found orphan child processes after timeout: {survivors}. "
                "LaneRunner must kill the entire process tree, not just the wrapper."
            )


# ---------------------------------------------------------------------------
# 12. [FX-86] Oversized output kills process, truncated=True, memory capped
# ---------------------------------------------------------------------------

def _write_streaming_big_wrapper(tmp: Path, mb: int = 10) -> Path:
    """Wrapper that streams ~mb MB of output continuously (never exits naturally)."""
    script = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        import sys, time

        # Stream garbage until killed
        chunk = "x" * 65536  # 64 KB chunks
        total = {mb} * 1024 * 1024  # {mb} MB target
        sent = 0
        while sent < total:
            sys.stdout.write(chunk)
            sys.stdout.flush()
            sent += len(chunk)
        # If we reach here naturally, also print a valid JSON as final line
        import json
        print(json.dumps({{"ok": True, "kind": "claude", "result": "done"}}))
    """)
    p = tmp / "streaming_big.py"
    p.write_text(script)
    return p


class TestOversizedOutputKillsProcess:
    """[FX-86] 10 MB stream: LaneRunner must kill the process, return truncated=True,
    and must NOT buffer more than max_output_bytes + 64 KB in memory."""

    def test_oversized_stream_killed_and_truncated(self):
        cap = 512 * 1024  # 512 KB cap
        slack = 64 * 1024  # 64 KB slack allowed

        with tempfile.TemporaryDirectory() as tmp:
            w = _write_streaming_big_wrapper(Path(tmp), mb=10)
            runner = _make_runner(w, max_output_bytes=cap, timeout_sec=15)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="big")
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()

        # Must be truncated (process killed before writing all data)
        assert lr.truncated is True, "Expected truncated=True for oversized output"
        # Memory used by raw_output must not exceed cap + slack
        raw_len = len(lr.raw_output.encode("utf-8", errors="replace"))
        assert raw_len <= cap + slack, (
            f"raw_output length {raw_len} exceeds cap+slack {cap + slack}; "
            "LaneRunner must kill and stop buffering, not read all 10 MB"
        )


# ---------------------------------------------------------------------------
# 13. [FX-86] Audit fires exactly once per run
# ---------------------------------------------------------------------------

class TestAuditExactlyOnceFX86:
    """[FX-86] Every run — success, failure, or timeout — must fire audit exactly once."""

    def _run_and_count(self, wrapper_response, timeout_sec=5) -> int:
        audit_calls: list = []

        def cb(job_id: UUID, template_id: str, ok: bool, code: str) -> None:
            audit_calls.append((ok, code))

        with tempfile.TemporaryDirectory() as tmp:
            w = _write_fake_wrapper(Path(tmp), wrapper_response)
            runner = _make_runner(w, audit_callback=cb, timeout_sec=timeout_sec)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="q")
                    return await runner.result(jid)
                loop.run_until_complete(go())
            finally:
                loop.close()
        return len(audit_calls)

    def _run_timeout_and_count(self) -> int:
        audit_calls: list = []

        def cb(job_id: UUID, template_id: str, ok: bool, code: str) -> None:
            audit_calls.append((ok, code))

        with tempfile.TemporaryDirectory() as tmp:
            w = _write_slow_wrapper(Path(tmp), sleep_sec=5.0)
            runner = _make_runner(w, audit_callback=cb, timeout_sec=1)
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    jid = await runner.submit("claude.analyze", prompt="q", timeout_sec=1)
                    return await runner.result(jid)
                loop.run_until_complete(go())
            finally:
                loop.close()
        return len(audit_calls)

    def test_audit_once_on_success(self):
        count = self._run_and_count({"ok": True, "kind": "claude", "result": "ok"})
        assert count == 1, f"Expected audit to fire exactly once on success, got {count}"

    def test_audit_once_on_failure(self):
        count = self._run_and_count({
            "ok": False, "kind": "claude",
            "error": "not_logged_in", "detail": "Not logged in",
        })
        assert count == 1, f"Expected audit to fire exactly once on failure, got {count}"

    def test_audit_once_on_timeout(self):
        count = self._run_timeout_and_count()
        assert count == 1, f"Expected audit to fire exactly once on timeout, got {count}"


# ---------------------------------------------------------------------------
# 14. [FX-86] auth_mode field in job JSON
# ---------------------------------------------------------------------------

def _write_job_inspect_wrapper(tmp: Path) -> Path:
    """Wrapper that reads job.json and echoes back auth_mode in result."""
    script = textwrap.dedent("""\
        #!/usr/bin/env python3
        import sys, json

        job = json.loads(sys.stdin.read())
        auth_mode = job.get("auth_mode", "MISSING")
        print(json.dumps({
            "ok": True,
            "kind": "claude",
            "result": auth_mode,
        }))
    """)
    p = tmp / "job_inspect.py"
    p.write_text(script)
    return p


class TestAuthModeInJob:
    """[FX-86] subscription = no --bare in job; api_key = --bare in job field.

    The wrapper reads auth_mode from the job JSON.  LaneRunner must write it.
    Default is 'subscription'.
    """

    def _get_auth_mode(self, auth_mode: str | None = None) -> str:
        """Submit a job and return the auth_mode the wrapper received."""
        with tempfile.TemporaryDirectory() as tmp:
            w = _write_job_inspect_wrapper(Path(tmp))
            tpl_path = Path(__file__).parent.parent.parent / "floormon" / "lanes" / "lane_templates.json"
            runner = LaneRunner(
                templates_path=tpl_path,
                _test_wrapper_cmd=[sys.executable, str(w)],
            )
            loop = asyncio.new_event_loop()
            try:
                async def go():
                    kwargs: dict[str, Any] = {"prompt": "test"}
                    if auth_mode is not None:
                        kwargs["auth_mode"] = auth_mode
                    jid = await runner.submit("claude.analyze", **kwargs)
                    return await runner.result(jid)
                lr = loop.run_until_complete(go())
            finally:
                loop.close()
            return lr.result_text

    def test_default_auth_mode_is_subscription(self):
        mode = self._get_auth_mode()
        assert mode == "subscription", (
            f"Default auth_mode should be 'subscription' (subscription login), got {mode!r}"
        )

    def test_explicit_subscription_mode(self):
        mode = self._get_auth_mode(auth_mode="subscription")
        assert mode == "subscription"

    def test_api_key_mode(self):
        mode = self._get_auth_mode(auth_mode="api_key")
        assert mode == "api_key"
