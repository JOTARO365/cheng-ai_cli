# dev-only (T-69).  On Windows without make, run the same commands by hand; they are listed in docs/DEV_TOOLS.md.
PY = .venv/Scripts/python.exe
test:
	$(PY) -m pytest tests -q -p no:cacheprovider
lint:
	$(PY) -m ruff check floormon eval tests/floormon
audit:
	$(PY) -m floormon.secgate
tasks:
	$(PY) -m floormon.taskboard
