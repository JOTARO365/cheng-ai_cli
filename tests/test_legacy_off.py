"""The old CHENG agent is kept but must not start (owner, 2026-12-11)."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAID = "switched off"


@pytest.mark.parametrize("code", [
    "import cheng; cheng.main()",
    "import cheng_tui; cheng_tui.main()",
    "import main; main.main()",
    "import webtools.server as s; s.app",
])
def test_it_does_not_start(code):
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, timeout=120)
    assert done.returncode != 0 and SAID in done.stderr.decode("utf-8", "replace")


@pytest.mark.parametrize("name", ["cheng-ai", "cheng-mon", "cheng-team", "cheng-tui"])
def test_the_launchers_run_nothing(name):
    text = (ROOT / "bin" / f"{name}.cmd").read_text(encoding="ascii")
    assert SAID in text and "python \"" not in text and "cheng.py" not in text
