"""T-28: the lab completeness run is clean and it never claims anything about people while there are no trials."""
from eval.floormon_workorder.completeness import run


def test_lab_orders_are_complete_and_no_claim_is_made_without_real_trials():
    out = run()
    assert out["made"] > 0 and out["refused"] == 0 and out["risky_step_not_locked"] == 0
    assert out["real_trials"] == 0 and out["claim"] == "none"
