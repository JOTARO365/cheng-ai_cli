"""T-32: Device Audit against a pretend network.  The scope is enforced by code; nothing outside it is touched;
cameras are checked without an account; a kind is a guess and nothing is called safe."""
from __future__ import annotations

import socket
import threading
from datetime import date, datetime, timezone

import pytest

from floormon.audit import Audit, AuditError, ScopeError, load_scope, parse_scope
from floormon.audit.fingerprint import guess, is_randomised
from floormon.audit.findings import firmware_check, version_key
from floormon.audit.sources import RealNetwork, SimDevice, SimNetwork, parse_arp
from floormon.audit.store import AuditStore

TODAY = date(2026, 12, 5)
SCOPE = parse_scope({"allowed": ["192.168.1.0/24"], "approved_by": "owner", "approved_on": "2026-12-01", "per_second": 5}, TODAY)
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)

NET = {
    "192.168.1.10": SimDevice("00:50:56:aa:bb:01", (22, 80), "Apache"),                              # a server, registered
    "192.168.1.20": SimDevice("AA-BB-CC-00-00-02", (554, 80), "IPC web", rtsp=200, firmware="5.3.1"),   # a camera with an open stream
    "192.168.1.21": SimDevice("00-11-22-33-44-55", (554,), "", rtsp=401),                              # a camera that asks for a login
    "192.168.1.30": SimDevice("00-11-22-33-44-66", (23, 80), ""),                                      # telnet, unknown
    "192.168.1.40": SimDevice("02-11-22-33-44-77", (), ""),                                            # made-up MAC
    "10.9.9.9": SimDevice("00-11-22-33-44-88", (80,), ""),                                             # outside the scope
}
REGISTERED = [{"device_id": "srv-1", "ip": "192.168.1.10", "mac": "00-50-56-AA-BB-01"},
              {"device_id": "cam-9", "ip": "192.168.1.99", "mac": ""},                                   # registered, never seen
              {"device_id": "pc-3", "ip": "192.168.1.21", "mac": "AA-AA-AA-AA-AA-AA"}]                   # the address answers with another MAC


def audit(net=None, **kw):
    return Audit(SCOPE, net or SimNetwork(NET), clock=lambda: NOW, sleep=lambda s: None, **kw)


def codes(report, code):
    return [f for f in report["findings"] if f["code"] == code]


# ── the scope ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [
    None, {}, {"allowed": [], "approved_by": "o", "approved_on": "2026-12-01"},
    {"allowed": ["8.8.8.0/24"], "approved_by": "o", "approved_on": "2026-12-01"},                   # a public network
    {"allowed": ["0.0.0.0/0"], "approved_by": "o", "approved_on": "2026-12-01"},
    {"allowed": ["192.168.1.0/24"], "approved_on": "2026-12-01"},                                   # nobody allowed it
    {"allowed": ["192.168.1.0/24"], "approved_by": "o"},
    {"allowed": ["192.168.1.0/24"], "approved_by": "o", "approved_on": "2027-01-01"},                # dated in the future
    {"allowed": ["192.168.1.0/24"], "approved_by": "o", "approved_on": "2026-12-01", "per_second": 500},
    {"allowed": ["10.0.0.0/8"], "approved_by": "o", "approved_on": "2026-12-01"},                    # bigger than the host limit
    {"allowed": ["nonsense"], "approved_by": "o", "approved_on": "2026-12-01"},
])
def test_a_scope_that_is_missing_something_or_too_wide_is_refused(bad):
    with pytest.raises(ScopeError):
        parse_scope(bad, TODAY)


def test_no_file_means_no_run(tmp_path):
    with pytest.raises(ScopeError) as err:
        load_scope(tmp_path / "audit_scope.yaml", TODAY)
    assert err.value.args[0] == "no_scope"
    (tmp_path / "audit_scope.yaml").write_text("allowed: [192.168.1.0/24]\napproved_by: owner\napproved_on: 2026-12-01\n", encoding="utf-8")
    assert load_scope(tmp_path / "audit_scope.yaml", TODAY).contains("192.168.1.5")


