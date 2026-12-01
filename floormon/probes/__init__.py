"""floormon.probes — Probe interface and implementations.

Public exports:
    Probe        — Protocol (structural typing) for all probe types
    ProbeResult  — Result returned by any probe's check() call
    Status       — OK | WARN | DOWN | UNKNOWN with severity ordering
    SimProbe     — Simulated probe, reads from scenario timelines (for lab/tests)
    RealProbe    — Ping-based probe wrapping collectors.ping.ping_host
"""
from floormon.probes.base import Probe, ProbeResult, Status
from floormon.probes.sim import SimProbe
from floormon.probes.real import RealProbe

__all__ = ["Probe", "ProbeResult", "Status", "SimProbe", "RealProbe"]
