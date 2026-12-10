"""The program folder lock used by the service installer, tried on a throw-away folder."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows access lists")

SCRIPT = Path(__file__).parents[2] / "scripts" / "ops" / "windows" / "lock_program_folder.ps1"
READER, WRITER = "S-1-5-19", "S-1-5-20"      # LocalService, NetworkService: stand-ins
OPEN = {"S-1-1-0", "S-1-5-11", "S-1-5-32-545"}        # Everyone, Authenticated Users, Users
WRITE, READ = 0x2, 0x1                                # FileSystemRights bits


def powershell(command: str) -> str:
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
                          capture_output=True, text=True, check=True, timeout=90).stdout


def rights(path: Path) -> dict[str, int]:
    """SID -> rights on the thing itself (entries meant only for children are left out)."""
    out = powershell(
        f"(Get-Acl -LiteralPath '{path}').Access | Where-Object {{ -not ($_.PropagationFlags -band 2) }} | "
        "ForEach-Object { $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value"
        " + ' ' + [int]$_.FileSystemRights }")
    found: dict[str, int] = {}
    for line in out.split("\n"):
        if line.strip():
            sid, value = line.split()
            found[sid] = found.get(sid, 0) | int(value)
    return found


def test_only_the_service_may_change_what_an_update_replaces(tmp_path):
    root = tmp_path / "program"
    for name in ("floormon", "scripts", "docs", "data", "deploy/secrets", ".venv"):
        (root / name).mkdir(parents=True)
    (root / "requirements.txt").write_text("x")
    (root / "floormon" / "a.py").write_text("x")
    subprocess.run(["icacls", str(root), "/grant", "*S-1-1-0:(OI)(CI)F"], capture_output=True, check=True)
    # an account nobody listed: on the top folder, on one file, and on a folder that does not inherit
    stranger = "*S-1-5-4"                                  # INTERACTIVE
    (root / "floormon" / "own.py").write_text("x")
    (root / "scripts" / "alone").mkdir()
    for target, extra in ((root, []), (root / "floormon" / "own.py", []),
                          (root / "scripts" / "alone", ["/inheritance:d"])):
        if extra:
            subprocess.run(["icacls", str(target), *extra], capture_output=True, check=True)
        subprocess.run(["icacls", str(target), "/grant", f"{stranger}:(M)"], capture_output=True, check=True)
    me = f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"
    powershell(f"& '{SCRIPT}' -Folder '{root}' -Operator '{me}' -Readers '*{READER}','*{WRITER}'"
               f" -Writer '*{WRITER}' -DataFolders '{root / 'data'}' -SecretFolders '{root / 'deploy/secrets'}' -Apply")

    for path in (root, root / "floormon" / "a.py", root / "floormon" / "own.py",
                 root / "scripts" / "alone", root / ".venv", root / "data"):
        assert not (OPEN | {"S-1-5-4"}) & set(rights(path)), path
    for path in (root, root / "floormon" / "a.py", root / "scripts", root / "docs",
                 root / "requirements.txt"):
        assert rights(path)[WRITER] & WRITE, path
    for path in (root / ".venv", root / "data", root / "deploy"):
        assert rights(path)[WRITER] & READ and not rights(path)[WRITER] & WRITE, path
    assert rights(root / "floormon" / "a.py")[READER] & READ
    assert not rights(root / "floormon" / "a.py")[READER] & WRITE
    assert READER not in rights(root / "data") and WRITER in rights(root / "data")
    assert not {READER, WRITER} & set(rights(root / "deploy" / "secrets"))
