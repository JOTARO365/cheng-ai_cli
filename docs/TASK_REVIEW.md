# Task review without asking the owner (2026-12-08)

Owner's instruction: a checker replaces the constant questions; the owner is asked again when the work reaches the **UI**.

**Flow for each task:** builder finishes → tests + secgate → `task-checker` subagent (`.claude/agents/task-checker.md`) → verdict is written under the task in `docs/TASKS.md` as a line `ตรวจโดย task-checker <date>: PASS/PARTIAL/FAIL` with the problems it found → problems are fixed or listed → only then is `[x]` set.

- A task is `[x]` only after a checker PASS. PARTIAL stays `[ ]` with the note.
- The checker is read-only and runs targeted tests only.
- The owner is asked only about: UI look and flow, money, real company data/accounts, policy (who may do what), irreversible steps.
- The checker is a second reading, not a proof: it can miss things, and it has no real model, database or users.
