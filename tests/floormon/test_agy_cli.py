"""
tests/floormon/test_agy_cli.py

The Antigravity CLI as an AI provider, against a stand-in program: nothing is
sent anywhere.

    .venv/Scripts/python.exe -m pytest tests/floormon/test_agy_cli.py -q
"""
from __future__ import annotations

import json
import sys

import pytest

from floormon.ai import agy_cli, client, service
from floormon.ai.catalogue import SPECS
from floormon.secscan import review

STAND_IN = r'''
import json, os, sys, time
from pathlib import Path
here = Path(__file__).parent
mode = (here / "mode").read_text() if (here / "mode").exists() else "ok"
if sys.argv[1:] == ["models"]:
    if mode == "signed_out":
        print("Please sign in to continue", file=sys.stderr); sys.exit(1)
    print("some-model\tSome Model"); sys.exit(0)
sent = sys.stdin.buffer.read().decode("utf-8")
home = Path(os.environ["USERPROFILE"])
read = lambda p: json.loads(p.read_text(encoding="utf-8"))
(here / "seen.json").write_text(json.dumps({
    "args": sys.argv[1:], "sent": sent, "env": sorted(os.environ), "home": str(home),
    "settings": read(home / ".gemini" / "antigravity-cli" / "settings.json"),
    "hooks": [read(home / ".gemini" / "config" / "hooks.json"), read(Path(".agents") / "hooks.json")],
}), encoding="utf-8")
def say(**event): print(json.dumps(event))
if mode == "slow":
    time.sleep(30)
if mode == "limit":
    say(event="result", result={"status": "ERROR", "error": "quota exceeded"}); sys.exit(1)
if mode == "model":
    say(event="result", result={"status": "ERROR", "error": "invalid model selection (--model x)"}); sys.exit(1)
print("warning: not json")
say(event="step_update", step_update={"step_type": "user_input"})
if mode == "tool":
    say(event="step_update", step_update={"step_type": "tool", "tool_name": "run_command"})
say(event="step_update", step_update={"step_type": "agent_response", "text_delta": "x"})
say(event="result", result={"status": "SUCCESS", "response": "" if mode == "empty" else "คำตอบ\n",
                            "usage": {"input_tokens": 7, "output_tokens": 3}})
'''

TALK = [{"role": "user", "content": "สถานะเป็นอย่างไร"}]


@pytest.fixture
def agy(monkeypatch, tmp_path):
    monkeypatch.setenv("FM_SECRETS_DIR", str(tmp_path / "secrets"))
    folder = tmp_path / "stand-in"
    folder.mkdir()
    (folder / "agy.py").write_text(STAND_IN, encoding="utf-8")
    monkeypatch.setattr(agy_cli, "_launcher", lambda: [sys.executable, str(folder / "agy.py")])

    class Handle:
        def mode(self, value):
            (folder / "mode").write_text(value)

        def seen(self):
            return json.loads((folder / "seen.json").read_text(encoding="utf-8"))

    return Handle()


def test_it_answers_through_the_client(agy):
    text, usage = client.ask(SPECS["agy_cli"], "", "", "", TALK, "rules")
    assert text == "คำตอบ" and usage == {"in": 7, "out": 3}


def test_it_is_started_with_nothing_it_may_do(agy, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "x")
    monkeypatch.setenv("FM_SECRET_THING", "x")
    agy_cli.ask(TALK, "rules", "some-model")
    seen = agy.seen()
    assert "--sandbox" in seen["args"] and seen["args"][-2:] == ["--model", "some-model"]
    assert not any("dangerously" in a or "สถานะ" in a for a in seen["args"])
    assert "สถานะ" in json.loads(seen["sent"])["message"]["content"]
    assert not {"SOME_API_KEY", "FM_SECRET_THING"} & set(seen["env"])
    assert "fm-agy-" in seen["home"]                          # not the owner's own profile
    assert set(seen["settings"]["permissions"]["deny"]) == set(agy_cli.DENIED)
    assert seen["settings"]["permissions"]["allow"] == []
    for hooks in seen["hooks"]:
        group = hooks["text-only"]["PreToolUse"][0]
        assert group["matcher"] == "*" and '"decision":"deny"' in group["hooks"][0]["command"]


@pytest.mark.parametrize("mode, code", [("tool", "tool_attempt"), ("limit", "usage_limit"), ("model", "bad_model"), ("empty", "no_text")])
def test_a_reply_that_cannot_be_used(agy, mode, code):
    agy.mode(mode)
    with pytest.raises(agy_cli.AgyError, match=code):
        agy_cli.ask(TALK)


def test_it_is_given_up_on(agy):
    agy.mode("slow")
    with pytest.raises(agy_cli.AgyError, match="timeout"):
        agy_cli.ask(TALK, timeout_sec=1.5)


def test_its_state(agy, monkeypatch):
    assert agy_cli.status() == ("connected", ["some-model"])
    agy.mode("signed_out")
    assert agy_cli.status() == ("agy_not_logged_in", [])
    monkeypatch.setattr(agy_cli, "_launcher", lambda: None)
    assert agy_cli.status() == ("not_installed", []) and agy_cli.looks_ready() is False


def test_only_the_owner_and_only_a_higher_tier_for_the_scan():
    spec = SPECS["agy_cli"]
    assert spec.external and spec.can_ask
    assert service.allowed("owner", spec) and not service.allowed("it_admin", spec)
    assert review.is_strong(spec, agy_cli.DEFAULT_MODEL)
    assert not review.is_strong(spec, "claude-sonnet-5-5-high")
    assert not review.is_strong(spec, "gemini-4-neon-low")
