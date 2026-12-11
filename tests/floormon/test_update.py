"""
tests/floormon/test_update.py
-----------------------------
T-97 part 2: signed updates that can be undone.  Acceptance: "an update that is made to break is rolled back
and the old version works again".  Everything runs in a temporary folder that looks like an installed system;
nothing touches the real one.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_update.py -q
"""
from __future__ import annotations

import hashlib
import json
import os
import zipfile
from pathlib import Path

import pytest

from floormon.service.supervisor import Supervisor
from floormon.update import package as pkg
from floormon.update.apply import CRASHES_BEFORE_ROLLBACK, UpdateError, UpdateGuard, Updater

OLD = {
    "floormon/__init__.py": b"",
    "floormon/app.py": b"VERSION = 1\n",
    "floormon/old_only.py": b"X = 1\n",
    "scripts/run.ps1": b"# old\n",
    "requirements.txt": b"segno\n",
}


@pytest.fixture()
def keys(tmp_path):
    private, public = pkg.make_keypair()
    (tmp_path / "private.key").write_text(private)
    return tmp_path / "private.key", public


@pytest.fixture()
def system(tmp_path, keys):
    root = tmp_path / "installed"
    for rel, data in OLD.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    (root / "deploy" / "update").mkdir(parents=True)
    (root / "deploy" / "update" / "trusted_public.key").write_text(keys[1])
    (root / "data").mkdir()
    (root / "data" / "keep.txt").write_text("data")
    (root / "deploy" / "db" / "secrets").mkdir(parents=True)
    (root / "deploy" / "db" / "secrets" / "pw").write_text("secret")
    return root


def tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and "updates" not in p.parts}


def make(tmp_path, keys, files, version="1.0.1", delete=None, name="u.zip"):
    out = tmp_path / name
    pkg.build(files, version, out, pkg.load_private_key(keys[0]), delete=delete)
    return out


def _compile_reason(root, changed):
    for rel in changed:
        if rel.endswith(".py"):
            try:
                compile((root / rel).read_bytes(), rel, "exec")
            except SyntaxError:
                return "compile_failed"
    return None


def ok_check(root, changed):
    return None


def updater(system, check=ok_check):
    return Updater(system, check=check)


GOOD = {"floormon/app.py": b"VERSION = 2\n", "floormon/new.py": b"N = 1\n", "scripts/run.ps1": b"# new\n"}


# ── a good update ───────────────────────────────────────────────────────────

def test_a_good_update_is_written_then_confirmed_and_can_still_be_undone(system, tmp_path, keys):
    before = tree(system)
    up = updater(system)
    status = up.apply(make(tmp_path, keys, GOOD, delete=["floormon/old_only.py"]))
    assert status["state"] == "pending" and status["version"] == "1.0.1" and status["previous"] == "0.0.0"
    assert (system / "floormon/app.py").read_bytes() == b"VERSION = 2\n" and (system / "floormon/new.py").exists()
    assert not (system / "floormon/old_only.py").exists()
    assert up.restart_flag.exists()                                            # the supervisor is asked to restart
    assert up.confirm()["state"] == "confirmed"
    up.rollback()                                                               # even after confirming, the last one can be undone
    assert tree(system) == before and up.status()["version"] == "0.0.0"


def test_data_and_secrets_are_never_touched(system, tmp_path, keys):
    up = updater(system)
    up.apply(make(tmp_path, keys, GOOD))
    assert (system / "data/keep.txt").read_text() == "data" and (system / "deploy/db/secrets/pw").read_text() == "secret"


# ── the acceptance test: an update made to break is undone ─────────────────

def test_an_update_made_to_break_is_rolled_back_by_the_check_and_the_old_version_is_identical(system, tmp_path, keys):
    before = tree(system)
    broken = dict(GOOD, **{"floormon/app.py": b"def broken(:\n"})              # a syntax error
    from floormon.update import apply as apply_module

    def compile_only(root, changed):
        return apply_module.default_check(root, changed) if False else _compile_reason(root, changed)

    up = updater(system, check=compile_only)
    with pytest.raises(UpdateError, match="check_failed:compile_failed"):
        up.apply(make(tmp_path, keys, broken, delete=["floormon/old_only.py"]))
    assert tree(system) == before                                               # byte for byte, nothing left over
    assert up.status()["state"] == "rolled_back" and up.status()["version"] == "0.0.0"
    up.apply(make(tmp_path, keys, GOOD, name="v2.zip"))                         # and a good one can follow


def test_a_failure_in_the_middle_of_writing_puts_every_file_back(system, tmp_path, keys, monkeypatch):
    before = tree(system)
    from floormon.update import apply as apply_module
    real, calls = apply_module._atomic_write, {"n": 0}

    def flaky(path, data):
        calls["n"] += 1
        if calls["n"] == 3 and "installed" in str(path):                         # the third file written fails
            raise OSError("disk full")
        return real(path, data)

    monkeypatch.setattr(apply_module, "_atomic_write", flaky)
    up = updater(system)
    with pytest.raises(UpdateError, match="write_failed"):
        up.apply(make(tmp_path, keys, GOOD, delete=["floormon/old_only.py"]))
    monkeypatch.setattr(apply_module, "_atomic_write", real)
    assert tree(system) == before


