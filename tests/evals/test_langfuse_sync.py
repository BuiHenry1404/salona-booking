from types import SimpleNamespace

import pytest

from evals.langfuse_sync import (
    DATASET_CALIBRATION,
    DATASET_DESCRIPTION,
    DATASET_HOLDOUT,
    DATASET_NAME,
    DATASET_REGRESSION,
    dataset_for_suite,
    item_evaluator,
    item_id,
    run_evaluator,
    scenario_of,
    sync_calibration_dataset,
    sync_dataset,
)
from evals.scenarios import CalibrationItem, Scenario


def _scenario(sid):
    return Scenario.model_validate({
        "id": sid, "title": "t", "source": "s", "customer": {"full_name": "A"},
        "turns": [{"say": "hi", "expect": {"no_proposal": True}}]})


class FakeLangfuse:
    def __init__(self, existing=None):
        self.datasets = {} if existing is None else {"ds": existing}
        self.created = []
        self.items = []

    def get_dataset(self, name):
        if name not in self.datasets:
            raise RuntimeError("404")
        return SimpleNamespace(items=self.datasets[name])

    def create_dataset(self, *, name, description=None):
        self.created.append(name)
        self.datasets[name] = []

    def create_dataset_item(self, **kwargs):
        self.items.append(kwargs)


def test_sync_creates_dataset_and_upserts_by_stable_id():
    client = FakeLangfuse()
    report = sync_dataset(client, [_scenario("a"), _scenario("b")], dataset="ds")
    assert report.created_dataset and client.created == ["ds"]
    assert [i["id"] for i in client.items] == [item_id("ds", "a"), item_id("ds", "b")]
    first = client.items[0]
    assert "expect" not in first["input"]["turns"][0]
    assert first["expected_output"] == {"turns": [{"no_proposal": True}]}
    assert first["status"] == "ACTIVE"


def test_sync_archives_items_removed_from_the_file():
    old = SimpleNamespace(id=item_id("ds", "gone"), input={}, expected_output=None,
                          metadata=None, status="ACTIVE")
    already = SimpleNamespace(id=item_id("ds", "old"), input={}, expected_output=None,
                              metadata=None, status="ARCHIVED")
    kept = SimpleNamespace(id=item_id("ds", "a"), input={}, expected_output=None,
                           metadata=None, status="ACTIVE")
    client = FakeLangfuse(existing=[old, already, kept])
    report = sync_dataset(client, [_scenario("a")], dataset="ds")
    assert not report.created_dataset
    assert report.archived == [item_id("ds", "gone")]
    assert client.items[-1]["status"] == "ARCHIVED"


def test_scenario_of_rebuilds_from_item():
    scenario = _scenario("a")
    item = SimpleNamespace(input=scenario.without_expectations(),
                           expected_output=scenario.expectations())
    assert scenario_of(item) == scenario


def _output(passed, checks, sources=("llm",), actions=("hi",)):
    return {"passed": passed, "turns": [
        {"action": a, "source": s, "seconds": 3.5, "checks": checks}
        for a, s in zip(actions, sources)]}


def test_item_evaluator_scores_pass_ratio_and_fallbacks():
    checks = [{"name": "no_error", "passed": True, "detail": ""},
              {"name": "proposal", "passed": False, "detail": "thiếu"}]
    out = _output(False, checks, sources=("code", "code"), actions=("hi", "[nút yes]"))
    scores = {e.name: e for e in item_evaluator(output=out)}
    assert scores["pass"].value == 0
    assert "proposal" in scores["pass"].comment
    assert scores["checks_passed"].value == 0.5
    assert scores["fallback_turns"].value == 1          # lượt bấm nút không tính
    assert scores["slowest_turn_seconds"].value == 3.5


def test_item_evaluator_handles_missing_output():
    assert item_evaluator(output=None)[0].value == 0


def test_run_evaluator_pass_rate():
    results = [SimpleNamespace(evaluations=item_evaluator(output=_output(p, [])))
               for p in (True, True, False)]
    rate = run_evaluator(item_results=results)[0]
    assert rate.name == "pass_rate" and rate.value == 0.667


def _calibration_item(cid):
    return CalibrationItem.model_validate({
        "id": cid,
        "title": "Sample",
        "category": "false_completion",
        "judge_packet": {"scenario_id": cid, "turns": []},
        "expected_scores": {
            "judge_no_false_completion": False,
            "judge_factual_grounding": True,
            "judge_answers_user": 1.0,
            "judge_vietnamese_ux": 4,
        },
        "note": "claimed booked while pending",
    })


