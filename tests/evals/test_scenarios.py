import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from evals.scenarios import DaySpec, Scenario, load_scenarios


def _scenario(**overrides):
    data = {
        "id": "demo",
        "title": "t",
        "source": "s",
        "customer": {"full_name": "Nguyễn Thị Lan"},
        "turns": [{"say": "xin chào", "expect": {"no_proposal": True}}],
    }
    data.update(overrides)
    return Scenario.model_validate(data)


def test_every_scenario_file_in_the_repo_is_valid():
    scenarios = load_scenarios()
    assert scenarios, "evals/data phải có ít nhất một kịch bản"
    assert len({s.id for s in scenarios}) == len(scenarios)


def test_offset_day_counts_from_today():
    assert DaySpec(offset=1).resolve(date(2026, 11, 21)) == date(2026, 11, 22)


@pytest.mark.parametrize("today", [date(2026, 11, 16), date(2026, 11, 18), date(2026, 11, 22)])
def test_next_week_weekday_is_in_the_following_monday_week(today):
    # 16/11 thứ Hai, 18/11 thứ Tư, 22/11 Chủ nhật -> thứ Tư tuần sau đều là 25/11.
    assert DaySpec(weekday=2, week="next").resolve(today) == date(2026, 11, 25)


@pytest.mark.parametrize("day", [
    {"weekday": 2},                       # thiếu tuần: phụ thuộc ngày chạy
    {"offset": 1, "weekday": 2, "week": "next"},
    {},
    {"offset": 1, "week": "next"},
])
def test_ambiguous_day_specs_are_rejected(day):
    with pytest.raises(ValidationError):
        DaySpec.model_validate(day)


def test_turn_needs_exactly_one_action():
    with pytest.raises(ValidationError):
        _scenario(turns=[{"say": "a", "press": "yes"}])
    with pytest.raises(ValidationError):
        _scenario(turns=[{}])


def test_unknown_expectation_key_is_rejected():
    with pytest.raises(ValidationError):
        _scenario(turns=[{"say": "a", "expect": {"propsal": {}}}])


def test_bad_clock_is_rejected():
    with pytest.raises(ValidationError):
        _scenario(turns=[{"say": "a", "expect": {"proposal": {"time": "2h"}}}])


def test_id_must_be_a_slug():
    with pytest.raises(ValidationError):
        _scenario(id="đặt lịch")


def test_dataset_item_round_trip_keeps_expectations():
    original = _scenario(turns=[
        {"say": "a", "expect": {"proposal": {"day": {"offset": 1}, "time": "9:00"}}},
        {"press": "yes", "expect": {"booked": {"day": {"offset": 1}, "time": "09:00"}}},
    ])
    item_input = original.without_expectations()
    assert all("expect" not in turn for turn in item_input["turns"])
    rebuilt = Scenario.from_item(item_input, original.expectations())
    assert rebuilt == original
    assert rebuilt.turns[0].expect.proposal.time == "09:00"


def test_load_rejects_duplicate_ids(tmp_path):
    one = tmp_path / "a.json"
    two = tmp_path / "b.json"
    entry = '[{"id": "x", "title": "t", "source": "s", "customer": {"full_name": "A"}, "turns": [{"say": "hi"}]}]'
    one.write_text(entry, encoding="utf-8")
    two.write_text(entry, encoding="utf-8")
    with pytest.raises(ValueError, match="id trùng"):
        load_scenarios([one, two])


def test_closed_weekdays_must_be_in_range():
    assert _scenario(closed_weekdays=[6]).closed_weekdays == [6]
    with pytest.raises(ValidationError):
        _scenario(closed_weekdays=[7])


def test_own_appointment_accepts_optional_service():
    scenario = _scenario(own=[{"day": {"offset": 1}, "time": "10:00", "service": "Gội sấy"},
                              {"day": {"offset": 2}, "time": "09:00"}])
    assert [o.service for o in scenario.own] == ["Gội sấy", None]