def test_a_crash_that_leaves_applying_behind_is_undone_on_the_next_start(system, tmp_path, keys):
    before = tree(system)
    up = updater(system)
    up.apply(make(tmp_path, keys, GOOD, delete=["floormon/old_only.py"]))
    journal = up.journal()
    journal["state"] = "applying"                                                # what a power cut mid-write would leave
    up._save(journal)
    UpdateGuard(up).start()
    assert tree(system) == before and up.status()["state"] == "rolled_back"


def test_a_system_that_keeps_stopping_after_an_update_is_rolled_back_without_anyone(system, tmp_path, keys):
    before = tree(system)
    up = updater(system)
    up.apply(make(tmp_path, keys, GOOD))
    guard = UpdateGuard(up)
    results = [guard.crashed() for _ in range(CRASHES_BEFORE_ROLLBACK)]
    assert results == [False] * (CRASHES_BEFORE_ROLLBACK - 1) + [True]
    assert tree(system) == before and up.status()["state"] == "rolled_back"
    assert guard.crashed() is False                                              # nothing pending any more


def test_a_system_that_runs_well_confirms_the_update(system, tmp_path, keys):
    up = updater(system)
    up.apply(make(tmp_path, keys, GOOD))
    UpdateGuard(up).healthy()
    assert up.status()["state"] == "confirmed"


# ── refusing a bad package ──────────────────────────────────────────────────

def test_a_package_signed_with_another_key_is_refused_and_nothing_changes(system, tmp_path, keys):
    other = tmp_path / "other.key"
    other.write_text(pkg.make_keypair()[0])
    out = tmp_path / "x.zip"
    pkg.build(GOOD, "1.0.1", out, pkg.load_private_key(other))
    before = tree(system)
    with pytest.raises(UpdateError, match="signature_bad"):
        updater(system).apply(out)
    assert tree(system) == before


def rewrite(src: Path, dst: Path, change):
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(dst, "w") as b:
        for info in a.infolist():
            data = change(info.filename, a.read(info.filename))
            if data is not None:
                b.writestr(info.filename, data)
        change(None, None)


@pytest.mark.parametrize("what", ["file_changed", "manifest_changed", "unsigned", "extra_member", "missing_member"])
def test_a_tampered_package_is_refused_whole(system, tmp_path, keys, what):
    good = make(tmp_path, keys, GOOD)
    bad = tmp_path / "bad.zip"
    extras = []

    def change(name, data):
        if name is None:
            for extra in extras:
                pass
            return None
        if what == "file_changed" and name == "payload/floormon/app.py":
            return b"VERSION = 666\n"
        if what == "manifest_changed" and name == "manifest.json":
            return data.replace(b"1.0.1", b"9.9.9")
        if what == "unsigned" and name == "manifest.sig":
            return None
        if what == "missing_member" and name == "payload/floormon/new.py":
            return None
        return data

    rewrite(good, bad, change)
    if what == "extra_member":
        with zipfile.ZipFile(bad, "a") as z:
            z.writestr("payload/floormon/evil.py", b"print(1)")
    before = tree(system)
    with pytest.raises(UpdateError):
        updater(system).apply(bad)
    assert tree(system) == before and not (system / "floormon/evil.py").exists()


@pytest.mark.parametrize("rel", ["../outside.py", "/abs.py", "floormon/../../x.py", "data/x.py", "deploy/db/secrets/pw", "floormon/update/apply.py",
                                 ".git/config", "floormon\\x.py", "C:/x.py", "floormon/a.exe", "floormon/.hidden.py", "other/x.py",
                                 "floormon/secrets/k.json", "floormon/./x.py", "floormon//x.py"])
def test_paths_that_leave_the_allowed_folders_are_refused_even_when_signed(system, tmp_path, keys, rel):
    key = pkg.load_private_key(keys[0])
    out = tmp_path / "evil.zip"
    # build() applies the same rule, so write the zip by hand the way a hostile releaser would
    manifest = {"format": 1, "version": "1.0.1", "created": "x", "files": {rel: {"sha256": hashlib.sha256(b"x").hexdigest(), "size": 1}}, "delete": []}
    body = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("manifest.json", body)
        z.writestr("manifest.sig", key.sign(body).hex())
        z.writestr("payload/" + rel, b"x")
    before = tree(system)
    with pytest.raises(UpdateError):
        updater(system).apply(out)
    assert tree(system) == before and not (system.parent / "outside.py").exists()
    with pytest.raises(pkg.PackageError):
        pkg.build({rel: b"x"}, "1.0.1", tmp_path / "n.zip", key)


