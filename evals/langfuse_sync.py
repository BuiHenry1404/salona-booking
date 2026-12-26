"""Đồng bộ kịch bản & mẫu calibration lên Langfuse Datasets và chấm Experiment.

- `sync_dataset` / `sync_calibration_dataset`: file JSON trong Git là nguồn sự thật.
  Item id cố định theo id kịch bản/mẫu (upsert); item trên Langfuse không còn trong
  file thì ARCHIVED, không xoá — các lần chạy cũ vẫn xem lại được.
- `item_evaluator` / `run_evaluator`: chỉ đọc kết quả chấm bằng code/trajectory mà
  task đã ghi vào `output`; không gọi model.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Literal, Optional

from langfuse import Evaluation

from evals.scenarios import CalibrationItem, Scenario

DATASET_REGRESSION = "salon-booking"
DATASET_HOLDOUT = "salon-booking-holdout"
DATASET_CALIBRATION = "salon-booking-judge-calibration"
DATASET_NAME = DATASET_REGRESSION

DATASET_DESCRIPTIONS: dict[str, str] = {
    DATASET_REGRESSION: (
        "Golden Regression: kịch bản hội thoại nhiều lượt của bot đặt lịch. "
        "Nguồn sự thật: evals/data/regression/*.json trong repo salona-booking; "
        "chấm bằng code/trajectory (evals/checks.py) và Langfuse Managed Evaluators."
    ),
    DATASET_HOLDOUT: (
        "Golden Holdout (KHÓA CỨNG): kịch bản ẩn đo năng lực thật và phòng chống overfit. "
        "Nguồn sự thật: evals/data/holdout/*.json trong repo salona-booking; "
        "chấm bằng code/trajectory (evals/checks.py) và Langfuse Managed Evaluators."
    ),
    DATASET_CALIBRATION: (
        "Judge Calibration ($0 Azure): bộ mẫu gán nhãn tay kiểm định độ chính xác của "
        "4 Langfuse Managed Evaluators. Nguồn sự thật: evals/calibration/judge_golden.json."
    ),
}
DATASET_DESCRIPTION = DATASET_DESCRIPTIONS[DATASET_REGRESSION]


def dataset_for_suite(suite: Literal["regression", "holdout", "calibration"]) -> str:
    mapping = {
        "regression": DATASET_REGRESSION,
        "holdout": DATASET_HOLDOUT,
        "calibration": DATASET_CALIBRATION,
    }
    if suite not in mapping:
        raise ValueError(f"suite không hợp lệ: {suite!r} (chọn regression, holdout, hoặc calibration)")
    return mapping[suite]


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


def _sync_records(
    client: Any,
    records: list[tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]],
    *,
    dataset: str,
) -> SyncReport:
    created = False
    try:
        existing = list(client.get_dataset(dataset).items)
    except Exception:
        client.create_dataset(
            name=dataset,
            description=DATASET_DESCRIPTIONS.get(dataset, DATASET_DESCRIPTION),
        )
        existing, created = [], True

    wanted = {item_id(dataset, record_id) for record_id, *_ in records}
    upserted: list[str] = []
    for record_id, payload_input, expected_output, metadata in records:
        client.create_dataset_item(
            dataset_name=dataset,
            id=item_id(dataset, record_id),
            input=payload_input,
            expected_output=expected_output,
            metadata=metadata,
            status="ACTIVE",
        )
        upserted.append(record_id)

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


def sync_dataset(client: Any, scenarios: Iterable[Scenario], *,
                 dataset: str = DATASET_NAME) -> SyncReport:
    records = [
        (
            scenario.id,
            scenario.without_expectations(),
            scenario.expectations(),
            {"title": scenario.title, "source": scenario.source, "tags": scenario.tags},
        )
        for scenario in scenarios
    ]
    return _sync_records(client, records, dataset=dataset)


def sync_calibration_dataset(client: Any, items: Iterable[CalibrationItem], *,
                             dataset: str = DATASET_CALIBRATION) -> SyncReport:
    records = [
        (
            item.id,
            {"judge_packet": item.judge_packet},
            item.expected_scores.model_dump(),
            {"title": item.title, "category": item.category, "note": item.note},
        )
        for item in items
    ]
    return _sync_records(client, records, dataset=dataset)


def scenario_of(item: Any) -> Scenario:
    return Scenario.from_item(_field(item, "input"), _field(item, "expected_output"))


def item_evaluator(*, output: Optional[dict] = None, **_: Any) -> list[Evaluation]:
    """Điểm của một kịch bản, đọc từ `ScenarioRun.to_output()`."""
    if not output or "turns" not in output:
        return [Evaluation(name="pass", value=0, comment="task không trả kết quả")]
    scenario_checks = list(output.get("scenario_checks") or [])
    checks = [c for turn in output["turns"] for c in turn["checks"]] + scenario_checks
    failed = [f"lượt {i + 1} {c['name']}: {c['detail']}"
              for i, turn in enumerate(output["turns"]) for c in turn["checks"] if not c["passed"]]
    failed.extend(
        f"kịch bản {c['name']}: {c['detail']}" for c in scenario_checks if not c["passed"]
    )
    passed = sum(1 for c in checks if c["passed"])
    code_passed = output.get("code_passed", output.get("passed"))
    trajectory_ok = output.get("trajectory_ok", True)
    llm_calls = output.get("total_llm_calls", 0)
    bot_cost_usd = float(output.get("total_bot_cost_usd", 0.0))
    stream_chunks = output.get("total_stream_chunks", 0)
    # Lượt bấm nút luôn do code trả lời (quyết định 20) — không tính.
    fallback = sum(1 for turn in output["turns"]
                   if turn.get("source") == "code" and not turn["action"].startswith("[nút "))
    slowest = max((turn.get("seconds", 0.0) for turn in output["turns"]), default=0.0)
    return [
        Evaluation(name="pass", value=1 if output.get("passed") else 0,
                   comment="; ".join(failed) or "mọi mục đạt"),
        Evaluation(name="code_passed", value=1 if code_passed else 0),
        Evaluation(name="trajectory_ok", value=1 if trajectory_ok else 0),
        Evaluation(name="checks_passed", value=passed / len(checks) if checks else 0.0,
                   comment=f"{passed}/{len(checks)}"),
        Evaluation(name="fallback_turns", value=fallback,
                   comment="số lượt gõ chữ mà khách nhận câu mẫu của code"),
        Evaluation(name="llm_calls", value=llm_calls),
        Evaluation(name="bot_cost_usd", value=round(bot_cost_usd, 6)),
        Evaluation(name="stream_chunks", value=stream_chunks),
        Evaluation(name="slowest_turn_seconds", value=round(slowest, 2)),
    ]


def run_evaluator(*, item_results: list[Any], **_: Any) -> list[Evaluation]:
    """Điểm cả lần chạy: tỉ lệ đạt, tỉ lệ đạt ngân sách, chi phí và số lần gọi LLM."""
    evals = [e for r in item_results for e in r.evaluations]
    passes = [e.value for e in evals if e.name == "pass"]
    traj = [e.value for e in evals if e.name == "trajectory_ok"]
    costs = [e.value for e in evals if e.name == "bot_cost_usd"]
    calls = [e.value for e in evals if e.name == "llm_calls"]
    rate = sum(passes) / len(passes) if passes else 0.0
    traj_rate = sum(traj) / len(traj) if traj else 0.0
    return [
        Evaluation(name="pass_rate", value=round(rate, 3),
                   comment=f"{int(sum(passes))}/{len(passes)} kịch bản đạt"),
        Evaluation(name="trajectory_ok_rate", value=round(traj_rate, 3),
                   comment=f"{int(sum(traj))}/{len(traj)} kịch bản đạt ngân sách"),
        Evaluation(name="total_bot_cost_usd", value=round(sum(costs), 6)),
        Evaluation(name="total_llm_calls", value=int(sum(calls))),
    ]
