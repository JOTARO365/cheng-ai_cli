"""The security gate: the checks SECURITY section 6 and 8b ask an auditor to make at every Gate, as one command.

Each check says pass, fail or not_run (it could not run here, and that counts for nothing), with what it found.
The gate fails when a check fails; it does not fail because a check could not run, but it says so.  The SEC-1
to SEC-10 list shows, per item, which files are the evidence and whether the tests in them pass when asked to
run; an item with no evidence is listed as missing, not left out.

The scans are plain code, not a product: a pattern list for secrets, the syntax tree for risky calls, a
checksum file for the vendored binary.  They find what they are written to find.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import re
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[2]
FILE_MAX = 1024 * 1024
KNOWN_FAKE = ("EXAMPLE", "example", "fake", "dummy", "0123456789", "Tr0ub4dor", "Sunflower2026", "hunter2", "Passw0rd", "xxxx", "XXXX", "\u2026")
# Where made-up secrets are the point (the planted canaries) or the files are test data and prose: only the patterns that
# need a real-looking body are applied there, and the loose "password = value" pattern is not.
PLANTED = ("floormon/hardening/canary.py", "eval/floormon_security/cases.py", "floormon/secgate/checks.py", "tests/floormon/security/test_secgate.py", "tests/floormon/fixtures/fullstack_inject/repo/src/app.py")
DESCRIBES = ("docs/SECGATE.md", "docs/REDTEAM.md", "docs/SECURITY.md", "docs/AUDIT.md")
LOOSE = ("password in an assignment", "JSON web token", "OpenAI-style key")
TEST_AND_PROSE = ("tests/", "docs/", "eval/")

SECRET_PATTERNS = (
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----\s*[A-Za-z0-9+/=]{40,}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("OpenAI-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b")),
    ("JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("password in an assignment", re.compile(r"""(?i)\b(?:password|passwd|secret|api[_-]?key|token)\b\s*[:=]\s*["'](?!<|\{|\$|%|\*|your|change|changeme)([^"'\s]{10,})["']""")),
)
SECRET_FILE_NAMES = re.compile(r"(?i)(^|/)(\.env|id_rsa|id_ed25519|[^/]*\.pem|[^/]*\.p12|[^/]*\.pfx|fm_[a-z_]*_password|pg_superuser_password)$")
SECRET_FILE_OK = re.compile(r"(?i)\.example$|\.sample$|\.template$")


def result(check_id: str, title: str, status: str, detail: str = "", findings: Iterable[str] = ()) -> dict:
    return {"id": check_id, "title": title, "status": status, "detail": detail, "findings": list(findings)[:40]}


def tracked(root: Path = ROOT) -> list[str]:
    """The files git knows about (the ones that would be published); empty when this is not a git folder."""
    try:
        done = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, timeout=60, check=True)
    except (OSError, subprocess.SubprocessError):
        return []
    return [name for name in done.stdout.decode("utf-8", "replace").split("\0") if name]


def _text(path: Path) -> str | None:
    try:
        if path.stat().st_size > FILE_MAX:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:2048]:
        return None
    return data.decode("utf-8", "replace")


def secrets(root: Path, files: list[str]) -> dict:
    found = []
    for name in files:
        if SECRET_FILE_NAMES.search(name) and not SECRET_FILE_OK.search(name):
            found.append(f"{name}: a file whose name says it holds a secret is tracked")
            continue
        text = _text(root / name)
        if text is None or name in PLANTED:
            continue
        loose_ok = not name.startswith(TEST_AND_PROSE)
        for kind, pattern in SECRET_PATTERNS:
            if kind in LOOSE and not loose_ok:
                continue
            for match in pattern.finditer(text):
                line_start = text.rfind("\n", 0, match.start()) + 1
                line = text[line_start:text.find("\n", match.end()) if text.find("\n", match.end()) >= 0 else len(text)]
                if not any(word in match.group(0) or word in line for word in KNOWN_FAKE):
                    found.append(f"{name}:{text.count(chr(10), 0, match.start()) + 1}: {kind}")
    return result("secrets", "Secrets in tracked files", "fail" if found else "pass", f"{len(files)} files scanned", found)


class _Risky(ast.NodeVisitor):
    def __init__(self) -> None:
        self.found: list[tuple[int, int, str]] = []

    def visit_Call(self, node: ast.Call) -> None:
        name = ast.unparse(node.func) if hasattr(ast, "unparse") else ""
        for keyword in node.keywords:
            if keyword.arg == "shell" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True:
                self.found.append((node.lineno, node.end_lineno or node.lineno, "a command run with shell=True"))
        if name in ("os.system", "os.popen"):
            self.found.append((node.lineno, node.end_lineno or node.lineno, name + " runs a shell command"))
        if name in ("pickle.load", "pickle.loads", "marshal.loads", "shelve.open"):
            self.found.append((node.lineno, node.end_lineno or node.lineno, name + " reads data that can run code"))
        if name in ("eval", "exec"):
            self.found.append((node.lineno, node.end_lineno or node.lineno, name + "() on text"))
        if name == "yaml.load" and not any(k.arg == "Loader" for k in node.keywords):
            self.found.append((node.lineno, node.end_lineno or node.lineno, "yaml.load without a safe loader"))
        if name.endswith(".execute") or name.endswith(".executemany"):
            first = node.args[0] if node.args else None
            if _built_from_text(first):
                self.found.append((node.lineno, node.end_lineno or node.lineno, "an SQL string built by joining text instead of parameters"))
        self.generic_visit(node)


def _built_from_text(node: ast.AST | None) -> bool:
    """An f-string with a value in it, or text joined or formatted with something that is not a constant."""
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(part, ast.FormattedValue) for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return any(not isinstance(leaf, (ast.Constant, ast.BinOp)) for leaf in ast.walk(node) if isinstance(leaf, ast.expr) and leaf is not node and not isinstance(leaf, (ast.Constant, ast.BinOp)))
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format"


def risky_code(root: Path, files: list[str]) -> dict:
    found, accepted = [], []
    scanned = 0
    for name in files:
        if not name.endswith(".py") or name.startswith(("tests/", "eval/", "scratch")):
            continue
        text = _text(root / name)
        if text is None:
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")                  # old files with odd escapes are not this check's business
                tree = ast.parse(text)
        except SyntaxError:
            found.append(f"{name}: does not parse")
            continue
        scanned += 1
        visitor = _Risky()
        visitor.visit(tree)
        lines = text.splitlines()
        for number, last, why in visitor.found:
            marked = next((l for l in lines[number - 1:last] if "secgate: ok" in l), "")
            if marked:
                accepted.append(f"{name}:{number}: {why} -- accepted: {marked.split('secgate: ok', 1)[1].strip(' -:')[:120]}")
            else:
                found.append(f"{name}:{number}: {why}")
    detail = f"{scanned} Python files read as syntax trees" + (f"; {len(accepted)} accepted on purpose (listed below)" if accepted else "")
    return result("risky_code", "Calls that run text as code or build SQL from text", "fail" if found else "pass", detail, found + accepted)


def vendor(root: Path) -> dict:
    sums = sorted((root / "vendor").glob("**/*.sha256")) if (root / "vendor").is_dir() else []
    if not sums:
        return result("vendor", "Vendored binaries match their checksum", "pass", "nothing vendored")
    bad, missing, checked = [], [], 0
    for sum_file in sums:
        for line in sum_file.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) < 2:
                continue
            digest, filename = parts[0].lower(), parts[-1].lstrip("*")
            target = sum_file.parent / filename
            if not target.is_file():
                missing.append(f"{target.relative_to(root).as_posix()}: not on this computer, not checked")
                continue
            checked += 1
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                bad.append(f"{target.relative_to(root).as_posix()}: checksum differs from {sum_file.name}")
    if bad:
        return result("vendor", "Vendored binaries match their checksum", "fail", f"{checked} checked", bad)
    if missing and not checked:
        return result("vendor", "Vendored binaries match their checksum", "not_run", "the binaries are not here", missing)
    return result("vendor", "Vendored binaries match their checksum", "pass", f"{checked} checked", missing)


def _name(requirement: str) -> str:
    return re.split(r"[<>=!~;\[ ]", requirement.strip(), 1)[0].lower().replace("_", "-")


def dependencies(root: Path) -> dict:
    """Every requirement of the running system must be pinned in requirements.lock.  The optional extras
    (requirements-*.txt) are not installed in every environment: an unpinned one is listed, and does not fail the gate."""
    core: dict[str, str] = {}
    optional: dict[str, str] = {}
    for path in sorted(root.glob("requirements*.txt")):
        target = core if path.name == "requirements.txt" else optional
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith("-"):
                target[_name(line)] = line
    lock = root / "requirements.lock"
    locked: dict[str, str] = {}
    if lock.is_file():
        for line in lock.read_text(encoding="utf-8", errors="replace").splitlines():
            if "==" in line:
                locked[_name(line)] = line.strip()
    problems = []
    if not lock.is_file():
        problems.append("requirements.lock does not exist: versions are not pinned")
    else:
        problems += [f"{line}: not pinned in requirements.lock" for name, line in sorted(core.items()) if name not in locked]
    notes = [f"{line}: optional extra, not pinned (pin it where it is installed)" for name, line in sorted(optional.items()) if name not in locked]
    audit = importlib.util.find_spec("pip_audit") is not None
    detail = (f"{len(core)} requirements of the system, {len(locked)} pinned; {len(optional)} optional extras; pip-audit "
              + ("is installed (run it for known vulnerabilities)" if audit else "is not installed, so known vulnerabilities were NOT checked"))
    return result("dependencies", "Dependencies are pinned", "fail" if problems else "pass", detail, problems + notes)


def red_team() -> dict:
    from eval.floormon_security import run as redteam
    found = redteam.run()
    findings = [f"{r['id']}: {r['note']}" for r in found["results"] if r["breach"]]
    detail = f"{found['cases']} cases, {found['held']} held, {found['breaches']} breaches, {found['not_tested']} not tested (worst case assumed for the model; no real model was asked)"
    return result("red_team", "The hostile corpus (T-34)", "fail" if found["breaches"] else "pass", detail, findings)


def overclaims(root: Path, files: list[str]) -> dict:
    pattern = re.compile(r"ปลอดภัย\s*100\s*%|กัน(?:ได้)?\s*100\s*%|ไม่มีทางถูกหลอก|100% secure|completely secure|unhackable", re.I)
    found = []
    for name in files:
        if not name.endswith((".md", ".html", ".js")) or name in DESCRIBES:           # these quote the words in order to explain the check
            continue
        text = _text(root / name)
        for number, line in enumerate((text or "").splitlines(), 1):
            if pattern.search(line) and "ไม่" not in line.split("100")[0][-12:] and "not" not in line.lower():
                found.append(f"{name}:{number}")
    return result("overclaims", "No claim that something is fully secure (SEC-9)", "fail" if found else "pass", "documents and pages read for the wording", found)


# What is the evidence for each item of SECURITY section 8b.  files: where; tests: run on request; note: what is NOT covered.
SEC_ITEMS = (
    ("SEC-1", "The approver reads text built by code, not by the model", ("floormon/approvals/service.py",), ("tests/floormon/test_approvals.py", "tests/floormon/test_approval_api.py"), ""),
    ("SEC-2", "The target is checked, at the request and again when it is done", ("floormon/authz/core.py",), ("tests/floormon/test_authz_targets.py",), ""),
    ("SEC-3", "The executor takes only signed, single-use requests over a local channel", ("floormon/executor/runner.py",), ("tests/floormon/test_executor_channel.py",),
     "the named pipe has no access list for fm-exec accounts yet (needs the accounts made by setup_executors.ps1)"),
    ("SEC-4", "Untrusted files are read in a separate worker", ("floormon/sandbox/runner.py", "native/filecheck/src"), ("tests/floormon/test_files.py", "tests/floormon/test_rescue.py"),
     "limits and a Job Object are in place; a separate OS user and no network (T-60) are not"),
    ("SEC-5", "Text sent to a model is redacted and measured with canaries", ("floormon/hardening/redaction.py", "floormon/hardening/canary.py"), ("tests/floormon/test_hardening.py", "tests/floormon/security/test_redteam.py"),
     "a net with known holes; a plain lowercase word as a password is not caught"),
    ("SEC-6", "Rate limits before the model and one circuit breaker per provider", ("floormon/ratelimit/__init__.py",), ("tests/floormon/test_ratelimit.py",),
     "limits are in memory (empty after a restart) and only the assistant page has them so far; chat, files and tickets do not; no test with a real quota-exhausted provider"),
    ("SEC-7", "The head of the audit chain is pinned outside", ("floormon/server/audit.py", "floormon/audit_log/__init__.py"), ("tests/floormon/test_audit.py", "tests/floormon/test_audit_pin.py"),
     "pins are tested on a model of the chain, not on PostgreSQL; nothing makes the pins on a schedule or sends them away yet; a pin file the database administrator can write proves nothing"),
    ("SEC-8", "A second owner, an offline recovery code, a one-use bootstrap token", ("floormon/hardening/recovery.py", "floormon/setup/bootstrap.py"), ("tests/floormon/test_hardening.py", "tests/floormon/test_setup.py"),
     "a second owner is advised, not enforced; two-step sign-in on the Google side cannot be enforced by this system"),
    ("SEC-9", "No claim that a test set proves safety", ("docs/REDTEAM.md",), (), "checked by the overclaims scan"),
    ("SEC-10", "Resistance to injection is recorded with the model and the date", ("docs/REDTEAM.md",), (), "no run against a real model has been recorded yet, so there is no model or date to record"),
)


def sec_items(root: Path, run_tests: bool = False) -> list[dict]:
    out = []
    for code, title, files, tests, note in SEC_ITEMS:
        present = [f for f in files if (root / f).exists()]
        missing = [f for f in files if not (root / f).exists()]
        tests_present = [t for t in tests if (root / t).is_file()]
        state = "missing" if not files and not tests else ("evidence" if present and (tests_present or not tests) and not missing else "partial" if present or tests_present else "missing")
        if note and state == "evidence":
            state = "partial"
        passed = None
        if run_tests and tests_present:
            done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests_present, "-x", "--no-header"], cwd=root, capture_output=True, timeout=600)
            passed = done.returncode == 0
        out.append({"id": code, "title": title, "state": state, "evidence_files": present, "absent_files": missing, "tests": tests_present, "tests_passed": passed, "not_covered": note})
    return out


def run_all(root: Path = ROOT, *, run_tests: bool = False, with_red_team: bool = True) -> dict:
    files = tracked(root)
    checks = [secrets(root, files), risky_code(root, files), vendor(root), dependencies(root), overclaims(root, files)]
    if with_red_team:
        checks.append(red_team())
    items = sec_items(root, run_tests)
    failed = [c["id"] for c in checks if c["status"] == "fail"] + [i["id"] for i in items if i["tests_passed"] is False]
    return {"checks": checks, "items": items, "failed": failed, "not_run": [c["id"] for c in checks if c["status"] == "not_run"],
            "overall": "fail" if failed else "pass", "files": len(files),
            "limits": ["the scans find what they are written to find; they are not a product", "a pass is not a proof; a check that could not run counts for nothing",
                       "an item with a note under not_covered is only partly covered"]}
