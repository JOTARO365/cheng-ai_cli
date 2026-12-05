"""T-93: where a device is, from a switch's MAC table, an access point or a subnet, tested on a pretend network (no real switch read)."""
from __future__ import annotations

import pytest

from floormon.devices.sources import Learner, Locator, MapError, parse_map, load_map
from floormon.devices.sources.learn import recheck
from floormon.devices.sources.readers import SimNetwork, SimSwitch, parse_dhcp_leases, parse_fdb

MAP = parse_map({"ports": {"sw1/12": "room-b", "sw1/13": "room-c", "sw2/3": "room-a"}, "uplinks": ["sw1/24", "sw2/24"], "aps": {"ap-2": "room-d"},
                 "subnets": {"192.168.20.0/24": "room-e", "192.168.20.128/25": "room-f"}})
A, B, C, D = "00-11-22-33-44-01", "00-11-22-33-44-02", "00-11-22-33-44-03", "00-11-22-33-44-04"


def net():
    return SimNetwork([SimSwitch("sw1", [(A, "12"), (B, "24"), (C, "13"), (C, "24")]), SimSwitch("sw2", [(B, "3"), (A, "24")]), SimSwitch("sw3", [(D, "1")], managed=False)],
                      ap_clients={"ap-2": [D.lower()]}, arp={"192.168.20.9": A})


def test_a_machine_on_a_mapped_access_port_is_placed_with_high_confidence():
    n = net()
    got = Locator(MAP).place(A, n.fdb(), n.ap())
    assert got == {"location_id": "room-b", "source": "device", "confidence": "high", "why": "port sw1/12"}


def test_a_machine_seen_on_an_uplink_too_is_still_placed_by_its_own_access_port_but_only_on_an_uplink_is_not_placed():
    n = net()
    loc = Locator(MAP)
    assert loc.place(C, n.fdb(), n.ap())["location_id"] == "room-c"                    # sw1/13 plus the trunk sw1/24 that sees everything
    only_trunk = [(A, "sw1/24")]
    assert loc.place(A, only_trunk, {})["location_id"] == "" and loc.place(A, only_trunk, {})["source"] == "unknown"


def test_the_same_mac_on_two_access_ports_is_not_placed_and_an_unmapped_port_is_not_guessed():
    loc = Locator(MAP)
    twice = [(A, "sw1/12"), (A, "sw1/13")]
    got = loc.place(A, twice, {})
    assert got["location_id"] == "" and "more than one" in got["why"]
    unmapped = loc.place(A, [(A, "sw1/9")], {})
    assert unmapped["location_id"] == "" and "not in the map" in unmapped["why"]


def test_an_access_point_places_with_medium_confidence_and_an_unmanaged_switch_gives_nothing_at_level_3():
    n = net()
    loc = Locator(MAP)
    assert loc.place(D, n.fdb(), n.ap()) == {"location_id": "room-d", "source": "device", "confidence": "medium", "why": "access point ap-2"}
    assert D not in {m for m, _ in n.fdb()}                                              # sw3 is not managed: its table is not read


def test_the_subnet_is_the_weakest_and_the_narrowest_network_wins():
    loc = Locator(MAP)
    assert loc.place("00-AA-00-00-00-01", [], {}, "192.168.20.9") == {"location_id": "room-e", "source": "device", "confidence": "low", "why": "subnet"}
    assert loc.place("00-AA-00-00-00-01", [], {}, "192.168.20.200")["location_id"] == "room-f"
    assert loc.place("00-AA-00-00-00-01", [], {}, "10.1.1.1")["source"] == "unknown"
    assert loc.place("00-AA-00-00-00-01", [], {}, "garbage")["source"] == "unknown"


def test_level_1_uses_only_the_subnet_and_level_2_adds_access_points():
    n = net()
    assert Locator(MAP, level=1).place(A, n.fdb(), n.ap(), "192.168.20.9")["confidence"] == "low"
    assert Locator(MAP, level=1).place(D, n.fdb(), n.ap())["source"] == "unknown"
    assert Locator(MAP, level=2).place(D, n.fdb(), n.ap())["confidence"] == "medium"
    assert Locator(MAP, level=2).place(A, n.fdb(), n.ap())["source"] == "unknown"       # ports are level 3


def test_place_all_answers_for_every_device():
    n = net()
    out = Locator(MAP).place_all({"pc-1": A, "pc-2": D, "pc-3": "00-FF-00-00-00-00"}, n.fdb(), n.ap())
    assert [out[k]["location_id"] for k in ("pc-1", "pc-2", "pc-3")] == ["room-b", "room-d", ""]


