"""T-12: zones decided from the real peer address, never from a header the client wrote; detectors in Sim mode."""
from __future__ import annotations

import json

import pytest

from floormon.zones import SessionZone, ZoneError, client_address, client_zone, parse_zones, load_zones
from floormon.zones import detect, envcheck
from floormon.zones.model import check_devices

ZONES = parse_zones([
    {"id": "office", "trust": "trusted", "cidrs": ["192.168.10.0/24", "10.0.0.0/8"], "vlan": 10},
    {"id": "server", "trust": "trusted", "cidrs": ["192.168.20.0/24", "fd00::/8"]},
    {"id": "guest", "trust": "untrusted", "cidrs": ["192.168.50.0/24"], "ssid": "Guest"},
    {"id": "dmz-host", "trust": "untrusted", "cidrs": ["10.9.9.0/24"]},          # narrower than office's 10/8
])


def test_the_zone_comes_from_the_address_and_the_narrowest_network_wins():
    assert ZONES.zone_of("192.168.10.7").id == "office"
    assert ZONES.zone_of("10.1.2.3").id == "office"
    assert ZONES.zone_of("10.9.9.4").id == "dmz-host" and not ZONES.zone_of("10.9.9.4").trusted
    assert ZONES.zone_of("192.168.50.2").id == "guest"
    assert ZONES.zone_of("fd00::5").id == "server"


def test_anything_unknown_is_untrusted_and_odd_forms_do_not_slip_through():
    for odd in ("8.8.8.8", "", None, 12, "not an ip", "192.168.10.256", "192.168.10", "::ffff:8.8.8.8", "fe80::1"):
        assert not ZONES.zone_of(odd).trusted, odd
    assert ZONES.zone_of("::ffff:192.168.50.9").id == "guest"                      # an IPv4 in IPv6 clothes is the IPv4
    assert ZONES.zone_of("192.168.50.9%eth0").id == "guest"                       # a scope id is cut
    assert not parse_zones([]).zone_of("192.168.10.7").trusted                    # no zones at all: everything untrusted


def test_two_zones_on_the_same_network_the_untrusted_one_decides():
    zones = parse_zones([{"id": "a", "trust": "trusted", "cidrs": ["10.5.0.0/16"]}, {"id": "b", "trust": "untrusted", "cidrs": ["10.5.0.0/16"]}])
    assert zones.zone_of("10.5.1.1").id == "b"


@pytest.mark.parametrize("bad", [
    [{"id": "x", "cidrs": []}],                                   # no trust given
    [{"id": "x", "trust": "maybe"}],
    [{"id": "x", "trust": "trusted", "cidrs": ["300.1.1.0/24"]}],
    [{"id": "x", "trust": "trusted", "cidrs": [5]}],
    [{"id": "X!", "trust": "trusted"}],
    [{"id": "unknown", "trust": "trusted"}],
    [{"id": "a", "trust": "trusted"}, {"id": "a", "trust": "trusted"}],
    [{"id": "x", "trust": "trusted", "vlan": 5000}],
    [{"id": "x", "trust": "trusted", "vlan": True}],
    [{"id": "x", "trust": "trusted", "ssid": "a" * 40}],
    ["nope"], "nope",
])
def test_a_bad_zone_file_is_refused(bad):
    with pytest.raises(ZoneError):
        parse_zones(bad)


def test_the_zone_file_loads_from_yaml_and_json_and_a_missing_file_means_all_untrusted(tmp_path):
    (tmp_path / "zones.yaml").write_text("zones:\n  - id: office\n    trust: trusted\n    cidrs: [192.168.1.0/24]\n", encoding="utf-8")
    (tmp_path / "zones.json").write_text(json.dumps([{"id": "office", "trust": "trusted", "cidrs": ["192.168.1.0/24"]}]), encoding="utf-8")
    assert load_zones(tmp_path / "zones.yaml").zone_of("192.168.1.5").trusted
    assert load_zones(tmp_path / "zones.json").zone_of("192.168.1.5").trusted
    assert not load_zones(tmp_path / "nothing.yaml").zone_of("192.168.1.5").trusted


# ── headers are not believed ────────────────────────────────────────────────

