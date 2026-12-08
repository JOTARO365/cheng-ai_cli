"""Which model a department may use, for what, and how much (T-54; docs/DEPARTMENTS.md).

A model catalog says what exists (a new entry is OFF until a person turns it on).  A department's policy lists the models it may use (`allow`),
which of them for which purpose, the order to try when one fails (`fallback`, always inside `allow`), a daily token budget, and what to do when the
budget is gone.  A confidential department can only ever use models that run on this machine.  The department comes from the signed-in session,
never from the text of a question.  Changing a policy is a request that a person approves; every accepted change makes a new version.

Not built here: the usage table in PostgreSQL (the meter is in memory with the same interface), the web page, the real provider calls."""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from types import MappingProxyType
from dataclasses import dataclass, field
from typing import Any, Callable

KINDS = ("local", "external")
ON_EXHAUSTED = ("degrade", "block")
TIERS = ("light", "standard", "strong")
log = logging.getLogger(__name__)
PURPOSES = ("answer", "triage", "draft", "analyze", "propose_action")
ID_MAX = 80


class PolicyError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _id(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > ID_MAX or not all(c.isalnum() or c in "-_.:/" for c in value):
        raise PolicyError("model_id_bad")
    return value


@dataclass(frozen=True)
class Model:
    id: str
    provider: str
    kind: str                      # local | external
    enabled: bool = False          # a new model is off until a person turns it on
    tier: str = "standard"


EXTERNAL_PROVIDERS = frozenset({"anthropic", "openai", "google", "gemini", "azure", "mistral", "cohere", "groq", "openrouter", "bedrock", "vertex", "xai", "deepseek", "together", "perplexity"})


class Catalog:
    def __init__(self, models: dict[str, Model]) -> None:
        self._models = dict(models)

    @classmethod
    def parse(cls, data: object) -> "Catalog":
        rows = data.get("models") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows or len(rows) > 500:
            raise PolicyError("catalog_bad")
        out: dict[str, Model] = {}
        for row in rows:
            if not isinstance(row, dict):
                raise PolicyError("catalog_bad")
            mid = _id(row.get("id"))
            kind, tier = row.get("kind"), row.get("tier", "standard")
            enabled = row.get("enabled", False)
            if mid in out or kind not in KINDS or tier not in TIERS or not isinstance(enabled, bool) or not isinstance(row.get("provider"), str) or not row["provider"]:
                raise PolicyError("catalog_bad")
            if kind == "local" and row["provider"].strip().lower() in EXTERNAL_PROVIDERS:
                raise PolicyError("catalog_bad")                                    # a well-known cloud provider cannot be labelled "local": that label is what lets confidential data through
            out[mid] = Model(mid, row["provider"], kind, enabled, tier)             # `enabled` is False unless the file says True on purpose
        return cls(out)

    def get(self, model_id: object) -> Model | None:
        return self._models.get(model_id) if isinstance(model_id, str) else None


@dataclass(frozen=True)
class Policy:
    dept: str
    data_class: str
    allow: tuple[str, ...]
    purposes: dict[str, tuple[str, ...]] = field(default_factory=dict)
    fallback: tuple[str, ...] = ()
    budget_tokens_per_day: int = 0              # 0 = no budget set
    on_exhausted: str = "degrade"
    tier: str = "light"
    version: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "purposes", MappingProxyType({k: tuple(v) for k, v in dict(self.purposes).items()}))     # cannot be changed after it is approved

    def __hash__(self) -> int:
        return hash(self.digest())

    def digest(self) -> str:
        body = json.dumps({"dept": self.dept, "data_class": self.data_class, "allow": self.allow, "purposes": {k: list(v) for k, v in sorted(self.purposes.items())}, "fallback": self.fallback,
                           "budget": self.budget_tokens_per_day, "on": self.on_exhausted, "tier": self.tier}, sort_keys=True)
        return hashlib.sha256(body.encode("utf-8")).hexdigest()


