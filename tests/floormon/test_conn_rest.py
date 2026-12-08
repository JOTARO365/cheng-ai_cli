"""T-58: the SSRF guard blocks internal and metadata addresses in every form, enforces allowlist, size and redirects, and checks each redirect."""
from __future__ import annotations

import pytest

from floormon.connectors.rest.guard import Blocked, Policy, check_url, fetch, host_allowed, is_public

P = Policy(allow_hosts=frozenset({"api.example.com", "hooks.example.org"}))


def dns(table):
    return lambda host: table[host]


def code(*a, **k):
    with pytest.raises(Blocked) as err:
        check_url(*a, **k)
    return err.value.code


@pytest.mark.parametrize("ip,public", [("8.8.8.8", True), ("2606:4700:4700::1111", True), ("127.0.0.1", False), ("10.1.2.3", False), ("172.16.0.5", False), ("192.168.1.1", False),
    ("169.254.169.254", False), ("0.0.0.0", False), ("100.64.0.1", False), ("224.0.0.1", False), ("::1", False), ("fe80::1", False), ("fd00::1", False),
    ("::ffff:127.0.0.1", False), ("::ffff:169.254.169.254", False), ("::ffff:8.8.8.8", False)  # a mapped form is refused whole, even when the inner address is public: no reason to take the risk
    , ("2002:7f00:1::", False), ("2002:a9fe:a9fe::", False), ("::127.0.0.1", False), ("fd00:ec2::254", False)])
def test_which_addresses_count_as_public(ip, public):
    import ipaddress
    assert is_public(ipaddress.ip_address(ip)) is public


def test_a_good_request_gets_the_checked_address_to_connect_to():
    assert check_url("https://api.example.com/v1/x?a=1", P, dns({"api.example.com": ["93.184.216.34"]})) == ("https://api.example.com/v1/x?a=1", "93.184.216.34")
    assert check_url("https://eu.hooks.example.org/x", P, dns({"eu.hooks.example.org": ["8.8.4.4"]}))[1] == "8.8.4.4"


@pytest.mark.parametrize("url,why", [
    ("http://api.example.com/", "http_not_allowed"), ("ftp://api.example.com/", "bad_url"), ("file:///etc/passwd", "bad_url"), ("https://u:p@api.example.com/", "bad_url"),
    ("https://api.example.com:8443/", "port_not_allowed"), ("https://evil.com/", "host_not_allowed"), ("https://api.example.com.evil.com/", "host_not_allowed"),
    ("https://notapi.example.com.attacker.io/", "host_not_allowed"), ("https://xapi.example.com/", "host_not_allowed"), ("https://127.0.0.1/", "host_not_allowed"),
    ("https://api.example.com/\r\nX: y", "bad_url"), ("https://api.example.com\\@evil.com/", "bad_url"), ("", "bad_url"), (None, "bad_url"), ("https:///x", "bad_url")])
def test_urls_that_may_not_go_out(url, why):
    assert code(url, P, dns({"api.example.com": ["93.184.216.34"]})) == why


def test_an_allowed_name_that_resolves_to_an_internal_address_is_blocked_even_among_good_answers():
    for answers in (["127.0.0.1"], ["169.254.169.254"], ["10.0.0.7"], ["8.8.8.8", "192.168.0.9"], ["::ffff:10.0.0.1"], ["not-an-ip"], []):
        assert code("https://api.example.com/", P, dns({"api.example.com": answers})) in ("address_not_public", "cannot_resolve")


def test_an_ip_literal_is_only_allowed_if_the_allowlist_names_it_and_it_is_public():
    p = Policy(allow_hosts=frozenset({"8.8.8.8", "127.0.0.1"}))
    assert check_url("https://8.8.8.8/", p)[1] == "8.8.8.8"
    assert code("https://127.0.0.1/", p) == "address_not_public"                       # on the allowlist, still internal


def test_http_only_for_a_host_the_config_names():
    p = Policy(allow_hosts=frozenset({"api.example.com"}), allow_http_hosts=frozenset({"api.example.com"}))
    assert check_url("http://api.example.com/x", p, dns({"api.example.com": ["8.8.8.8"]}))[1] == "8.8.8.8"
    assert host_allowed("A.Example.com.", frozenset({"example.com"}))


def make_send(script):
    calls = []

    def send(url, ip, timeout):
        calls.append((url, ip, timeout))
        return script[len(calls) - 1]
    return send, calls


def test_a_redirect_to_an_internal_address_or_host_is_blocked_on_the_hop():
    table = {"api.example.com": ["8.8.8.8"], "hooks.example.org": ["8.8.4.4"]}
    send, calls = make_send([(302, {"Location": "https://hooks.example.org/ok"}, b""), (200, {}, b"fine")])
    assert fetch("https://api.example.com/", P, send, dns(table)) == (200, b"fine") and [c[1] for c in calls] == ["8.8.8.8", "8.8.4.4"]
    for target in ("http://169.254.169.254/latest/meta-data", "https://evil.com/", "https://127.0.0.1/", "//evil.com/x"):
        send, calls = make_send([(301, {"location": target}, b"")])
        with pytest.raises(Blocked):
            fetch("https://api.example.com/", P, send, dns(table))
        assert len(calls) == 1                                                       # the second request was never made


def test_too_many_redirects_too_big_and_a_redirect_with_no_target():
    table = {"api.example.com": ["8.8.8.8"]}
    send, _ = make_send([(302, {"Location": "https://api.example.com/n"}, b"")] * 10)
    with pytest.raises(Blocked) as e:
        fetch("https://api.example.com/", P, send, dns(table))
    assert e.value.code == "too_many_redirects"
    send, _ = make_send([(200, {}, b"x" * (P.max_bytes + 1))])
    with pytest.raises(Blocked) as e:
        fetch("https://api.example.com/", P, send, dns(table))
    assert e.value.code == "too_big"
    send, _ = make_send([(302, {}, b"")])
    with pytest.raises(Blocked) as e:
        fetch("https://api.example.com/", P, send, dns(table))
    assert e.value.code == "bad_redirect"


def test_the_timeout_of_the_policy_is_what_the_sender_gets():
    send, calls = make_send([(200, {}, b"")])
    fetch("https://api.example.com/", Policy(allow_hosts=frozenset({"api.example.com"}), timeout_s=2.5), send, dns({"api.example.com": ["8.8.8.8"]}))
    assert calls[0][2] == 2.5