def test_a_header_from_a_client_that_is_not_a_listed_proxy_is_ignored():
    got = client_zone(ZONES, "192.168.50.2", {"X-Forwarded-For": "192.168.10.7"})
    assert got.address == "192.168.50.2" and got.zone.id == "guest" and not got.via_proxy
    for header in ("x-real-ip", "forwarded", "cf-connecting-ip"):
        assert client_zone(ZONES, "192.168.50.2", {header: "192.168.10.7"}).zone.id == "guest"


def test_a_listed_proxy_may_say_who_called_and_only_its_own_end_of_the_chain_counts():
    proxies = ["192.168.20.5"]
    ok = client_zone(ZONES, "192.168.20.5", {"X-Forwarded-For": "192.168.50.2"}, proxies)
    assert ok.zone.id == "guest" and ok.via_proxy
    spoof = client_zone(ZONES, "192.168.20.5", {"x-forwarded-for": "192.168.10.7, 192.168.50.2"}, proxies)
    assert spoof.address == "192.168.50.2" and spoof.zone.id == "guest"           # the client wrote the left part
    chain = client_zone(ZONES, "192.168.20.5", {"x-forwarded-for": "192.168.50.2, 192.168.20.5"}, proxies)
    assert chain.address == "192.168.50.2"                                        # our own hops are skipped
    assert client_address("192.168.20.5", {}, proxies) == ("192.168.20.5", True)  # no header: the proxy itself


def test_a_garbled_header_from_a_proxy_gives_untrusted_not_a_guess():
    for value in ("garbage", "192.168.10.7, garbage", ""):
        got = client_zone(ZONES, "192.168.20.5", {"x-forwarded-for": value}, ["192.168.20.5"])
        if value == "":
            assert got.address == "192.168.20.5"
        else:
            assert got.address == "" and not got.zone.trusted


def test_an_unreadable_peer_is_untrusted():
    assert not client_zone(ZONES, None, {"x-forwarded-for": "192.168.10.7"}, ["192.168.20.5"]).zone.trusted
    assert not client_zone(ZONES, "testclient").zone.trusted


# ── the session ─────────────────────────────────────────────────────────────

def test_the_zone_is_bound_at_hello_and_a_worse_zone_takes_the_rights_away_for_good():
    events = []
    session = SessionZone(ZONES, audit=lambda event, **f: events.append((event, f)))
    assert session.hello("192.168.10.7", wants_privilege=True).id == "office" and session.privileged
    session.seen("192.168.10.7")
    assert session.privileged and not events
    assert session.seen("192.168.50.2").id == "guest"
    assert not session.privileged and session.demoted and events[0][0] == "zone_worse"
    session.seen("192.168.10.7")                                                  # back inside: the rights do not come back
    assert not session.privileged


def test_an_untrusted_session_cannot_hold_rights_even_if_it_asks():
    session = SessionZone(ZONES)
    session.hello("192.168.50.2", {"x-forwarded-for": "192.168.10.7"}, wants_privilege=True)
    assert not session.privileged and session.zone.id == "guest"


def test_a_trusted_session_whose_address_becomes_unreadable_is_demoted():
    session = SessionZone(ZONES)
    session.hello("192.168.10.7", wants_privilege=True)
    session.seen(None)
    assert not session.privileged and not session.zone.trusted


# ── detectors ───────────────────────────────────────────────────────────────

def test_an_internal_account_signing_in_from_an_untrusted_address_is_found_once():
    events = [{"outcome": "success", "account": "Somchai", "address": "192.168.50.2", "ts": 1},
              {"outcome": "success", "account": "somchai", "address": "192.168.50.2", "ts": 2},
              {"outcome": "failed", "account": "somchai", "address": "192.168.50.3"},
              {"outcome": "success", "account": "somchai", "address": "192.168.10.7"},
              {"outcome": "success", "account": "visitor", "address": "192.168.50.9"},
              "junk", {"outcome": "success"}]
    found = detect.internal_account_from_untrusted(events, ZONES, ["somchai"])
    assert len(found) == 1 and found[0]["count"] == 2 and found[0]["kind"] == "external_access"
    assert found[0]["evidence"]["zone"] == "guest"


def test_log_text_is_cleaned_before_it_reaches_a_finding():
    nasty = "192.168.50.2<script>"
    found = detect.internal_account_from_untrusted([{"outcome": "success", "account": "somchai", "address": nasty}], ZONES, ["somchai"])
    assert found == [] or "<" not in found[0]["summary"]


