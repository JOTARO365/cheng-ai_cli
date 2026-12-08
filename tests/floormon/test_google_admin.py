"""T-43: the interface runs against the Sim; the real one is read-only, asks for the read-only scopes only, pages, and is off unless switched on."""
from __future__ import annotations

import pytest

from floormon.google import SCOPES_READONLY, DirectoryError, GoogleAdminSim, RealGoogleAdmin, User

USERS = [User("boss@corp.example", "Boss", is_admin=True, is_super_admin=True, groups=("admins@corp.example",)),
         User("mint@corp.example", "Mint", groups=("sales@corp.example",)), User("old@corp.example", "Old", suspended=True)]


def sim():
    return GoogleAdminSim(USERS)


def test_the_sim_reads_users_groups_and_members():
    s = sim()
    assert [u.email for u in s.list_users()] == ["boss@corp.example", "mint@corp.example", "old@corp.example"]
    assert s.get_user("mint@corp.example").name == "Mint" and s.get_user("nobody@corp.example") is None
    assert s.list_groups() == ["admins@corp.example", "sales@corp.example"] and s.group_members("sales@corp.example") == ["mint@corp.example"]
    assert s.group_members("none@corp.example") == []


def test_the_sim_changes_state_and_returns_a_password_only_to_the_caller():
    s = sim()
    pw = s.create_user("new@corp.example", "New")
    assert pw.startswith("Tmp-") and len(pw) > 12 and s.get_user("new@corp.example").suspended is False
    assert all(pw not in repr(c) for c in s.calls) and all(pw not in repr(u) for u in s.users.values())
    s.suspend_user("mint@corp.example")
    assert s.get_user("mint@corp.example").suspended is True
    s.unsuspend_user("mint@corp.example")
    assert s.reset_password("mint@corp.example") != s.reset_password("mint@corp.example")
    s.set_groups("mint@corp.example", ["a@corp.example", "b@corp.example"])
    assert s.get_user("mint@corp.example").groups == ("a@corp.example", "b@corp.example") and s.group_members("sales@corp.example") == []


@pytest.mark.parametrize("call", [lambda s: s.create_user("mint@corp.example", "x"), lambda s: s.suspend_user("ghost@corp.example"), lambda s: s.get_user("Bad Email"),
                                  lambda s: s.get_user("UPPER@corp.example"), lambda s: s.set_groups("mint@corp.example", ["not an email"]), lambda s: s.unlock_user("ghost@corp.example")])
def test_bad_input_and_unknown_users_are_refused_with_a_code(call):
    with pytest.raises(DirectoryError):
        call(sim())


def test_a_failure_can_be_scripted_and_happens_once():
    s = sim()
    s.fail_next = "suspend_user"
    with pytest.raises(DirectoryError) as err:
        s.suspend_user("mint@corp.example")
    assert err.value.code == "directory_unavailable"
    s.suspend_user("mint@corp.example")


class Http:
    def __init__(self, replies):
        self.replies, self.sent = list(replies), []

    def __call__(self, method, url, headers, params):
        self.sent.append((method, url, dict(headers), dict(params)))
        return self.replies.pop(0)


def real(http, **kw):
    scopes = []
    return RealGoogleAdmin(domain="corp.example", token_for=lambda sc: scopes.append(sc) or "TOKEN-123456", transport=http, enabled=kw.get("enabled", True)), scopes


def test_the_real_one_is_off_until_a_person_turns_it_on_and_makes_no_call_before():
    http = Http([])
    r, _ = real(http, enabled=False)
    for fn in (r.list_users, r.list_groups, lambda: r.get_user("a@corp.example"), lambda: r.group_members("g@corp.example")):
        with pytest.raises(DirectoryError) as err:
            fn()
        assert err.value.code == "not_enabled"
    assert http.sent == []


def test_the_real_one_asks_with_the_read_only_scopes_and_follows_pages():
    http = Http([(200, {"users": [{"primaryEmail": "B@corp.example", "name": {"fullName": "B"}, "isAdmin": True}], "nextPageToken": "p2"}),
                 (200, {"users": [{"primaryEmail": "a@corp.example", "name": {"fullName": "A"}, "suspended": True, "isDelegatedAdmin": True}]})])
    r, scopes = real(http)
    users = r.list_users()
    assert [u.email for u in users] == ["a@corp.example", "b@corp.example"] and users[0].suspended and users[0].is_admin and not users[0].is_super_admin and users[1].is_super_admin
    assert http.sent[1][3]["pageToken"] == "p2" and http.sent[0][1].endswith("/admin/directory/v1/users") and http.sent[0][3]["domain"] == "corp.example"
    assert set(scopes[0]) == set(SCOPES_READONLY) and all(s.endswith(".readonly") for s in SCOPES_READONLY)
    assert all(m == "GET" for m, *_ in http.sent)


def test_the_real_one_maps_google_answers_and_never_changes_anything():
    r, _ = real(Http([(404, {}), (403, {}), (500, {}), (200, [])]))
    assert r.get_user("x@corp.example") is None
    for _ in range(3):
        with pytest.raises(DirectoryError):
            r.list_groups()
    for fn in (lambda: r.create_user("a@corp.example", "A"), lambda: r.suspend_user("a@corp.example"), lambda: r.reset_password("a@corp.example"),
               lambda: r.unlock_user("a@corp.example"), lambda: r.set_groups("a@corp.example", []), lambda: r.unsuspend_user("a@corp.example")):
        with pytest.raises(DirectoryError) as err:
            fn()
        assert err.value.code == "not_enabled"


def test_an_email_in_a_path_cannot_escape_it():
    http = Http([(404, {})])
    r, _ = real(http)
    with pytest.raises(DirectoryError):
        r.get_user("a/../../x@corp.example")
    assert http.sent == []
    r.get_user("a.b+c@corp.example")
    assert "%40" in http.sent[0][1] and "/users/a.b%2Bc%40corp.example" in http.sent[0][1]
