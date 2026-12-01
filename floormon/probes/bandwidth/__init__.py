"""floormon/probes/bandwidth — Bandwidth monitor (T-11).

Modules:
  counter    : CounterDeltaCalc — bps/util from SNMP counter deltas,
               handling 32/64-bit wrap, counter reset, uneven intervals.
  sustained  : SustainedHighDetector — baseline + hysteresis; 1 incident per
               cause; short burst vs sustained high.
  flow       : FlowSampler — optional top-talkers from simulated flow records
               (sFlow/NetFlow simulation; no packet payloads stored).
  bandwidth  : BandwidthMonitor — orchestrator; produces BandwidthEvent plain
               data for the viewer snapshot (link_util field).

All outputs are plain data (BandwidthEvent). No write commands are ever issued.
Wiring to bus/analyzer is at Gate B.

THRESHOLDS are PLACEHOLDERS until measured on real data.
"""
from floormon.probes.bandwidth.counter import CounterDeltaCalc, PortCounters
from floormon.probes.bandwidth.sustained import SustainedHighDetector
from floormon.probes.bandwidth.flow import FlowSampler, FlowRecord
from floormon.probes.bandwidth.monitor import BandwidthMonitor, BandwidthEvent

__all__ = [
    "CounterDeltaCalc",
    "PortCounters",
    "SustainedHighDetector",
    "FlowSampler",
    "FlowRecord",
    "BandwidthMonitor",
    "BandwidthEvent",
]