def test_an_older_or_equal_version_is_refused(system, tmp_path, keys):
    up = updater(system)
    up.apply(make(tmp_path, keys, GOOD, version="1.2.0"))
    up.confirm()
    for version, name in (("1.2.0", "same.zip"), ("1.1.9", "older.zip")):
        with pytest.raises(UpdateError, match="version_not_newer"):
            up.apply(make(tmp_path, keys, GOOD, version=version, name=name))


def test_a_second_update_waits_until_the_first_is_confirmed_or_undone(system, tmp_path, keys):
    up = updater(system)
    up.apply(make(tmp_path, keys, GOOD))
    with pytest.raises(UpdateError, match="previous_update_not_confirmed"):
        up.apply(make(tmp_path, keys, GOOD, version="1.0.2", name="b.zip"))


def test_a_link_in_the_way_is_refused(system, tmp_path, keys):
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, system / "scripts_link", target_is_directory=True)
        os.replace(system / "scripts_link", system / "floormon" / "linkdir")
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot make links")
    with pytest.raises(UpdateError, match="path_is_link"):
        updater(system).apply(make(tmp_path, keys, {"floormon/linkdir/x.py": b"x"}))
    assert not (outside / "x.py").exists()


def test_a_zip_that_claims_more_than_it_holds_is_refused(system, tmp_path, keys):
    out = tmp_path / "big.zip"
    manifest_files = {"floormon/big.py": b"a" * (pkg.MAX_FILE + 1)}
    with pytest.raises(UpdateError, match="file_too_big"):
        pkg.build(manifest_files, "1.0.1", out, pkg.load_private_key(keys[0]))
        updater(system).apply(out)


def test_two_updates_at_once_do_not_both_run(system, tmp_path, keys):
    up = updater(system)
    (up.dir).mkdir(parents=True, exist_ok=True)
    (up.dir / "apply.lock").write_text("x")
    with pytest.raises(UpdateError, match="busy"):
        up.apply(make(tmp_path, keys, GOOD))


# ── the supervisor with the guard ───────────────────────────────────────────

class Guard:
    def __init__(self, restarts=0, rolls=False):
        self.restarts, self.rolls, self.log = restarts, rolls, []

    def start(self):
        self.log.append("start")

    def restart_wanted(self):
        if self.restarts:
            self.restarts -= 1
            return True
        return False

    def healthy(self):
        self.log.append("healthy")

    def crashed(self):
        self.log.append("crashed")
        return self.rolls


def run_with_guard(guard, life, limit):
    from tests.floormon.test_service import Child, Clock, FakeStop
    clock = Clock()
    stop = FakeStop(clock, limit)
    said, children = [], []

    def spawn():
        children.append(Child(clock, life))
        return children[-1]

    Supervisor(spawn, clock=clock, say=said.append, tick=1.0, guard=guard).run(stop)
    return children, said


def test_the_supervisor_restarts_when_an_update_asks_and_confirms_after_a_good_run():
    guard = Guard(restarts=1)
    children, said = run_with_guard(guard, life=500, limit=200)
    assert guard.log[0] == "start" and "healthy" in guard.log
    assert any("restarting after an update" in line for line in said) and len(children) >= 2
    assert children[0].stopped is not None                                       # the old one was stopped


def test_the_supervisor_tells_the_guard_when_the_system_stops_and_starts_the_waits_over_after_an_undo():
    guard = Guard(rolls=True)
    children, said = run_with_guard(guard, life=3, limit=40)
    assert "crashed" in guard.log and any("update was undone" in line for line in said)


# ── the real check ──────────────────────────────────────────────────────────

def test_the_real_check_passes_on_this_tree_and_fails_when_the_system_cannot_be_imported(tmp_path):
    from floormon.update.apply import default_check
    root = Path(__file__).resolve().parents[2]
    assert default_check(root, ["floormon/launch.py"]) is None
    (tmp_path / "floormon").mkdir()
    (tmp_path / "floormon" / "__init__.py").write_text("")
    assert default_check(tmp_path, []) == "import_failed"
    (tmp_path / "floormon" / "bad.py").write_text("def x(:\n")
    assert default_check(tmp_path, ["floormon/bad.py"]) == "compile_failed"


@pytest.mark.parametrize("entry", [
    {"id": "../../x", "replaced": [], "created": [], "deleted": []},
    {"id": "20260101-000000-abcdef", "replaced": [], "created": ["deploy/db/secrets/x.txt"], "deleted": []},
    {"id": "20260101-000000-abcdef", "replaced": ["floormon/../../x.py"], "created": [], "deleted": []},
])
def test_a_tampered_journal_changes_nothing(tmp_path, entry):
    from floormon.update.apply import Updater, UpdateError
    updater = Updater.__new__(Updater)
    updater.dir, updater.root = tmp_path / "updates", tmp_path
    with pytest.raises(UpdateError, match="journal_invalid"):
        updater._restore(entry)