def test_untrusted_to_trusted_traffic_that_went_through_is_a_breach_unless_a_rule_allows_it():
    flows = [{"src": "192.168.50.2", "dst": "192.168.20.5", "port": 445, "action": "allow"},
             {"src": "192.168.50.2", "dst": "192.168.20.5", "port": 445, "action": "allow"},
             {"src": "192.168.50.2", "dst": "192.168.20.5", "port": 53, "action": "allow"},      # allowed by rule
             {"src": "192.168.50.2", "dst": "192.168.20.5", "port": 3389, "action": "deny"},     # blocked: the system worked
             {"src": "192.168.10.7", "dst": "192.168.20.5", "port": 445, "action": "allow"},     # trusted to trusted
             {"src": "192.168.10.7", "dst": "8.8.8.8", "port": 443, "action": "allow"},
             {"src": "8.8.8.8", "dst": "192.168.20.5", "port": 22, "action": "allow"}]            # unknown is untrusted
    found = detect.zone_breach(flows, [{"to_zone": "server", "ports": [53]}], ZONES)
    assert sorted(f["evidence"]["port"] for f in found) == [22, 445] and all(f["kind"] == "zone_breach" for f in found)


def test_the_segmentation_probe_tries_only_listed_inside_targets_and_a_connection_is_the_finding():
    net = detect.SimNetwork(holes=[("192.168.20.5", 445)])
    targets = [{"host": "192.168.20.5", "port": 445}, {"host": "192.168.20.5", "port": 22},
               {"host": "192.168.20.9", "port": 80},            # not on the list
               {"host": "8.8.8.8", "port": 53},                 # not inside
               {"host": "192.168.20.5", "port": "x"}]
    allow = [{"host": "192.168.20.5", "port": 445}, {"host": "192.168.20.5", "port": 22}, {"host": "8.8.8.8", "port": 53}]
    out = detect.segmentation_probe(targets, allow, ZONES, net.connect, "guest")
    assert out["tried"] == 2 and out["skipped"] == 3 and len(out["findings"]) == 1
    assert net.calls == [("192.168.20.5", 445), ("192.168.20.5", 22)]
    clean = detect.segmentation_probe(targets, allow, ZONES, detect.SimNetwork().connect, "guest")
    assert clean["findings"] == []


def test_the_probe_machine_must_be_in_an_untrusted_zone():
    net = detect.SimNetwork()
    for zone in ("office", "nowhere"):
        out = detect.segmentation_probe([{"host": "192.168.20.5", "port": 445}], [{"host": "192.168.20.5", "port": 445}], ZONES, net.connect, zone)
        assert out["tried"] == 0 and net.calls == []


# ── floor.json and the environment gate ─────────────────────────────────────

def test_a_device_zone_must_name_a_listed_zone_and_the_field_stays_optional():
    floor = {"devices": [{"id": "a"}, {"id": "b", "zone": "guest"}, {"id": "c", "zone": "moon"}, {"id": "d", "zone": 5}, {"id": "e", "zone": "unknown"}]}
    assert check_devices(floor, ZONES) == ["devices[2]: zone is not a listed zone", "devices[3]: zone is not a listed zone"]
    assert check_devices({}, ZONES) == []


def test_the_zone_feature_stays_off_until_the_local_and_the_lan_tests_both_pass(tmp_path):
    path = tmp_path / "zone_env.json"
    assert not envcheck.zones_enabled(path)
    local = envcheck.local_test()
    assert local["ok"]
    assert not envcheck.record(path, [local])["passed"] and not envcheck.zones_enabled(path)
    behind_nat = envcheck.lan_result("192.168.10.7", "172.20.0.1")                # the WSL NAT case: the host is seen
    assert not behind_nat["ok"] and not envcheck.record(path, [local, behind_nat])["passed"]
    loopback_only = envcheck.lan_result("127.0.0.1", "127.0.0.1")                 # not a test from another computer
    assert not loopback_only["ok"]
    good = envcheck.lan_result("192.168.10.7", "192.168.10.7")
    assert envcheck.record(path, [local, good])["passed"] and envcheck.zones_enabled(path)
    path.write_text("{broken", encoding="utf-8")
    assert not envcheck.zones_enabled(path)
