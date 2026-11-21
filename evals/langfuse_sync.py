"""Đồng bộ kịch bản lên Langfuse Datasets và chấm Experiment.

- `sync_dataset`: file JSON là nguồn sự thật. Item id cố định theo id kịch bản
  (upsert); item trên Langfuse không còn trong file thì ARCHIVED, không xoá —
  các lần chạy cũ vẫn xem lại được.
- `item_evaluator` / `run_evaluator`: chỉ đọc kết quả chấm bằng code mà task đã
  ghi vào `output`; không gọi model.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional

from langfuse import Evaluation

from evals.scenarios import Scenario

DATASET_NAME = "salon-booking"
DATASET_DESCRIPTION = (
    "Kịch bản hội thoại nhiều lượt của bot đặt lịch. Nguồn sự thật: evals/data/*.json "
    "trong repo salona-booking; chấm bằng code (evals/checks.py)."
)


def item_id(dataset: str, scenario_id: str) -> str:
    # Id item phải duy nhất trên TOÀN Langfuse, không chỉ trong dataset.
    return f"{dataset}--{scenario_id}"


@dataclass
class SyncReport:
    created_dataset: bool
    upserted: list[str]
    archived: list[str]


def _field(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def sync_dataset(client: Any, scenarios: Iterable[Scenario], *,
                 dataset: str = DATASET_NAME) -> SyncReport:
    scenarios = list(scenarios)
    created = False
    try:
        existing = list(client.get_dataset(dataset).items)
    except Exception:
        client.create_dataset(name=dataset, description=DATASET_DESCRIPTION)
        existing, created = [], True

    wanted = {item_id(dataset, s.id) for s in scenarios}
    upserted: list[str] = []
    for scenario in scenarios:
        client.create_dataset_item(
            dataset_name=dataset,
            id=item_id(dataset, scenario.id),
            input=scenario.without_expectations(),
            expected_output=scenario.expectations(),
            metadata={"title": scenario.title, "source": scenario.source, "tags": scenario.tags},
            status="ACTIVE",
        )
        upserted.append(scenario.id)

    archived: list[str] = []
    for item in existing:
        if _field(item, "id") in wanted or str(_field(item, "status")).upper() == "ARCHIVED":
            continue
        client.create_dataset_item(
            dataset_name=dataset, id=_field(item, "id"), input=_field(item, "input"),
            expected_output=_field(item, "expected_output"), metadata=_field(item, "metadata"),
            status="ARCHIVED",
        )
        archived.append(_field(item, "id"))
    return SyncReport(created_dataset=created, upserted=upserted, archived=archived)


def scenario_of(item: Any) -> Scenario:
    return Scenario.from_item(_field(item, "input"), _field(item, "expected_output"))


def item_evaluator(*, output: Optional[dict] = None, **_: Any) -> list[Evaluation]:
    """Điểm của một kịch bản, đọc từ `ScenarioRun.to_output()`."""
    if not output or "turns" not in output:
        return [Evaluation(name="pass", value=0, comment="task không trả kết quả")]
    checks = [c for turn in output["turns"] for c in turn["checks"]]
    failed = [f"lượt {i + 1} {c['name']}: {c['detail']}"
              for i, turn in enumerate(output["turns"]) for c in turn["checks"] if not c["passed"]]
    passed = sum(1 for c in checks if c["passed"])
    # Lượt bấm nút luôn do code trả lời (quyết định 20) — không tính.
    fallback = sum(1 for turn in output["turns"]
                   if turn.get("source") == "code" and not turn["action"].startswith("[nút "))
    slowest = max((turn.get("seconds", 0.0) for turn in output["turns"]), default=0.0)
    return [
        Evaluation(name="pass", value=1 if output.get("passed") else 0,
                   comment="; ".join(failed) or "mọi mục đạt"),
        Evaluation(name="checks_passed", value=passed / len(checks) if checks else 0.0,
                   comment=f"{passed}/{len(checks)}"),
        Evaluation(name="fallback_turns", value=fallback,
                   comment="số lượt gõ chữ mà khách nhận câu mẫu của code"),
        Evaluation(name="slowest_turn_seconds", value=round(slowest, 2)),
    ]


def run_evaluator(*, item_results: list[Any], **_: Any) -> list[Evaluation]:
    """Điểm cả lần chạy: tỉ lệ kịch bản đạt."""
    passes = [e.value for r in item_results for e in r.evaluations if e.name == "pass"]
    rate = sum(passes) / len(passes) if passes else 0.0
    return [Evaluation(name="pass_rate", value=round(rate, 3),
                       comment=f"{int(sum(passes))}/{len(passes)} kịch bản đạt")]
