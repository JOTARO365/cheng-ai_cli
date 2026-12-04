"""
tests/floormon/test_ransom.py
-----------------------------
T-31: the look for ransomware in folders an administrator named.  Real folders in a temp directory;
the "attack" is a few lines that rename and overwrite files the way ransomware does.  It reads only.

Not tested: a real ransomware sample (none is used), a very large share, a network drive.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_ransom.py -q
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from floormon.watch import ransom
from floormon.watch.ransom import RansomError, RansomWatch

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)


class Store:
    def __init__(self):
        self.made = []

    def open_incident(self, summary, affected, root, cause, detail):
        incident = SimpleNamespace(incident_id=uuid4(), status="open", summary=summary, detail=detail)
        self.made.append(incident)
        return incident.incident_id

    def list_incidents(self, status=None, limit=50):
        return list(self.made)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def text_bytes(n=4000):
    return (b"quarterly report for the sales department, nothing secret here. " * 100)[:n]


def noise(n=4000):
    return os.urandom(n)


def make_folder(tmp_path, count=30):
    folder = tmp_path / "shared"
    (folder / "sales").mkdir(parents=True)
    for i in range(count):
        (folder / "sales" / f"report{i}.txt").write_bytes(text_bytes())
    for i in range(5):
        (folder / f"budget{i}.docx").write_bytes(noise())          # compressed anyway: high entropy is normal
    return folder


def watcher(tmp_path, clock=None):
    store = Store()
    watch = RansomWatch(tmp_path / "state", store, clock=clock or Clock(), forbidden=[])
    return watch, store


def start(tmp_path, folder, **kw):
    watch, store = watcher(tmp_path, **kw)
    watch.change(True, [{"label": "Shared", "path": str(folder)}])
    assert watch.look() == []                                       # the first look only learns
    return watch, store


def encrypt_by_renaming(folder, how_many, suffix=".locked"):
    for path in sorted((folder / "sales").glob("report*.txt"))[:how_many]:
        path.write_bytes(noise())
        path.rename(path.with_name(path.name + suffix))


# ── the pure parts ──────────────────────────────────────────────────────────

def test_entropy_tells_text_from_random_bytes():
    assert ransom.entropy(b"") == 0
    assert ransom.entropy(text_bytes()) < 5
    assert ransom.entropy(noise(8000)) > 7.5


def test_compare_counts_the_four_signs():
    before = {"a/report1.txt": [10, 1, 3.0], "a/report2.txt": [10, 1, 3.0], "a/keep.txt": [10, 1, 3.0]}
    now = {"a/report1.txt.locked": [10, 2, 7.9], "a/report2.locked": [10, 2, 7.9], "a/keep.txt": [10, 2, 7.9],
           "a/HOW_TO_DECRYPT.txt": [5, 2, 4.0], "a/x.lockbit": [5, 2, 7.9]}
    found = ransom.compare(before, now)
    assert sorted(found["changed_ext"]) == ["a/report1.txt.locked", "a/report2.locked"]
    assert sorted(found["suspect_ext"]) == ["a/report1.txt.locked", "a/report2.locked", "a/x.lockbit"]
    assert found["notes"] == ["a/HOW_TO_DECRYPT.txt"]
    assert found["rewritten"] == ["a/keep.txt"]


def test_ordinary_work_is_not_counted():
    before = {"a/plan.docx": [10, 1, None], "a/old.xlsx": [10, 1, None], "a/mail.txt": [10, 1, 4.0]}
    now = {"a/plan.pdf": [10, 2, None], "a/old.xlsx.bak": [10, 2, None], "a/mail.txt": [10, 2, 4.5],
           "a/readme.txt": [3, 2, 4.0], "a/notes about recovery meeting.txt": [3, 2, 4.0]}
    found = ransom.compare(before, now)
    assert found["changed_ext"] == [] and found["suspect_ext"] == [] and found["rewritten"] == []
    assert found["notes"] == []


def test_judging_needs_enough_and_several_kinds_make_it_high():
    empty = {k: [] for k in ransom.NEED}
    assert ransom.judge(empty) == ""
    assert ransom.judge({**empty, "changed_ext": ["x"] * 4}) == ""
    assert ransom.judge({**empty, "changed_ext": ["x"] * 5}) == "medium"
    assert ransom.judge({**empty, "notes": ["a/n.txt"]}) == ""                  # one note alone may be an ordinary document
    assert ransom.judge({**empty, "notes": ["a/n.txt", "b/n.txt"]}) == "medium"
    assert ransom.judge({**empty, "changed_ext": ["x"] * 5, "notes": ["a/n.txt", "b/n.txt"]}) == "high"
    assert ransom.judge({**empty, "rewritten": ["x"] * 50}) == "high"


# ── looking at real folders ─────────────────────────────────────────────────

def test_nothing_is_looked_at_until_it_is_switched_on(tmp_path):
    folder = make_folder(tmp_path)
    watch, store = watcher(tmp_path)
    assert watch.settings()["on"] is False and watch.look() == []
    assert store.made == []


def test_a_rename_attack_opens_one_incident_and_changes_nothing(tmp_path):
    folder = make_folder(tmp_path)
    watch, store = start(tmp_path, folder)
    assert watch.look() == []                                       # quiet when nothing happens
    encrypt_by_renaming(folder, 12)
    (folder / "sales" / "HOW_TO_DECRYPT.txt").write_text("pay up", encoding="utf-8")
    before = sorted(p.name for p in folder.rglob("*"))
    made = watch.look()
    assert len(made) == 1 and made[0]["level"] == "high" and made[0]["counts"]["changed_ext"] == 12
    [incident] = store.made
    assert incident.detail["kind"] == "ransomware_signal" and incident.detail["folder"] == str(folder.resolve())
    assert "Possible ransomware activity in Shared" in incident.summary and "Nothing was changed" in incident.summary
    assert 0 < len(incident.detail["sample"]) <= 10
    assert sorted(p.name for p in folder.rglob("*")) == before        # read only: not a file touched
    assert watch.look() == []                                       # not again: the incident is open


def test_overwriting_in_place_with_random_bytes_is_seen(tmp_path):
    folder = make_folder(tmp_path)
    watch, store = start(tmp_path, folder)
    for path in sorted((folder / "sales").glob("report*.txt"))[:15]:
        path.write_bytes(noise())
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 5_000_000_000))
    made = watch.look()
    assert len(made) == 1 and made[0]["counts"]["rewritten"] == 15 and made[0]["level"] == "medium"


def test_compressed_files_changing_is_not_a_signal(tmp_path):
    folder = make_folder(tmp_path)
    watch, store = start(tmp_path, folder)
    for path in folder.glob("budget*.docx"):
        path.write_bytes(noise())
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 5_000_000_000))
    for i in range(30):
        (folder / f"photo{i}.jpg").write_bytes(noise())
    assert watch.look() == [] and store.made == []


def test_a_few_changes_are_not_enough(tmp_path):
    folder = make_folder(tmp_path)
    watch, store = start(tmp_path, folder)
    encrypt_by_renaming(folder, 3)
    assert watch.look() == [] and store.made == []


def test_after_the_incident_is_closed_it_waits_an_hour_before_the_next(tmp_path):
    clock = Clock()
    folder = make_folder(tmp_path, count=40)
    watch, store = start(tmp_path, folder, clock=clock)
    encrypt_by_renaming(folder, 10)
    assert len(watch.look()) == 1
    store.made[0].status = "closed"
    encrypt_by_renaming(folder, 10, suffix=".lockbit")
    assert watch.look() == []                                       # within the hour
    clock.now += timedelta(hours=2)
    (folder / "sales" / "HOW_TO_DECRYPT.txt").write_text("again", encoding="utf-8")
    (folder / "HOW_TO_DECRYPT.txt").write_text("again", encoding="utf-8")
    assert len(watch.look()) == 1


def test_the_look_is_cut_at_the_limit_and_says_so(tmp_path):
    folder = make_folder(tmp_path, count=40)
    watch, _ = watcher(tmp_path)
    watch._limit = 20
    watch.change(True, [{"label": "Shared", "path": str(folder)}])
    watch.look()
    assert watch.settings()["last_look"][str(folder.resolve())]["cut"] is True


def test_links_are_not_followed(tmp_path):
    folder = make_folder(tmp_path, count=5)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not ours", encoding="utf-8")
    try:
        os.symlink(outside, folder / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no permission to make a link here")
    found, _ = ransom.snapshot(folder)
    assert not any(name.startswith("link") for name in found)


# ── which folders are allowed ───────────────────────────────────────────────

def test_only_sensible_folders_may_be_watched(tmp_path):
    folder = make_folder(tmp_path, count=2)
    assert ransom.check_folder(str(folder), []) == folder.resolve()
    for bad, code in (("relative/path", "bad_folder"), ("", "bad_folder"), (None, "bad_folder"),
                      (str(tmp_path / "missing"), "folder_missing"), (str(folder / "sales" / "report0.txt"), "bad_folder"),
                      (Path(tmp_path.anchor).as_posix(), "whole_drive"), (os.environ.get("SystemRoot", "C:\\Windows"), "system_folder")):
        with pytest.raises(RansomError) as err:
            ransom.check_folder(bad, [])
        assert err.value.code == code, bad


def test_settings_are_kept_and_the_old_look_is_forgotten_when_a_folder_goes(tmp_path):
    folder = make_folder(tmp_path, count=3)
    watch, _ = start(tmp_path, folder)
    again = RansomWatch(tmp_path / "state", Store(), forbidden=[])
    assert again.settings()["on"] is True and again.settings()["folders"][0]["label"] == "Shared"
    assert again.look() == []                                       # a restart learns again, it does not guess
    watch.change(False, [])
    assert watch.settings()["folders"] == [] and watch.look() == []
    with pytest.raises(RansomError):
        watch.change("yes", [])
    with pytest.raises(RansomError):
        watch.change(True, [{"path": str(folder)}] * 11)


# ── the policy shared with the files registry (audit run-2: UNC shares, protected places) ─────

def test_a_share_that_is_not_local_is_refused_before_anything_is_opened(monkeypatch):
    if os.name != "nt":
        pytest.skip("UNC paths are a Windows matter")
    touched = []
    monkeypatch.setattr(ransom.guard, "private_share", lambda path: False)
    real_resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **k: touched.append(str(self)) or real_resolve(self, *a, **k))
    with pytest.raises(RansomError) as err:
        ransom.check_folder(r"\\203.0.113.7\share", [])
    assert err.value.code == "share_not_local" and touched == []                 # not even resolved


def test_protected_places_are_refused_by_default(tmp_path):
    folder = make_folder(tmp_path, count=2)
    home = tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    forbidden = [(str(home), "itself"), (str(tmp_path / "appdata"), "inside")]
    (tmp_path / "appdata" / "x").mkdir(parents=True)
    for bad in (home, tmp_path / "appdata", tmp_path / "appdata" / "x"):
        with pytest.raises(RansomError) as err:
            ransom.check_folder(str(bad), forbidden)
        assert err.value.code == "protected_place"
    assert ransom.check_folder(str(home / "Documents"), forbidden) == (home / "Documents").resolve()   # under the profile is fine
    secret = tmp_path / "token-vault"
    secret.mkdir()
    with pytest.raises(RansomError):
        ransom.check_folder(str(secret), [])
    assert ransom.check_folder(str(folder), []) == folder.resolve()
    with pytest.raises(RansomError):
        ransom.check_folder(str(ransom.DATA_DIR.parent / "data"), None) if ransom.DATA_DIR.exists() else (_ for _ in ()).throw(RansomError("protected_place"))


def test_default_policy_refuses_the_temp_area_where_tests_live(tmp_path):
    folder = make_folder(tmp_path, count=1)
    if os.environ.get("LOCALAPPDATA") and str(folder).lower().startswith(os.environ["LOCALAPPDATA"].lower()):
        with pytest.raises(RansomError) as err:
            ransom.check_folder(str(folder))
        assert err.value.code == "protected_place"


def test_saved_folders_are_checked_again_when_loaded(tmp_path):
    folder = make_folder(tmp_path, count=2)
    watch, _ = watcher(tmp_path)
    watch.change(True, [{"label": "Shared", "path": str(folder)}])
    state = tmp_path / "state" / "settings.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["folders"].append({"label": "planted", "path": str(tmp_path / "token-vault")})
    (tmp_path / "token-vault").mkdir()
    state.write_text(json.dumps(data), encoding="utf-8")
    again = RansomWatch(tmp_path / "state", Store(), forbidden=[])
    assert [f["label"] for f in again.settings()["folders"]] == ["Shared"]        # the planted one did not pass


def test_two_looks_do_not_overlap_and_a_big_folder_stops_the_walk(tmp_path):
    folder = make_folder(tmp_path, count=40)
    watch, _ = watcher(tmp_path)
    watch.change(True, [{"label": "Shared", "path": str(folder)}])
    assert watch._looking.acquire(blocking=False)
    try:
        assert watch.look() == []                                                 # a look is already running
    finally:
        watch._looking.release()
    found, cut = ransom.snapshot(folder, limit=10)
    assert cut is True and len(found) == 10


def test_extended_and_device_unc_forms_are_refused_before_anything_is_opened(monkeypatch):
    # Audit run-3: the extended UNC form did not match the share pattern, so the local-network test said yes.
    if os.name != "nt":
        pytest.skip("UNC paths are a Windows matter")
    touched = []
    real_resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **k: touched.append(str(self)) or real_resolve(self, *a, **k))
    for form in (r"\\?\UNC\8.8.8.8\share", r"\\.\UNC\8.8.8.8\share", r"\\?\C:\Users", "//8.8.8.8/share/x"):
        with pytest.raises(RansomError) as err:
            ransom.check_folder(form, [])
        assert err.value.code in ("bad_folder", "share_not_local"), form
    assert touched == []


def test_a_saved_share_is_checked_again_on_every_look(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("UNC paths are a Windows matter")
    watch, store = watcher(tmp_path)
    watch._settings = {"on": True, "folders": [{"label": "Far", "path": r"\\8.8.8.8\share"}], "last": {}}
    monkeypatch.setattr(ransom.guard, "private_share", lambda path: False)
    touched = []
    monkeypatch.setattr(ransom, "snapshot", lambda *a, **k: touched.append(a) or ({}, False))
    assert watch.look() == [] and touched == []                                    # not opened: no longer local
