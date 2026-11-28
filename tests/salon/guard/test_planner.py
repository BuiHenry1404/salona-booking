"""`guard/planner.py`: acts + ask + taken times as the plan JSON (guard rebuild, Task 5).

Every turn lives in `plan_cases.RESULTS`, so `PLAN_CASES` covers every plan built here.
"""
from __future__ import annotations

from app.agents.salon.guard.planner import build_plan
from tests.salon.guard.plan_cases import PLAN_CASES, RESULTS, SHOP_PHONE


def _plan(name: str):
    return build_plan(RESULTS[name])


def _fields(facts):
    return {"taken_told_by_code": facts.taken,
            "acts": [{"act": act.act, **act.fields} for act in facts.acts]}


def _json(name: str) -> dict:
    return _fields(_plan(name))


_PROPOSAL = {"act": "proposal", "kind": "book", "at": "4 giờ chiều mai", "services": ["Sơn gel"]}


def test_taken_goes_to_code_not_acts():
    assert _json("taken_with_free_offer") == {
        "taken_told_by_code": ["3 giờ chiều mai"],
        "acts": [{"act": "offer", "times": ["4 giờ chiều mai", "5 giờ chiều mai"]}],
    }
    plan = _plan("taken_with_free_offer")
    assert plan.taken_clocks == [(15, 0)]
    assert plan.act_clocks() == {(16, 0), (17, 0)}


def test_proposal_drops_offer():
    assert _json("proposal_drops_offer") == {"taken_told_by_code": [], "acts": [_PROPOSAL]}
    act = _plan("proposal_drops_offer").acts[0]
    assert (act.clocks, act.service_names) == ([(16, 0)], ["Sơn gel"])


def test_cancel_proposal_has_no_services():
    assert _json("cancel_proposal")["acts"] == [
        {"act": "proposal", "kind": "cancel", "at": "4 giờ chiều mai", "services": []}]
    assert _plan("cancel_proposal").acts[0].service_names == []


def test_offer_at_most_three():
    assert _json("five_free") == {
        "taken_told_by_code": [],
        "acts": [{"act": "offer", "times": ["9 giờ sáng mai", "10 giờ sáng mai", "11 giờ sáng mai"]}],
    }


def test_asked_price_on_a_booking_turn():
    assert _json("asked_price_on_booking")["acts"] == [
        _PROPOSAL, {"act": "price", "service": "Sơn gel", "price": "120 đến 150 nghìn"}]
    price = _plan("asked_price_on_booking").acts[1]
    assert (price.prices, price.service_names) == ([(120000, 150000)], ["Sơn gel"])


def test_identified_priced_only_without_booking_act():
    assert _json("identified_no_booking") == {
        "taken_told_by_code": [],
        "acts": [{"act": "price", "service": "Sơn gel", "price": "120 đến 150 nghìn"}],
    }
    assert _json("identified_with_proposal")["acts"] == [_PROPOSAL]


def test_done_with_services():
    assert _json("done_with_services") == {
        "taken_told_by_code": [],
        "acts": [{"act": "done", "kind": "book", "at": "4 giờ chiều mai", "services": ["Sơn gel"]}],
    }


def test_failed_phone_rule():
    plan = _plan("failed_no_nearest")
    assert _fields(plan) == {
        "taken_told_by_code": [],
        "acts": [{"act": "failed", "at": "3 giờ chiều mai", "nearest": [], "phone": SHOP_PHONE}],
    }
    assert plan.phone == SHOP_PHONE

    plan = _plan("failed_with_nearest")
    assert _fields(plan)["acts"] == [{"act": "failed", "at": "3 giờ chiều mai",
                                       "nearest": ["4 giờ chiều mai", "5 giờ chiều mai"],
                                       "phone": None}]
    assert plan.phone is None
    assert plan.act_clocks() == {(15, 0), (16, 0), (17, 0)}


def test_failed_nearest_drops_free_offer():
    assert _json("failed_nearest_with_free")["acts"] == [
        {"act": "failed", "at": "3 giờ chiều mai",
         "nearest": ["4 giờ chiều mai", "5 giờ chiều mai"], "phone": None}]


def test_released():
    assert _json("released")["acts"] == [{"act": "released", "kind": "book", "at": "11 giờ sáng mai"}]


def test_kept_pending_not_reasked_clarify_reasked():
    assert _json("kept_pending") == {"taken_told_by_code": [], "acts": []}
    assert _json("clarify_pending")["acts"] == [
        {"act": "proposal", "kind": "book", "at": "11 giờ sáng mai", "services": ["Cắt tóc nữ"]}]


def test_hours_busy_appointments():
    assert _json("hours")["acts"] == [{"act": "hours", "open": "8 giờ sáng", "close": "8 giờ tối"}]
    assert _plan("hours").act_clocks() == {(8, 0), (20, 0)}
    assert _json("busy")["acts"] == [{"act": "busy", "until": "4 giờ rưỡi chiều hôm nay"}]
    assert _json("appointments")["acts"] == [{"act": "appointments", "times": [
        "9 giờ sáng mai", "10 giờ sáng mai", "11 giờ sáng mai", "1 giờ chiều mai",
        "2 giờ chiều mai"]}]


def test_taken_clock_at_shop_open_adds_no_hours_act():
    """Residual R3: a taken first slot (= opening time) does not force an
    hours sentence the customer did not ask for."""
    plan = _plan("taken_at_shop_open")
    assert _fields(plan) == {
        "taken_told_by_code": ["8 giờ sáng mai"],
        "acts": [{"act": "offer", "times": ["9 giờ sáng mai"]}],
    }
    assert all(act.act != "hours" for act in plan.acts)


def test_button_turn_has_no_decision_act():
    plan = _plan("button_turn")
    assert _fields(plan) == {"taken_told_by_code": [], "acts": []}


def test_greeting_plan_is_empty():
    plan = _plan("greeting")
    assert plan.is_empty()
    assert _fields(plan) == {"taken_told_by_code": [], "acts": []}
    assert plan.phone is None


def test_plan_cases_cover_every_turn():
    assert [name for name, _, _ in PLAN_CASES] == list(RESULTS)
    for name, results, plan in PLAN_CASES:
        assert plan == build_plan(results), name


def test_old_guard_is_gone_and_turn_decisions_has_one_copy():
    """Task 8: the old guard (catalog, facts, plan, checks, fallback, segments)
    is deleted, so `planner._turn_decisions` is the only copy of the old
    `catalog.turn_decisions`."""
    import importlib.util
    from pathlib import Path

    from app.agents.salon.guard import planner

    for name in ("catalog", "facts", "plan", "checks", "fallback", "segments"):
        assert importlib.util.find_spec(f"app.agents.salon.guard.{name}") is None, name
    package = Path(planner.__file__).parent.parent
    copies = [path for path in package.rglob("*.py") if "def _turn_decisions" in path.read_text(
        encoding="utf-8") or "def turn_decisions" in path.read_text(encoding="utf-8")]
    assert copies == [Path(planner.__file__)]