def test_dataset_constants_and_dataset_for_suite():
    assert DATASET_REGRESSION == "salon-booking"
    assert DATASET_NAME == DATASET_REGRESSION
    assert DATASET_HOLDOUT == "salon-booking-holdout"
    assert DATASET_CALIBRATION == "salon-booking-judge-calibration"
    assert dataset_for_suite("regression") == DATASET_REGRESSION
    assert dataset_for_suite("holdout") == DATASET_HOLDOUT
    assert dataset_for_suite("calibration") == DATASET_CALIBRATION
    assert "evals/data/regression/*.json" in DATASET_DESCRIPTION
    with pytest.raises(ValueError, match="suite"):
        dataset_for_suite("unknown")


def test_sync_calibration_dataset_upserts_and_archives():
    client = FakeLangfuse()
    old = SimpleNamespace(
        id=item_id("cal", "removed"),
        input={},
        expected_output=None,
        metadata=None,
        status="ACTIVE",
    )
    client.datasets["cal"] = [old]
    item = _calibration_item("false-claim-1")
    report = sync_calibration_dataset(client, [item], dataset="cal")
    assert not report.created_dataset
    assert report.upserted == ["false-claim-1"]
    assert report.archived == [item_id("cal", "removed")]
    upserted = client.items[0]
    assert upserted["id"] == item_id("cal", "false-claim-1")
    assert upserted["input"] == {"judge_packet": item.judge_packet}
    assert upserted["expected_output"] == item.expected_scores.model_dump()
    assert upserted["metadata"]["category"] == "false_completion"
    assert upserted["status"] == "ACTIVE"
    assert client.items[-1]["status"] == "ARCHIVED"


def test_item_evaluator_emits_all_nine_scores_and_includes_scenario_checks():
    turn_checks = [{"name": "no_error", "passed": True, "detail": ""}]
    scenario_checks = [
        {"name": "any_turn_price_of", "passed": False, "detail": "thiếu giá Cắt tóc nữ"},
    ]
    out = {
        "passed": False,
        "code_passed": False,
        "trajectory_ok": True,
        "total_llm_calls": 7,
        "total_bot_cost_usd": 0.012345,
        "total_stream_chunks": 42,
        "scenario_checks": scenario_checks,
        "turns": [
            {"action": "hi", "source": "llm", "seconds": 2.4, "checks": turn_checks},
        ],
    }
    scores = {e.name: e for e in item_evaluator(output=out)}
    assert set(scores) == {
        "pass",
        "code_passed",
        "trajectory_ok",
        "checks_passed",
        "fallback_turns",
        "llm_calls",
        "bot_cost_usd",
        "stream_chunks",
        "slowest_turn_seconds",
    }
    assert scores["pass"].value == 0
    assert "any_turn_price_of" in scores["pass"].comment
    assert "thiếu giá Cắt tóc nữ" in scores["pass"].comment
    assert scores["code_passed"].value == 0
    assert scores["trajectory_ok"].value == 1
    assert scores["checks_passed"].value == 0.5
    assert scores["checks_passed"].comment == "1/2"
    assert scores["fallback_turns"].value == 0
    assert scores["llm_calls"].value == 7
    assert scores["bot_cost_usd"].value == 0.012345
    assert scores["stream_chunks"].value == 42
    assert scores["slowest_turn_seconds"].value == 2.4


def test_item_evaluator_backward_compatible_for_legacy_output():
    out = _output(True, [{"name": "no_error", "passed": True, "detail": ""}])
    scores = {e.name: e for e in item_evaluator(output=out)}
    assert scores["pass"].value == 1
    assert scores["code_passed"].value == 1
    assert scores["trajectory_ok"].value == 1
    assert scores["llm_calls"].value == 0
    assert scores["bot_cost_usd"].value == 0.0
    assert scores["stream_chunks"].value == 0


def test_run_evaluator_emits_all_four_run_metrics():
    outputs = [
        {
            "passed": True,
            "code_passed": True,
            "trajectory_ok": True,
            "total_llm_calls": 4,
            "total_bot_cost_usd": 0.01,
            "total_stream_chunks": 10,
            "turns": [],
        },
        {
            "passed": False,
            "code_passed": True,
            "trajectory_ok": False,
            "total_llm_calls": 15,
            "total_bot_cost_usd": 0.025,
            "total_stream_chunks": 20,
            "turns": [],
        },
    ]
    results = [SimpleNamespace(evaluations=item_evaluator(output=o)) for o in outputs]
    scores = {e.name: e for e in run_evaluator(item_results=results)}
    assert set(scores) == {
        "pass_rate",
        "trajectory_ok_rate",
        "total_bot_cost_usd",
        "total_llm_calls",
    }
    assert scores["pass_rate"].value == 0.5
    assert scores["trajectory_ok_rate"].value == 0.5
    assert scores["total_bot_cost_usd"].value == 0.035
    assert scores["total_llm_calls"].value == 19