def test_only_addresses_inside_the_scope_count_and_none_outside_is_touched():
    net = SimNetwork(NET)
    report = audit(net).run(REGISTERED)
    assert all(ip.startswith("192.168.1.") for _, ip in net.touched)
    assert "10.9.9.9" not in [a["ip"] for a in report["assets"]]
    assert not SCOPE.contains("10.9.9.9") and not SCOPE.contains("nonsense") and not SCOPE.contains(None)
    with pytest.raises(ScopeError):
        SCOPE.require(["192.168.1.5", "192.168.2.5"])


def test_the_rate_is_limited():
    slow = parse_scope({"allowed": ["192.168.1.0/24"], "approved_by": "owner", "approved_on": "2026-12-01", "per_second": 2}, TODAY)
    sleeps = []
    Audit(slow, SimNetwork(NET), clock=lambda: NOW, sleep=sleeps.append).run(REGISTERED)
    assert sleeps == [1.0, 1.0]                                          # five hosts answered, two a second: a wait after the 2nd and 4th


# ── what is found ───────────────────────────────────────────────────────────

def test_unknown_missing_and_moved_devices():
    report = audit().run(REGISTERED)
    unknown = {f["subject"] for f in codes(report, "unknown_device")}
    assert {"192.168.1.20", "192.168.1.30", "192.168.1.40"} <= unknown and "192.168.1.10" not in unknown
    assert [f["device_id"] for f in codes(report, "missing_device")] == ["cam-9"]
    moved = codes(report, "moved_device")
    assert [m["device_id"] for m in moved] == ["pc-3"] and moved[0]["evidence"]["seen_mac"] == "00-11-22-33-44-55"
    assert next(a for a in report["assets"] if a["ip"] == "192.168.1.10")["device_id"] == "srv-1"


def test_telnet_is_high_and_the_worst_level_is_reported():
    report = audit().run(REGISTERED)
    assert [f["subject"] for f in codes(report, "telnet_open")] == ["192.168.1.30"] and codes(report, "telnet_open")[0]["level"] == "high"
    assert report["worst"] == "high"


def test_a_camera_is_checked_without_an_account_and_only_the_answer_status_counts():
    report = audit().run(REGISTERED)
    assert [f["subject"] for f in codes(report, "camera_stream_open")] == ["192.168.1.20"]
    assert not [f for f in report["findings"] if f["subject"] == "192.168.1.21" and f["code"].startswith("camera")]     # 401 = it asks for a login
    silent = SimNetwork({"192.168.1.50": SimDevice("00-11-22-33-44-99", (554,), "camera", rtsp=None)})
    assert codes(audit(silent).run([]), "camera_login_unknown")                                                        # unknown is said, not "fine"


def test_firmware_is_compared_only_with_the_administrators_list_and_nothing_is_called_safe():
    policy = {"": {"bad": ["5.3.1"]}}
    assert firmware_check("", "", "5.3.1", policy)["code"] == "firmware_bad"
    assert firmware_check("Acme", "X1", "5.3.1", {})["code"] == "firmware_not_checked"
    assert firmware_check("Acme", "X1", "5.4.0", {"Acme X1": {"minimum": "5.4.0"}}) is None
    assert firmware_check("Acme", "X1", "5.10.0", {"Acme X1": {"minimum": "5.9.2"}}) is None            # 5.10 is newer than 5.9
    assert firmware_check("Acme", "X1", "5.3.0", {"Acme X1": {"minimum": "5.4.0"}})["code"] == "firmware_bad"
    assert firmware_check("Acme", "X1", "", {}) is None
    assert version_key("5.10") > version_key("5.9")
    report = audit(firmware_policy=policy).run(REGISTERED)
    assert codes(report, "firmware_bad")


