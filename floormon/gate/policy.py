"""policy.yaml, the gate's part: which acts are controlled and which data counts as important.  Written by people;
no model decides it.  Data is labelled by the start of its path or name; the longest start wins."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

CONTROLLED = ("file_upload", "file_download", "rag_export", "bulk_query")
LABELS = ("normal", "sensitive")
PATH_MAX = 200


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class GatePolicy:
    controlled: frozenset[str] = frozenset(CONTROLLED)
    labels: Mapping[str, str] = field(default_factory=dict)
    default_label: str = "normal"

    def label_of(self, resource: str) -> str:
        name = resource.replace("\\", "/").lower()
        best = ""
        for start in self.labels:
            if name.startswith(start) and len(start) > len(best):
                best = start
        return self.labels[best] if best else self.default_label


def parse_policy(data: object) -> GatePolicy:
    if data is None:
        return GatePolicy()
    if not isinstance(data, dict):
        raise PolicyError("policy_not_an_object")
    extra = data.get("controlled", [])
    if not isinstance(extra, list) or not all(isinstance(x, str) and x.replace("_", "").isalnum() for x in extra):
        raise PolicyError("controlled_bad")
    labels: dict[str, str] = {}
    raw = data.get("labels", {})
    if not isinstance(raw, dict):
        raise PolicyError("labels_bad")
    for start, label in raw.items():
        if not isinstance(start, str) or not start or len(start) > PATH_MAX or label not in LABELS:
            raise PolicyError("labels_bad")
        labels[start.replace("\\", "/").lower()] = label
    default = data.get("default_label", "normal")
    if default not in LABELS:
        raise PolicyError("default_label_bad")
    # the four basic acts are always controlled: a policy can add acts, never remove these
    return GatePolicy(frozenset(CONTROLLED) | frozenset(extra), labels, default)
