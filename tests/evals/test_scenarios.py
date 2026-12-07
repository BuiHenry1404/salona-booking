from datetime import date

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
