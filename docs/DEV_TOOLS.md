# Dev tools (T-69) — what is set up and what is not (2026-12-08)

Dev-only; none of these is a dependency of the running system.

| Tool | State on this computer | Command |
|---|---|---|
| pytest 9.2.0, pytest-asyncio 1.5.0, hypothesis 6.170.28 | installed, used | `.venv/Scripts/python.exe -m pytest <files> -q` |
| ruff 0.17.6 | installed, configured in `ruff.toml` (bug-finding rules only); `floormon eval tests/floormon` passes | `python -m ruff check floormon eval tests/floormon` |
| mypy 2.4.1 | installed, **not configured or run** | — |
| bandit 1.9.4 | installed; a run failed on this terminal's encoding (`charmap` could not print U+200B) — not repeated, so **no result** | try `PYTHONIOENCODING=utf-8` |
| pip-audit 2.10.1 | installed; **not run** (it asks the internet for advisories; not done without the owner's say) | — |
| pre-commit 4.7.0 | installed, **no hook file written** | — |
| semgrep, pytest-benchmark, Playwright (python) | **not installed** | — |
| make | **not installed** on this Windows machine; `Makefile` is written but never run here | the commands in the table |
| `floormon.secgate`, `floormon.taskboard` | own tools, run every commit | `python -m floormon.secgate` |

Ruff: a broad rule set gave 596 findings, 493 of them style that a tool could rewrite across the code; that was NOT done. The narrow set in `ruff.toml` found 70 on the first run; read one by one,
five were real-looking and all turned out to be intentional or in test strings (see the comments in `ruff.toml`). `make test` was not run as a whole on this computer in this round (memory).
