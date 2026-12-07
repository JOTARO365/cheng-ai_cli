from __future__ import annotations

import enum


class State(str, enum.Enum):
    NEW = "new"
    TRIAGED = "triaged"                    # the model's answer is checked and kept
    PROPOSED = "proposed"                  # the proposal is made and an approval asked for
    AWAITING_APPROVAL = "awaiting_approval"
    EXECUTING = "executing"                # written BEFORE the doer is called: after a crash here nobody knows if it ran
    DONE = "done"
    NEEDS_A_PERSON = "needs_a_person"      # a crash while executing, a refusal, or a verdict of "human": a person decides
    DEGRADED = "degraded"                  # the model could not be reached: no AI summary, the rest of the system goes on
    STOPPED = "stopped"                    # a budget ran out


TRANSITIONS: dict[State, frozenset[State]] = {
    State.NEW: frozenset({State.TRIAGED, State.DEGRADED, State.STOPPED, State.NEEDS_A_PERSON}),
    State.TRIAGED: frozenset({State.PROPOSED, State.NEEDS_A_PERSON, State.STOPPED}),
    State.PROPOSED: frozenset({State.AWAITING_APPROVAL, State.STOPPED}),
    State.AWAITING_APPROVAL: frozenset({State.EXECUTING, State.NEEDS_A_PERSON, State.STOPPED}),
    State.EXECUTING: frozenset({State.DONE, State.NEEDS_A_PERSON}),
    State.DONE: frozenset(),
    State.NEEDS_A_PERSON: frozenset(),
    State.DEGRADED: frozenset({State.NEW}),            # may be tried again when the model is back
    State.STOPPED: frozenset(),
}
TERMINAL = frozenset(s for s, to in TRANSITIONS.items() if not to)
