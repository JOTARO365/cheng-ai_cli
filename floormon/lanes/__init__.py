"""floormon/lanes — lane runner for isolated subprocess execution (T-80).

Public API:
    LaneRunner  — submit/result/cancel for lane jobs
    LaneResult  — dataclass returned by result()
    LaneError   — raised when a lane job fails
"""
from floormon.lanes.runner import LaneRunner, LaneResult, LaneError

__all__ = ["LaneRunner", "LaneResult", "LaneError"]