def test_a_kind_is_a_guess_with_a_reason_and_a_made_up_mac_has_no_vendor():
    assert guess("00-11-22-33-44-55", [554], "", False).kind == "camera"
    assert guess("00-11-22-33-44-55", [9100], "", False).confidence == "medium"
    assert guess("00-11-22-33-44-55", [80], "HP LaserJet", False).kind == "printer"
    fp = guess("00-00-0C-00-00-01", [22], "", False)
    assert (fp.kind, fp.vendor) == ("switch", "Cisco") and fp.why
    made_up = guess("02-50-56-00-00-01", [80], "", False)
    assert made_up.randomised and made_up.vendor == "" and is_randomised("02-00-00-00-00-00") and not is_randomised("00-00-00-00-00-00")
    assert guess("00-11-22-33-44-55", [], "", False).kind == "unknown"


def test_the_difference_with_the_run_before():
    first = audit().run(REGISTERED)
    assert first["diff"] == {"new": [], "gone": [], "changed": []}                                      # no earlier run: nothing is "new"
    more = dict(NET)
    del more["192.168.1.30"]
    more["192.168.1.60"] = SimDevice("00-11-22-33-44-AA", (80,), "")
    more["192.168.1.10"] = SimDevice("00:50:56:aa:bb:01", (22, 80, 443), "Apache")
    second = audit(SimNetwork(more)).run(REGISTERED, first)
    assert second["diff"]["new"] == ["00-11-22-33-44-AA"] and second["diff"]["gone"] == ["00-11-22-33-44-66"]
    assert second["diff"]["changed"] == ["00-50-56-AA-BB-01"] and codes(second, "ports_changed") and codes(second, "new_on_network")


# ── the files and the real source ───────────────────────────────────────────

def test_the_asset_list_keeps_first_seen_and_survives_a_restart(tmp_path):
    path = tmp_path / "audit.json"
    store = AuditStore(path)
    store.add(audit().run(REGISTERED))
    later = Audit(SCOPE, SimNetwork(NET), clock=lambda: datetime(2026, 12, 6, tzinfo=timezone.utc), sleep=lambda s: None).run(REGISTERED, store.last())
    store.add(later)
    again = AuditStore(path)
    row = next(a for a in again.assets() if a["ip"] == "192.168.1.10")
    assert row["first_seen"].startswith("2026-12-05") and row["last_seen"].startswith("2026-12-06")
    assert len(again.runs()) == 2 and again.last()["at"].startswith("2026-12-06")
    path.write_text("{broken", encoding="utf-8")
    assert AuditStore(path).assets() == []


def test_arp_text_is_read_and_broadcast_and_multicast_are_left_out():
    text = ("Interface: 192.168.1.5 --- 0x4\n  192.168.1.1           aa-bb-cc-dd-ee-ff     dynamic\n"
            "  192.168.1.255         ff-ff-ff-ff-ff-ff     static\n  224.0.0.22            01-00-5e-00-00-16     static\n"
            "? (192.168.1.7) at 11:22:33:44:55:66 [ether] on eth0\n")
    assert parse_arp(text) == {"192.168.1.1": "AA-BB-CC-DD-EE-FF", "192.168.1.7": "11-22-33-44-55-66"}


def test_the_real_port_check_sees_an_open_port_and_a_closed_one_and_the_rtsp_status():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(2)
    port = server.getsockname()[1]

    def serve():
        for _ in range(2):
            conn, _ = server.accept()
            conn.recv(200)
            conn.sendall(b"RTSP/1.0 401 Unauthorized\r\n\r\n")
            conn.close()

    threading.Thread(target=serve, daemon=True).start()
    net = RealNetwork()
    assert net.rtsp("127.0.0.1", port) == 401
    found, banner = net.open_ports("127.0.0.1", [port, 1])
    assert found == [port]
    server.close()
    assert net.rtsp("127.0.0.1", port) is None


def test_the_audit_cannot_be_started_without_a_scope():
    with pytest.raises(AuditError) as err:
        Audit(None, SimNetwork({})).run([])
    assert err.value.code == "no_scope"
