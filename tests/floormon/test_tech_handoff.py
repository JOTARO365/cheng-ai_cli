"""T-87: it_infra and it_fullstack hand a short summary to each other through the control plane.  The receiver sees only the summary, a secret
blocks the handoff, a worker that is not who it says is refused, and every step leaves an audit row."""
from __future__ import annotations

import pytest

from floormon.departments.core import Departments, HandoffError, parse_departments
from floormon.departments.tech.handoff import TechHandoff, pair_rows


@pytest.fixture
def world(tmp_path):
    cfg = parse_departments([*pair_rows(), {"id": "it"}, {"id": "accounting", "data_class": "confidential", "llm_policy": {"provider": "local"}, "accepts_handoff_from": ["it_infra"]}])
    deps = Departments(cfg, tmp_path)
    events: list[tuple] = []
    hand = TechHandoff(cfg, deps, lambda event, **f: events.append((event, f)))
    return hand, deps, events, hand.enroll("it_infra"), hand.enroll("it_fullstack")


def test_a_summary_goes_across_and_the_answer_comes_back(world):
    hand, _, events, infra, full = world
    hid = hand.send(infra, "it_fullstack", "db-nightly backup fails", "The db-nightly job has not succeeded for 31 hours; disk on srv-db is high.", "kim")
    assert hand.inbox(infra) == []
    got = hand.inbox(full)
    assert len(got) == 1 and got[0]["from"] == "it_infra" and "31 hours" in got[0]["payload"]
    assert hand.result(infra, hid) == {"state": "waiting", "text": ""}
    hand.answer(full, hid, "The backup script writes a temp file next to the data; propose moving it.", True)
    assert hand.result(infra, hid)["state"] == "answered"
    assert [e for e, _ in events].count("handoff_submitted") == 1 and "handoff_answered" in [e for e, _ in events]


def test_the_receiver_gets_the_summary_and_never_the_senders_documents(world, tmp_path):
    hand, deps, _, infra, full = world
    deps.handle_for_user({"dept": "it_infra"}).rag.folder.joinpath("docs").mkdir(parents=True)
    (deps.handle_for_user({"dept": "it_infra"}).rag.folder / "docs" / "n.md").write_text("PRIVATE-INFRA-WORD only here", encoding="utf-8")
    deps.handle_for_user({"dept": "it_infra"}).rag.ingest()
    hid = hand.send(infra, "it_fullstack", "question", "Please look at the timeout in the handler.", "kim")
    seen = repr(hand.inbox(full)) + repr(hand.result(infra, hid))
    assert "PRIVATE-INFRA-WORD" not in seen
    assert set(hand.inbox(full)[0]) == {"id", "from", "purpose", "payload"}
    assert deps.handle_for_user({"dept": "it_fullstack"}).rag.answer("PRIVATE-INFRA-WORD")["found"] is False


@pytest.mark.parametrize("summary", ["the key is AKIA" "QWERTYUIOPASDFGH use it", "password = Sup3rSecretValue-9981-real in the config", "token ghp_" + "Ab3dE6gH9jK2mN5pQ8sT1vW4yZ7cF0hJ3kL6"])
def test_a_summary_with_a_secret_is_blocked_and_not_queued(world, summary):
    hand, _, events, infra, full = world
    with pytest.raises(HandoffError) as err:
        hand.send(infra, "it_fullstack", "p", summary, "kim")
    assert err.value.code == "secret_in_summary" and hand.inbox(full) == []
    assert ("handoff_blocked", {"sender": "it_infra", "why": "secret_in_summary"}) in events


def test_an_answer_with_a_secret_is_blocked_too(world):
    hand, _, _, infra, full = world
    hid = hand.send(infra, "it_fullstack", "p", "plain question", "kim")
    with pytest.raises(HandoffError):
        hand.answer(full, hid, "use AKIA" "QWERTYUIOPASDFGH", True)
    assert hand.result(infra, hid)["state"] == "waiting"


@pytest.mark.parametrize("token", ["", "nope", None, 5, "a" * 48, ["x"]])
def test_a_worker_that_is_not_enrolled_is_refused_everywhere(world, token):
    hand, _, events, infra, full = world
    for call in (lambda: hand.send(token, "it_fullstack", "p", "s", "kim"), lambda: hand.inbox(token), lambda: hand.answer(token, "x", "t", True), lambda: hand.result(token, "x")):
        with pytest.raises(HandoffError) as err:
            call()
        assert err.value.code == "unknown_worker" and err.value.status == 403
    assert any(e == "handoff_refused" for e, _ in events)


def test_a_worker_cannot_act_as_the_other_department_or_read_its_inbox(world):
    hand, _, _, infra, full = world
    hid = hand.send(infra, "it_fullstack", "p", "question", "kim")
    with pytest.raises(HandoffError):
        hand.answer(infra, hid, "I answer my own question", True)              # the sender is not the receiver
    with pytest.raises(HandoffError):
        hand.result(full, hid)                                                 # the receiver cannot read the sender's result
    with pytest.raises(HandoffError):
        hand.send(infra, "it_infra", "p", "to myself", "kim")                  # not in its own accept list


def test_only_the_two_technical_departments_can_be_enrolled_and_only_once(world):
    hand, *_ = world
    for dept in ("it", "accounting", "ghost", None):
        with pytest.raises(HandoffError):
            hand.enroll(dept)
    with pytest.raises(HandoffError) as err:
        hand.enroll("it_infra")
    assert err.value.code == "already_enrolled"


def test_a_department_that_does_not_accept_is_refused_and_audited(world):
    hand, _, events, infra, full = world
    with pytest.raises(HandoffError) as err:
        hand.send(full, "accounting", "p", "hello", "kim")                     # accounting accepts from it_infra only
    assert err.value.code == "not_accepted" and any(e == "handoff_refused" for e, _ in events)


def test_every_step_leaves_an_audit_row_and_a_bad_summary_is_refused(world):
    hand, _, events, infra, full = world
    for bad in ("", "   ", 5, "x" * 501):
        with pytest.raises(HandoffError):
            hand.send(infra, "it_fullstack", "p", bad, "kim")
    hid = hand.send(infra, "it_fullstack", "p", "ok", "kim")
    hand.answer(full, hid, "done", False)
    assert hand.result(infra, hid)["state"] == "not_released"
    assert [e for e, _ in events] == ["handoff_submitted", "handoff_answered"]