@pytest.mark.parametrize("bad", [
    5, {"ports": []}, {"ports": {"sw 1": "r"}}, {"ports": {"sw1/1": "../r"}}, {"uplinks": "x"}, {"uplinks": ["a b"]},
    {"ports": {"sw1/1": "r"}, "uplinks": ["sw1/1"]}, {"subnets": {"nope": "r"}}, {"subnets": []}, {"aps": {"ap": 5}},
])
def test_a_bad_map_is_refused(bad):
    with pytest.raises(MapError):
        parse_map(bad)


def test_the_map_loads_from_a_file_and_a_missing_file_is_an_empty_map(tmp_path):
    (tmp_path / "location_map.yaml").write_text("ports:\n  sw1/1: room-a\nuplinks: [sw1/24]\n", encoding="utf-8")
    assert load_map(tmp_path / "location_map.yaml").ports == {"sw1/1": "room-a"}
    assert load_map(tmp_path / "nothing.yaml").ports == {}


def test_the_switch_table_walk_is_read_with_port_names_and_both_table_kinds():
    walk = ("iso.3.6.1.2.1.17.4.3.1.2.0.17.34.51.68.1 = INTEGER: 12\n.1.3.6.1.2.1.17.7.1.2.2.1.2.10.0.17.34.51.68.2 = INTEGER: 7\n"
            "iso.3.6.1.2.1.17.4.3.1.2.0.17.34.51.68.999 = INTEGER: 3\n")
    names = 'iso.3.6.1.2.1.31.1.1.1.1.12 = STRING: "Gi0/12"\n'
    assert parse_fdb(walk, names, "sw1") == [("00-11-22-33-44-01", "sw1/Gi0/12"), ("00-11-22-33-44-02", "sw1/7")]
    assert parse_fdb("garbage", "", "sw1") == []


def test_dhcp_leases_are_read_and_the_host_name_is_cleaned():
    text = "1733400000 aa:bb:cc:00:00:01 192.168.1.50 laptop-<x> 01:aa\n1733400001 aa:bb:cc:00:00:02 192.168.1.51 * *\nbroken line\n"
    got = parse_dhcp_leases(text)
    assert got[0] == {"mac": "AA-BB-CC-00-00-01", "ip": "192.168.1.50", "host": "laptop-x"} and len(got) == 2


# ── learning and the re-check ───────────────────────────────────────────────

def test_learning_shows_only_what_appeared_after_the_start_and_never_writes_by_itself():
    learner = Learner(MAP)
    before = [(A, "sw1/12")]
    learner.start(before)
    now = before + [("00-11-22-33-44-77", "sw1/9"), ("00-11-22-33-44-78", "sw1/24")]
    seen = learner.appeared(now, {"00-11-22-33-44-77"})
    assert seen == [{"mac": "00-11-22-33-44-77", "port": "sw1/9", "known_machine": True, "in_map": False, "is_uplink": False}]
    assert MAP.ports.get("sw1/9") is None
    proposal = learner.propose("sw1/9", "room-g")
    assert proposal["ports"]["sw1/9"] == "room-g" and "sw1/9" not in MAP.ports


def test_only_an_it_admin_applies_a_learned_port_and_an_uplink_cannot_become_a_room():
    learner = Learner(MAP)
    with pytest.raises(PermissionError):
        learner.apply("sw1/9", "room-g", role="it_staff")
    with pytest.raises(MapError):
        learner.propose("sw1/24", "room-g")
    done = learner.apply("sw1/9", "room-g", role="it_admin")
    assert done.ports["sw1/9"] == "room-g" and Locator(done).place(A, [(A, "sw1/9")], {})["location_id"] == "room-g"


def test_the_recheck_finds_a_port_that_disagrees_with_a_machine_of_known_place_and_skips_trunks():
    ports = [(A, "sw1/12"), (C, "sw1/13"), (B, "sw1/24"), (D, "sw1/99")]
    expected = {A: ("pc-1", "room-b"), C: ("pc-3", "room-b"), B: ("pc-2", "room-a"), D: ("pc-4", "room-z")}
    out = recheck(MAP, ports, expected)
    assert out == [{"code": "map_suspect", "device_id": "pc-3", "port": "sw1/13", "map_says": "room-c", "expected": "room-b"}]
