"""ARP asks only what the scan list allows (T-90, A-76).  No network is touched: the system calls are replaced."""
import ipaddress

import pytest

from floormon.probes import arp, lan_scan, scan_allowlist

IP = ipaddress.IPv4Address


@pytest.fixture
def listed(tmp_path, monkeypatch):
    path = tmp_path / "scan_allowlist.yaml"
    monkeypatch.setattr(scan_allowlist, "PATH", path)

    def write(text):
        path.write_text(text, encoding="utf-8")
        return path
    return write


def test_no_file_limits_nothing(listed):
    assert scan_allowlist.targets() is None and scan_allowlist.allowed(IP("10.0.0.1"))


def test_only_what_is_listed(listed):
    listed("targets:\n  - 192.168.1.0/25\n  - 192.168.1.128/25\n  - 192.168.5.20\n")
    assert scan_allowlist.allowed(IP("192.168.1.7")) and scan_allowlist.allowed(IP("192.168.5.20"))
    assert not scan_allowlist.allowed(IP("192.168.5.21"))
    assert scan_allowlist.covers(ipaddress.IPv4Network("192.168.1.0/24"))
    assert not scan_allowlist.covers(ipaddress.IPv4Network("192.168.5.0/24"))


@pytest.mark.parametrize("text", ["", "targets: 192.168.1.0/24", "targets:\n  - 192.168.1.5/24", "targets:\n  - lan", "- 192.168.1.0/24", "targets: [", "targets:\n  - 5"])
def test_a_file_that_cannot_be_understood_allows_nothing(listed, text):
    listed(text)
    assert scan_allowlist.targets() == [] and not scan_allowlist.allowed(IP("192.168.1.5"))


def test_an_address_outside_the_list_is_never_asked(listed, monkeypatch):
    listed("targets:\n  - 192.168.1.0/24\n")
    asked = []
    monkeypatch.setattr(arp, "_direct_interface", lambda address: asked.append(str(address)) or 1)
    monkeypatch.setattr(arp.sys, "platform", "win32")
    assert arp.resolve_mac(IP("10.0.0.9"), 1) is None
    assert arp.arp_alive("10.0.0.9") is None and arp.arp_owner("10.0.0.9") == ""        # "cannot tell", not "gone"
    assert asked == [] or asked == ["10.0.0.9"]                                          # arp_owner may look up the route; it sends nothing


def test_a_search_of_a_segment_needs_the_whole_segment_listed(listed):
    listed("targets:\n  - 192.168.1.0/28\n")
    here = lan_scan.plan_network(IP("192.168.1.2"), IP("255.255.255.0"), None, 1)
    sent = []
    with pytest.raises(lan_scan.LanScanError):
        lan_scan.scan_lan(local=lambda: here, resolve=lambda host, interface: sent.append(host), name_of=str)
    assert sent == []
