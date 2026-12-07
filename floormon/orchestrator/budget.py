"""Limits per run, so a loop or a runaway model cannot go on.  The numbers are placeholders until T-38 measures real calls; running out
stops the run and says why, it never carries on quietly."""
from __future__ import annotations

from dataclasses import dataclass


class BudgetExceeded(Exception):
    def __init__(self, which: str) -> None:
        super().__init__(which)
        self.which = which


@dataclass(frozen=True)
class Budget:
    max_steps: int = 8
    max_model_calls: int = 3
    max_tokens: int = 8000
    max_seconds: float = 300.0

    def check(self, *, steps: int, calls: int, tokens: int, seconds: float) -> None:
        for name, used, cap in (("steps", steps, self.max_steps), ("model_calls", calls, self.max_model_calls), ("tokens", tokens, self.max_tokens), ("seconds", seconds, self.max_seconds)):
            if used >= cap:
                raise BudgetExceeded(name)
