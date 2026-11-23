from types import SimpleNamespace

from evals.langfuse_sync import (
    item_evaluator, item_id, run_evaluator, scenario_of, sync_dataset)
from evals.scenarios import Scenario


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