def parse_policy(dept: str, data_class: str, data: object, catalog: Catalog, *, version: int = 1) -> Policy:
    """Everything that must hold is checked here, when the policy is read or proposed.  Any doubt is an error, never a quiet default."""
    if not isinstance(data, dict) or not isinstance(dept, str) or not dept or data_class not in ("public", "internal", "confidential"):
        raise PolicyError("policy_bad")
    if set(data) - {"allow", "fallback", "purposes", "budget_tokens_per_day", "on_exhausted", "tier"}:
        raise PolicyError("unknown_key")                          # a typo is an error, not a quiet default
    allow = data.get("allow")
    if not isinstance(allow, list) or not allow or len(allow) > 50:
        raise PolicyError("allow_bad")
    allow_t = tuple(_id(m) for m in allow)
    if len(set(allow_t)) != len(allow_t):
        raise PolicyError("allow_twice")
    fb = data.get("fallback", [])
    purposes = data.get("purposes", {})
    if not isinstance(fb, list) or not isinstance(purposes, dict):
        raise PolicyError("policy_bad")
    fb_t = tuple(_id(m) for m in fb)
    purposes_t: dict[str, tuple[str, ...]] = {}
    for purpose, ids in purposes.items():
        if purpose not in PURPOSES or not isinstance(ids, list) or not ids:
            raise PolicyError("purpose_bad")
        purposes_t[purpose] = tuple(_id(m) for m in ids)
    budget, on, tier = data.get("budget_tokens_per_day", 0), data.get("on_exhausted", "degrade"), data.get("tier", "light")
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < 0 or on not in ON_EXHAUSTED or tier not in TIERS:
        raise PolicyError("policy_bad")
    for mid in set(allow_t) | set(fb_t) | {m for ids in purposes_t.values() for m in ids}:
        model = catalog.get(mid)
        if model is None:
            raise PolicyError("unknown_model")                       # an id nobody listed is refused
        if not model.enabled:
            raise PolicyError("model_not_enabled")
        if data_class == "confidential" and model.kind != "local":
            raise PolicyError("confidential_needs_a_local_model")    # also through a fallback or a purpose list
        if TIERS.index(model.tier) > TIERS.index(tier):
            raise PolicyError("model_above_tier")                    # a light department is not given a strong model
    if not set(fb_t) <= set(allow_t) or any(not set(ids) <= set(allow_t) for ids in purposes_t.values()):
        raise PolicyError("outside_allow")
    return Policy(dept, data_class, allow_t, purposes_t, fb_t, budget, on, tier, version)


class UsageMeter:
    """Tokens used per department per day.  In memory here; the PostgreSQL table `fm_llm_usage` is not built."""

    def __init__(self) -> None:
        self._used: dict[tuple[str, str], int] = {}
        self._lock = threading.Lock()

    def add(self, dept: str, day: str, tokens: int) -> int:
        if not isinstance(dept, str) or not isinstance(day, str) or isinstance(tokens, bool) or not isinstance(tokens, int):
            raise PolicyError("usage_bad")
        with self._lock:
            key = (dept, day)
            self._used[key] = self._used.get(key, 0) + max(0, int(tokens))
            return self._used[key]

    def used(self, dept: str, day: str) -> int:
        return self._used.get((dept, day), 0)


@dataclass
class Choice:
    model: str | None
    why: str                       # ok | degraded | blocked


