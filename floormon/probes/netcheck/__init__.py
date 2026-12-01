"""floormon/probes/netcheck — LAN anomaly detectors (T-10).

Detectors (all read-only, no write/port-change commands ever issued):
  - SeenTracker      : track last_seen per device; separate never-seen devices
  - LossCalculator   : compute loss% and jitter over a time window vs baseline
  - FlappingCounter  : count transitions; hysteresis prevents brief flaps
  - StormDetector    : detect when many devices fail simultaneously
  - PortEventBuffer  : optional SNMP/syslog port data (MAC flap, broadcast, STP)
  - AnomalyDetector  : orchestrate all above; emit DetectorEvent plain-data objects

Outputs are plain data (DetectorEvent dataclass) that match AF §5.4 event schema
(kind field: loop_suspected | flapping | high_loss | outage).
Wiring to bus/analyzer is at Gate B — this module only produces the data.

THRESHOLDS are PLACEHOLDERS until measured on real data.
They are labelled with # PLACEHOLDER-THRESHOLD comments below.
"""
from floormon.probes.netcheck.seen import SeenTracker
from floormon.probes.netcheck.loss import LossCalculator
from floormon.probes.netcheck.flap import FlappingCounter
from floormon.probes.netcheck.storm import StormDetector
from floormon.probes.netcheck.port_events import PortEventBuffer
from floormon.probes.netcheck.detector import AnomalyDetector, DetectorEvent

__all__ = [
    "SeenTracker",
    "LossCalculator",
    "FlappingCounter",
    "StormDetector",
    "PortEventBuffer",
    "AnomalyDetector",
    "DetectorEvent",
]
