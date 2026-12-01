"""floormon — CHENG Floor Monitor core package.

This package owns the shared types and sub-packages:
  floormon.probes  — Probe interface, SimProbe, RealProbe
  floormon.lab     — Scenario runner and lab CLI
  floormon.store   — PostgreSQL status store (T-02)

Public re-exports from probes.base so callers can do:
    from floormon import Status, ProbeResult, Probe
"""
from floormon.probes.base import Probe, ProbeResult, Status

__all__ = ["Probe", "ProbeResult", "Status"]