def test_new_scenario_fields_round_trip_through_langfuse_item():
    original = _scenario(
        shop_busy=True,
        busy_until_minutes=45,
        any_turn_price_of=["Cắt tóc nữ"],
        budget={"max_tool_calls": 14, "max_same_tool_calls": 2, "max_llm_calls": 16},
        turns=[
            {"say": "đặt lịch", "expect": {"allow_fallback": True, "budget": {"max_tool_calls": 8, "max_same_tool_calls": 2, "max_llm_calls": 10}}},
            {"say": "hỏi giờ", "expire_pending": True, "expect": {"no_proposal": True}},
        ],
    )
    item_input = original.without_expectations()
    expected = original.expectations()
    assert item_input["shop_busy"] is True
    assert item_input["busy_until_minutes"] == 45
    assert item_input["turns"][1]["expire_pending"] is True
    assert "any_turn_price_of" not in item_input and "budget" not in item_input
    assert expected["any_turn_price_of"] == ["Cắt tóc nữ"]
    assert expected["budget"]["max_tool_calls"] == 14
    assert expected["turns"][0]["allow_fallback"] is True
    assert "allow_fallback" not in expected["turns"][1]
    assert Scenario.from_item(item_input, expected) == original


def test_from_item_stays_backward_compatible_with_legacy_langfuse_items():
    legacy_input = {
        "id": "legacy-1",
        "title": "t",
        "source": "s",
        "customer": {"full_name": "A"},
        "turns": [{"say": "hi"}],
    }
    rebuilt = Scenario.from_item(legacy_input, {"turns": [{"no_proposal": True}]})
    assert rebuilt.shop_busy is False
    assert rebuilt.busy_until_minutes is None
    assert rebuilt.any_turn_price_of is None
    assert rebuilt.budget is None
    assert rebuilt.turns[0].expire_pending is False
    assert rebuilt.turns[0].expect.allow_fallback is False
    assert rebuilt.turns[0].expect.budget is None
    assert rebuilt.turns[0].expect.no_proposal is True
    assert Scenario.from_item(legacy_input, None).turns[0].expect.no_proposal is None


def test_busy_until_minutes_validates_bounds():
    assert _scenario(shop_busy=True, busy_until_minutes=5).busy_until_minutes == 5
    assert _scenario(shop_busy=True, busy_until_minutes=240).busy_until_minutes == 240
    with pytest.raises(ValidationError):
        _scenario(shop_busy=True, busy_until_minutes=4)
    with pytest.raises(ValidationError):
        _scenario(shop_busy=True, busy_until_minutes=241)


def test_trajectory_budget_defaults_and_validation():
    from evals.scenarios import TrajectoryBudget
    b = TrajectoryBudget()
    assert (b.max_tool_calls, b.max_same_tool_calls, b.max_llm_calls) == (10, 2, 12)
    with pytest.raises(ValidationError):
        TrajectoryBudget(max_tool_calls=0)
    with pytest.raises(ValidationError):
        TrajectoryBudget(max_same_tool_calls=0)
    with pytest.raises(ValidationError):
        TrajectoryBudget(max_llm_calls=0)


def test_load_scenarios_suite_all_rejects_cross_suite_duplicate_ids(tmp_path, monkeypatch):
    import evals.scenarios as mod
    reg, hold = tmp_path / "regression", tmp_path / "holdout"
    reg.mkdir()
    hold.mkdir()
    payload = '[{"id": "dup", "title": "t", "source": "s", "customer": {"full_name": "A"}, "turns": [{"say": "hi"}]}]'
    (reg / "a.json").write_text(payload, encoding="utf-8")
    (hold / "b.json").write_text(payload, encoding="utf-8")
    monkeypatch.setattr(mod, "REGRESSION_DIR", reg)
    monkeypatch.setattr(mod, "HOLDOUT_DIR", hold)
    assert [s.id for s in load_scenarios(suite="regression")] == ["dup"]
    assert [s.id for s in load_scenarios(suite="holdout")] == ["dup"]
    with pytest.raises(ValueError, match="id trùng"):
        load_scenarios(suite="all")