class ProviderRouter:
    def __init__(self, catalog: Catalog, policies: dict[str, Policy], meter: UsageMeter, *, today: Callable[[], str], notify: Callable[[str, str], None] = lambda dept, what: None) -> None:
        self.catalog, self._policies, self.meter, self._today, self._notify = catalog, dict(policies), meter, today, notify
        self._told: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def models_for(self, dept: object) -> list[str]:
        """What the web page may show: only the enabled models this department is allowed."""
        policy = self._policies.get(dept) if isinstance(dept, str) else None
        if policy is None:
            return []
        return [m for m in policy.allow if (model := self.catalog.get(m)) and model.enabled]

    def pick(self, dept: object, purpose: object, *, requested: object = None, failed: frozenset[str] = frozenset()) -> Choice:
        """`dept` must come from the signed-in session.  `requested` is a model id a person asked for: honoured only inside the allowed list."""
        policy = self._policies.get(dept) if isinstance(dept, str) else None
        if policy is None or purpose not in PURPOSES:
            return Choice(None, "blocked")
        if requested is not None:
            model = self.catalog.get(requested)
            listed = policy.purposes.get(purpose, policy.allow)
            if requested not in policy.allow or requested not in listed or model is None or not model.enabled:
                raise PolicyError("model_not_allowed")                # also for an id that exists but is not this department's
        today = self._today()
        if policy.budget_tokens_per_day and self.meter.used(policy.dept, today) >= policy.budget_tokens_per_day:
            with self._lock:
                first = (policy.dept, today) not in self._told
                if first:
                    self._told.add((policy.dept, today))
            if first:
                try:
                    self._notify(policy.dept, "budget_exhausted")       # IT is told once a day
                except Exception:  # noqa: BLE001
                    log.warning("llmpolicy: could not tell IT about %s", policy.dept)
                    with self._lock:
                        self._told.discard((policy.dept, today))        # so the next call tries again
            return Choice(None, "blocked" if policy.on_exhausted == "block" else "degraded")     # no model is called either way
        order = [requested] if requested else list(policy.purposes.get(purpose, policy.allow))
        order += [m for m in policy.fallback if m not in order]
        for mid in order:
            model = self.catalog.get(mid)
            if mid in failed or model is None or not model.enabled or mid not in policy.allow:
                continue
            if policy.data_class == "confidential" and model.kind != "local":
                continue                                                # belt and braces: never an outside model for a confidential department
            return Choice(mid, "ok")
        return Choice(None, "blocked")


class PolicyBook:
    """Versioned policies.  A change is proposed, a person approves it, then it is applied once."""

    def __init__(self, catalog: Catalog, approved: Callable[[str, str], bool]) -> None:
        self.catalog, self._approved = catalog, approved
        self._current: dict[str, Policy] = {}
        self._history: list[Policy] = []
        self._used: set[str] = set()
        self._proposed: dict[str, int] = {}                         # digest -> version it was proposed for: only what passed `propose` (and its tier review) can be applied
        self._lock = threading.Lock()

    def current(self, dept: str) -> Policy | None:
        return self._current.get(dept)

    def history(self, dept: str) -> list[int]:
        return [p.version for p in self._history if p.dept == dept]

    def propose(self, dept: str, data_class: str, data: object, *, tier_review_passed: bool = False) -> tuple[Policy, str]:
        """Validates the proposal.  The approver sees `digest`; approving it approves exactly this text."""
        old = self._current.get(dept)
        policy = parse_policy(dept, data_class, data, self.catalog, version=(old.version + 1) if old else 1)
        if TIERS.index(policy.tier) > TIERS.index(old.tier if old else "light") and tier_review_passed is not True:      # the review result comes from the caller, never from the proposed text
            raise PolicyError("tier_raise_needs_review")               # a light department is not made strong without the review
        self._proposed[policy.digest()] = policy.version
        return policy, policy.digest()

    def apply(self, policy: Policy, approval_id: str) -> Policy:
        with self._lock:
            return self._apply(policy, approval_id)

    def _apply(self, policy: Policy, approval_id: str) -> Policy:
        if self._proposed.get(policy.digest()) != policy.version:
            raise PolicyError("not_proposed")                            # a hand-made policy never went through the checks and the tier review
        if not isinstance(approval_id, str) or not approval_id or approval_id in self._used:
            raise PolicyError("approval_missing_or_used")
        if not self._approved(approval_id, policy.digest()):
            raise PolicyError("not_approved")
        old = self._current.get(policy.dept)
        if old and old.data_class != policy.data_class:
            raise PolicyError("data_class_cannot_change_here")
        fresh = parse_policy(policy.dept, policy.data_class, {"allow": list(policy.allow), "fallback": list(policy.fallback), "purposes": {k: list(v) for k, v in policy.purposes.items()},
                                                              "budget_tokens_per_day": policy.budget_tokens_per_day, "on_exhausted": policy.on_exhausted, "tier": policy.tier}, self.catalog, version=policy.version)
        if fresh.digest() != policy.digest():
            raise PolicyError("policy_changed")                          # checked again now: a model may have been switched off since the proposal
        if (old.version + 1 if old else 1) != policy.version:
            raise PolicyError("version_moved_on")
        self._used.add(approval_id)
        self._current[policy.dept] = policy
        self._history.append(policy)
        return policy
