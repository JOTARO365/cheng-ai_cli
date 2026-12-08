"""T-47: certificate, DNS and port checks with fakes; and the list of targets cannot be bypassed."""
from __future__ import annotations

import ssl
from datetime import datetime, timedelta, timezone

import pytest

from floormon.svcwatch import TargetError, Targets, check_cert, check_dns, check_port, cert_state

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
T = Targets(frozenset({("erp.corp.example", 443), ("mail.corp.example", 443), ("mail.corp.example", 25)}))


def test_certificate_states_follow_the_days_left():
    assert cert_state(60) == "ok" and cert_state(29.9) == "warn" and cert_state(6.9) == "bad" and cert_state(-1) == "bad"
    got = check_cert(T, "erp.corp.example", not_after=lambda h, p: NOW + timedelta(days=20), now=lambda: NOW)
    assert got["state"] == "warn" and got["days_left"] == 20.0


def test_a_certificate_that_is_not_trusted_or_unreachable_is_said_plainly():
    def untrusted(h, p):
        raise ssl.SSLCertVerificationError("bad")

    def down(h, p):
        raise OSError("down")
    assert check_cert(T, "erp.corp.example", not_after=untrusted)["state"] == "bad"
    assert check_cert(T, "erp.corp.example", not_after=down)["state"] == "unknown"


def test_only_listed_hosts_and_ports_are_ever_contacted():
    calls = []
    for host, port in (("evil.example", 443), ("erp.corp.example", 22), ("127.0.0.1", 443), ("erp.corp.example\r\n", 443), (None, 443), ("erp.corp.example", True), ("erp.corp.example", 0),
                       ("erp.corp.example", "443"), ("ERP.corp.example.evil.com", 443)):
        with pytest.raises(TargetError):
            check_port(T, host, port, connect=lambda h, p: calls.append((h, p)) or True)
    assert calls == []
    assert check_port(T, "ERP.CORP.EXAMPLE", 443, connect=lambda h, p: calls.append((h, p)) or True)["state"] == "ok" and calls == [("erp.corp.example", 443)]


def test_dns_must_give_exactly_the_expected_answer():
    assert check_dns(T, "erp.corp.example", ["10.0.0.5"], resolve=lambda n: ["10.0.0.5"])["state"] == "ok"
    moved = check_dns(T, "erp.corp.example", ["10.0.0.5"], resolve=lambda n: ["10.0.0.5", "6.6.6.6"])
    assert moved["state"] == "bad" and moved["why"] == "answer_differs"
    def none(n):
        raise OSError("nx")
    assert check_dns(T, "erp.corp.example", ["10.0.0.5"], resolve=none)["why"] == "no_answer"
    for bad in ([], "10.0.0.5", [5], None):
        with pytest.raises(TargetError):
            check_dns(T, "erp.corp.example", bad, resolve=lambda n: [])


def test_a_closed_port_is_bad():
    assert check_port(T, "mail.corp.example", 25, connect=lambda h, p: False)["state"] == "bad"


def test_a_port_opened_for_one_machine_is_not_opened_for_the_others_and_odd_lists_are_refused():       # second check
    with pytest.raises(TargetError):
        check_port(T, "erp.corp.example", 25, connect=lambda h, p: True)
    for bad in ({("a..b", 443)}, {("x", 0)}, {("127.0.0.1\n", 443)}, {(5, 443)}, {("x", True)}):
        with pytest.raises(TargetError):
            Targets(frozenset(bad))
    assert Targets(frozenset({("Erp.Corp.Example", 8443)})).check("erp.corp.example", 8443) == ("erp.corp.example", 8443)
    assert check_dns(Targets(frozenset({("h.example", 8443)})), "h.example", ["::1"], 8443, resolve=lambda n: ["0:0:0:0:0:0:0:1"])["state"] == "ok"
    naive = check_cert(T, "erp.corp.example", not_after=lambda h, p: datetime(2030, 1, 1))
    assert naive["state"] == "unknown"


def test_odd_lists_and_mapped_addresses():                                                              # third check
    for bad in (frozenset(), frozenset({"abc"}), frozenset({("a", 1, 2)})):
        with pytest.raises(TargetError):
            Targets(bad)
    assert check_dns(T, "erp.corp.example", ["1.2.3.4"], resolve=lambda n: ["::ffff:1.2.3.4"])["state"] == "ok"
    assert check_dns(T, "erp.corp.example", ["1.2.3.4"], resolve=lambda n: None)["state"] == "bad"


def test_host_labels_are_bounded_and_the_real_probes_fail_closed_on_this_machine():                   # T-47 checker round 1
    from floormon.svcwatch import HOST, Targets, check_port, real_connect
    for bad in ("a.-b", "-a.b", "a-.b", "x" * 64 + ".lan", "a..b", "a b", ""):
        assert not HOST.fullmatch(bad), bad
    for good in ("files.office.lan", "a", "srv-1.lan", "x" * 63 + ".lan"):
        assert HOST.fullmatch(good), good
    assert real_connect("127.0.0.1", 1) is False                                                       # nothing listens on port 1
    targets = Targets(frozenset({("127.0.0.1", 1)}))
    assert check_port(targets, "127.0.0.1", 1)["state"] == "bad"
    assert check_port(targets, "127.0.0.1", 1, connect=lambda h, p: "yes")["state"] == "bad"           # only a real True is ok