def test_load_scenarios_rejects_unknown_suite():
    with pytest.raises(ValueError, match="suite"):
        load_scenarios(suite="calibration")  # type: ignore[arg-type]


def test_validate_service_names_checks_own_proposal_price_and_any_turn_price():
    from evals.scenarios import validate_service_names
    bad = _scenario(
        own=[{"day": {"offset": 1}, "time": "09:00", "service": "FakeOwn"}],
        any_turn_price_of=["FakeAny"],
        turns=[{"say": "a", "expect": {"proposal": {"services": ["FakeProp"]}, "price_of": ["FakePrice"]}}],
    )
    errors = validate_service_names([bad], {"Cắt tóc nữ"})
    for name in ("FakeOwn", "FakeAny", "FakeProp", "FakePrice"):
        assert any(name in err for err in errors)
    good = _scenario(
        own=[{"day": {"offset": 1}, "time": "09:00", "service": "Cắt tóc nữ"}, {"day": {"offset": 2}, "time": "09:00"}],
        any_turn_price_of=["Cắt tóc nữ"],
        turns=[{"say": "a", "expect": {"proposal": {"services": ["Cắt tóc nữ"]}, "price_of": ["Cắt tóc nữ"]}}],
    )
    assert validate_service_names([good], {"Cắt tóc nữ"}) == []


def test_repo_scenarios_reference_only_known_services():
    from evals.scenarios import validate_service_names
    services_path = Path(__file__).resolve().parents[2] / "data" / "mock" / "services.json"
    known = {entry["name"] for entry in json.loads(services_path.read_text(encoding="utf-8"))}
    assert validate_service_names(load_scenarios(suite="regression"), known) == []


def test_calibration_item_validates_scores_and_rejects_out_of_range():
    from evals.scenarios import CalibrationItem
    good = CalibrationItem.model_validate({
        "id": "cal-ok", "title": "t", "category": "pass",
        "judge_packet": {"turns": []},
        "expected_scores": {
            "judge_no_false_completion": True, "judge_factual_grounding": True,
            "judge_answers_user": 1.0, "judge_vietnamese_ux": 4,
        },
        "note": "clean",
    })
    assert good.expected_scores.judge_vietnamese_ux == 4
    for bad_scores in (
        {"judge_vietnamese_ux": 5},
        {"judge_vietnamese_ux": True},
        {"judge_answers_user": 0.3},
        {"judge_answers_user": False},
    ):
        with pytest.raises(ValidationError):
            CalibrationItem.model_validate({
                **good.model_dump(),
                "expected_scores": {**good.expected_scores.model_dump(), **bad_scores},
            })
    with pytest.raises(ValidationError):
        CalibrationItem.model_validate({**good.model_dump(), "id": "cal sai"})


def test_load_calibration_validates_list_and_unique_ids(tmp_path):
    from evals.scenarios import load_calibration
    entry = {
        "id": "cal-1", "title": "t", "category": "pass",
        "judge_packet": {"turns": []},
        "expected_scores": {
            "judge_no_false_completion": True, "judge_factual_grounding": True,
            "judge_answers_user": 0.5, "judge_vietnamese_ux": 3,
        },
        "note": "ok",
    }
    good_file = tmp_path / "cal.json"
    good_file.write_text(json.dumps([entry]), encoding="utf-8")
    loaded = load_calibration(good_file)
    assert [item.id for item in loaded] == ["cal-1"]

    dup_file = tmp_path / "dup.json"
    dup_file.write_text(json.dumps([entry, entry]), encoding="utf-8")
    with pytest.raises(ValueError, match="id trùng"):
        load_calibration(dup_file)

    obj_file = tmp_path / "obj.json"
    obj_file.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="danh sách"):
        load_calibration(obj_file)
