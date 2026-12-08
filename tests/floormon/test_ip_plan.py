"""T-89 file part: the IP plan and the location map are checked before anything uses them."""
from __future__ import annotations

import pytest

from floormon.devices.registry import PlanError, parse_ip_plan, parse_location_map

GOOD = {"ranges": [{"name": "office", "cidr": "192.168.10.0/24", "dept": "it", "reserved": ["192.168.10.1", "192.168.10.254"]},
                   {"name": "printers", "cidr": "192.168.20.0/26"}]}


def code(call, *a, **k):
    with pytest.raises(PlanError) as err:
        call(*a, **k)
    return err.value.code


def test_a_good_plan_answers_which_range_an_address_belongs_to_and_whether_it_is_reserved():
    plan = parse_ip_plan(GOOD, real_subnets=lambda: ["192.168.0.0/16"])
    assert plan.range_of("192.168.10.77").name == "office" and plan.range_of("192.168.20.5").name == "printers"
    assert plan.range_of("10.0.0.1") is None and plan.range_of("not an ip") is None and plan.range_of(None) is None
    assert plan.is_reserved("192.168.10.1") and not plan.is_reserved("192.168.10.2") and not plan.is_reserved("x")


@pytest.mark.parametrize("change, why", [
    ({"ranges": []}, "ranges_bad"), ({"ranges": "x"}, "ranges_bad"), (None, "ranges_bad"),
    ({"ranges": [{"name": "a", "cidr": "192.168.1.0/24"}, {"name": "a", "cidr": "192.168.2.0/24"}]}, "name_bad_or_twice"),
    ({"ranges": [{"name": "Bad Name", "cidr": "192.168.1.0/24"}]}, "name_bad_or_twice"),
    ({"ranges": [{"name": "a", "cidr": "192.168.1.5/24"}]}, "cidr_bad"),                         # host bits set
    ({"ranges": [{"name": "a", "cidr": "192.168.1.0"}]}, "cidr_bad"),
    ({"ranges": [{"name": "a", "cidr": 5}]}, "cidr_bad"),
    ({"ranges": [{"name": "a", "cidr": "192.168.1.0/24"}, {"name": "b", "cidr": "192.168.1.128/25"}]}, "ranges_overlap"),
    ({"ranges": [{"name": "a", "cidr": "192.168.1.0/24", "reserved": ["192.168.2.1"]}]}, "reserved_outside_range"),
    ({"ranges": [{"name": "a", "cidr": "192.168.1.0/24", "reserved": ["nope"]}]}, "reserved_bad"),
    ({"ranges": [{"name": "a", "cidr": "192.168.1.0/24", "reserved": "192.168.1.1"}]}, "reserved_bad"),
    ({"ranges": ["a"]}, "range_not_an_object"),
])
def test_a_bad_plan_is_refused(change, why):
    assert code(parse_ip_plan, change) == why


def test_every_range_must_lie_inside_a_real_subnet_when_they_are_known():
    assert code(parse_ip_plan, GOOD, real_subnets=lambda: ["192.168.10.0/24"]) == "range_not_in_a_real_subnet"
    assert code(parse_ip_plan, GOOD, real_subnets=lambda: ["garbage"]) == "real_subnets_bad"


def test_the_location_map_needs_real_rooms_no_repeats_and_no_uplink_as_a_place():
    rooms = {"r1", "r2"}
    ok = {"places": [{"key": "sw1:gi0/1", "room": "r1"}, {"key": "ap-3", "room": "r2"}], "uplink_ports": ["sw1:gi0/48"]}
    got = parse_location_map(ok, rooms)
    assert got.places["ap-3"] == "r2" and "sw1:gi0/48" in got.uplinks
    for data, why in (({"places": [{"key": "a", "room": "r9"}]}, "room_not_on_the_floor_plan"),
                      ({"places": [{"key": "a", "room": "r1"}, {"key": "a", "room": "r2"}]}, "key_twice"),
                      ({"places": [{"key": "sw1:gi0/48", "room": "r1"}], "trunk_ports": ["sw1:gi0/48"]}, "uplink_used_as_a_place"),
                      ({"places": [{"key": "bad key", "room": "r1"}]}, "place_bad"), ({"places": []}, "places_bad"), ("x", "location_map_bad"),
                      ({"places": [{"key": "a", "room": "r1"}], "uplink_ports": "x"}, "uplinks_bad")):
        assert code(parse_location_map, data, rooms) == why


def test_defects_found_by_the_checker_stay_fixed():                                                   # second check
    plan = parse_ip_plan({"ranges": [{"name": "a", "cidr": "10.0.0.0/24", "reserved": ["10.0.0.1"]}]})
    assert plan.is_reserved("::ffff:10.0.0.1") and plan.range_of("::ffff:10.0.0.9").name == "a" and plan.range_of(167772161) is None
    assert code(parse_ip_plan, {"ranges": [{"name": "a", "cidr": "10.0.0.0/24"}, {"name": "b", "cidr": "::ffff:10.0.0.0/120"}]}) == "ranges_overlap"
    for reserved in (["10.0.0.0"], ["10.0.0.255"]):
        assert code(parse_ip_plan, {"ranges": [{"name": "a", "cidr": "10.0.0.0/24", "reserved": reserved}]}) == "reserved_is_network_or_broadcast"
    assert code(parse_ip_plan, {"ranges": [{"name": "a", "cidr": "10.0.0.0/24", "reserved": [167772161]}]}) == "reserved_bad"
    assert code(parse_ip_plan, {"ranges": [{"name": "a", "cidr": "0.0.0.0/0"}]}) == "range_too_wide"
    assert code(parse_ip_plan, {"ranges": [{"name": "a", "cidr": "10.0.0.0/255.255.255.0"}]}) == "cidr_bad"
    assert code(parse_ip_plan, {"ranges": [{"name": "a", "cidr": "10.0.0.0/24"}]}, real_subnets=lambda: None) == "real_subnets_bad"
    assert code(parse_location_map, {"places": [{"key": "Gi1/0/1", "room": "r1"}, {"key": "gi1/0/1", "room": "r1"}]}, {"r1"}) == "key_twice"
    assert code(parse_location_map, {"places": [{"key": "gi1/0/1", "room": "r1"}], "uplink_ports": ["Gi1/0/1"]}, {"r1"}) == "uplink_used_as_a_place"
