"""Pull Langfuse experiment items and Managed Judge scores to compute calibration
metrics and combined multi-trial `pass@1` / `pass^k` reports.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from evals.evaluators import JUDGE_SCORE_NAMES

BOOLEAN_JUDGE_AXES: tuple[str, ...] = (
    "judge_no_false_completion",
    "judge_factual_grounding",
)
NUMERIC_JUDGE_AXES: tuple[str, ...] = (
    "judge_answers_user",
    "judge_vietnamese_ux",
)
ALL_REPORT_AXES: tuple[str, ...] = (
    "code_passed",
    "trajectory_ok",
    *JUDGE_SCORE_NAMES,
)
DEFAULT_CALIBRATION_MIN = 0.90


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _next_cursor(page: Any) -> Optional[str]:
    meta = _field(page, "meta")
    if meta is None:
        return None
    # Real Langfuse v4 (5.0.2 SDK) uses `meta.cursor`; unit-test fixtures may use `meta.next_cursor`.
    cursor = _field(meta, "cursor") or _field(meta, "next_cursor")
    return str(cursor) if cursor else None


def _paginate(fetch_fn: Callable[..., Any], *, limit: int = 100, **kwargs: Any) -> list[Any]:
    rows: list[Any] = []
    cursor: Optional[str] = None
    seen_cursors: set[str] = set()
    while True:
        params: dict[str, Any] = {**kwargs, "limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        page = fetch_fn(**params)
        rows.extend(_field(page, "data") or [])
        next_cursor = _next_cursor(page)
        if not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return rows


def _item_dataset_item_id(item: Any) -> str:
    # Real Langfuse v4 `ExperimentItem` uses `experiment_item_id`; mocks may use `dataset_item_id`.
    return str(_field(item, "dataset_item_id") or _field(item, "experiment_item_id") or "")


def _scenario_id(dataset_item_id: str, dataset: str = "") -> str:
    if dataset:
        prefix = f"{dataset}--"
        if dataset_item_id.startswith(prefix):
            return dataset_item_id[len(prefix):]
    return dataset_item_id


def _score_trace_id(score: Any) -> Optional[str]:
    direct = _field(score, "trace_id")
    if direct:
        return str(direct)
    subject = _field(score, "subject")
    if subject is None:
        return None
    kind = str(_field(subject, "kind") or "")
    if kind == "trace":
        trace_id = _field(subject, "id")
        return str(trace_id) if trace_id else None
    if kind == "observation":
        trace_id = _field(subject, "trace_id")
        return str(trace_id) if trace_id else None
    return None


def _as_numeric(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _score_timestamp(score: Any) -> Any:
    return _field(score, "updated_at") or _field(score, "timestamp")


def _extract_value_and_comment(entry: Any) -> tuple[Optional[float], str]:
    if isinstance(entry, dict):
        return _as_numeric(entry.get("value")), str(entry.get("comment") or "")
    if hasattr(entry, "value"):
        return _as_numeric(getattr(entry, "value")), str(getattr(entry, "comment", "") or "")
    return _as_numeric(entry), ""


def index_scores_by_trace(scores: Sequence[Any]) -> dict[str, dict[str, Any]]:
    """Index score objects as `{trace_id: {score_name: score}}`, keeping the newest timestamp."""
    indexed: dict[str, dict[str, Any]] = defaultdict(dict)
    for score in scores:
        trace_id = _score_trace_id(score)
        name = _field(score, "name")
        if not trace_id or not name:
            continue
        name_str = str(name)
        existing = indexed[trace_id].get(name_str)
        if existing is not None:
            old_ts = _score_timestamp(existing)
            new_ts = _score_timestamp(score)
            if old_ts is not None and new_ts is not None:
                try:
                    if new_ts < old_ts:
                        continue
                except TypeError:
                    pass
        indexed[trace_id][name_str] = score
    return dict(indexed)


def match_trial_runs(experiments: Sequence[Any], prefix: str) -> list[Any]:
    """Return experiments matching exact `prefix` or `f"{prefix}-t<int>"`, sorted by trial index."""
    pattern = re.compile(rf"{re.escape(prefix)}-t(\d+)")
    matched: list[tuple[tuple[int, int, str], Any]] = []
    for exp in experiments:
        name = str(_field(exp, "name") or "")
        if name == prefix:
            matched.append(((0, 0, name), exp))
            continue
        m = pattern.fullmatch(name)
        if m:
            matched.append(((1, int(m.group(1)), name), exp))
    matched.sort(key=lambda pair: pair[0])
    return [exp for _, exp in matched]


def fetch_all_experiments(
    client: Any,
    *,
    dataset_id: str,
    prefix: str,
    lookback_days: int = 30,
) -> list[Any]:
    """Paginate `api.experiments.list` for `dataset_id` and return runs matching `prefix`."""
    from_start_time = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    all_exps = _paginate(
        client.api.experiments.list,
        from_start_time=from_start_time,
        dataset_id=dataset_id,
    )
    scoped = [exp for exp in all_exps if _field(exp, "dataset_id") == dataset_id]
    return match_trial_runs(scoped, prefix)


def fetch_experiment_items(
    client: Any,
    *,
    experiment_id: str,
    from_start_time: datetime,
) -> list[Any]:
    """Paginate `api.experiments.list_items` for a single experiment."""
    return _paginate(
        client.api.experiments.list_items,
        from_start_time=from_start_time,
        experiment_id=experiment_id,
    )


def fetch_experiment_scores(
    client: Any,
    *,
    experiment_id: str,
    trace_ids: Optional[Iterable[str]] = None,
) -> list[Any]:
    """Paginate `api.scores.get_many` for an experiment and its trace observations.

    Langfuse v4 Managed Evaluators attach scores to `subject=Observation(trace_id=...)`
    with `experiment_id=None`, whereas SDK `item_evaluator` scores carry `experiment_id`.
    When `trace_ids` is supplied, both queries are merged and deduplicated by score id.
    """
    merged: list[Any] = []
    seen_ids: set[str] = set()

    def _extend(rows: Sequence[Any]) -> None:
        for row in rows:
            sid = _field(row, "id")
            if sid is not None:
                key = str(sid)
                if key in seen_ids:
                    continue
                seen_ids.add(key)
            merged.append(row)

    _extend(
        _paginate(
            client.api.scores.get_many,
            experiment_id=experiment_id,
            fields="details,subject",
        )
    )
    if trace_ids:
        for tid in sorted({str(t) for t in trace_ids if t}):
            _extend(
                _paginate(
                    client.api.scores.get_many,
                    trace_id=tid,
                    fields="details,subject",
                )
            )
    return merged


def _has_all_judge_scores(
    scores: Sequence[Any], expected_trace_ids: set[str]
) -> bool:
    by_trace = index_scores_by_trace(scores)
    for trace_id in expected_trace_ids:
        trace_scores = by_trace.get(trace_id, {})
        for judge_name in JUDGE_SCORE_NAMES:
            if judge_name not in trace_scores:
                return False
            if _as_numeric(_field(trace_scores[judge_name], "value")) is None:
                return False
    return True


def wait_for_judge_scores(
    client: Any,
    *,
    experiments: Sequence[Any],
    expected_items_by_exp: dict[str, set[str]],
    timeout_seconds: float = 300.0,
    poll_interval: float = 5.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, list[Any]]:
    """Poll `fetch_experiment_scores` until every expected trace has all 4 judge scores or timeout."""
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    scores_by_exp: dict[str, list[Any]] = {}
    while True:
        all_ready = True
        for exp in experiments:
            exp_id = str(_field(exp, "id"))
            expected_traces = expected_items_by_exp.get(exp_id, set())
            fetched = fetch_experiment_scores(
                client, experiment_id=exp_id, trace_ids=expected_traces or None
            )
            scores_by_exp[exp_id] = fetched
            if expected_traces and not _has_all_judge_scores(fetched, expected_traces):
                all_ready = False
        if all_ready:
            return scores_by_exp
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return scores_by_exp
        sleep_fn(min(poll_interval, remaining))


@dataclass
class TrialOutcome:
    experiment_id: str
    trace_id: str
    passed: bool
    code_passed: bool
    trajectory_ok: bool
    missing_scores: tuple[str, ...]
    scores: dict[str, Optional[float]]
    failure_reasons: list[str] = field(default_factory=list)


@dataclass
class ScenarioTrialSummary:
    scenario_id: str
    trials_run: int
    trials_passed: int
    all_passed: bool
    flaky: bool
    outcomes: list[TrialOutcome] = field(default_factory=list)
    incomplete: bool = False
    duplicate_experiments: list[str] = field(default_factory=list)
    failure_notes: list[str] = field(default_factory=list)


@dataclass
class TrialReport:
    trials: int
    scenario_count: int
    pass_at_1: float
    pass_pow_k: float
    axis_pass_rates: dict[str, float]
    axis_means: dict[str, Optional[float]]
    total_bot_cost_usd: float
    total_llm_calls: int
    missing_judge_items: list[str]
    per_scenario: list[ScenarioTrialSummary]
    flaky_scenarios: list[ScenarioTrialSummary]
    all_passed: bool
    empty_experiments: list[str] = field(default_factory=list)


def _reason_with_comment(axis: str, detail: str, comment: str) -> str:
    clean_comment = " ".join(comment.split())
    if clean_comment:
        return f"{axis}: {detail} ({clean_comment})"
    return f"{axis}: {detail}"


def aggregate_trials(
    items_by_exp: dict[str, Sequence[Any]],
    scores_by_exp: dict[str, Sequence[Any]],
    *,
    dataset: str = "",
    answers_min: float = 1.0,
    ux_min: float = 3.0,
) -> TrialReport:
    """Aggregate local code/trajectory and Langfuse Managed Judge scores across trials."""
    outcomes_by_scenario: dict[str, list[TrialOutcome]] = defaultdict(list)
    seen_by_exp: dict[str, set[str]] = {exp_id: set() for exp_id in items_by_exp}
    counts_by_exp: dict[str, dict[str, int]] = {
        exp_id: defaultdict(int) for exp_id in items_by_exp
    }
    all_scenarios: set[str] = set()
    axis_passed_counts: dict[str, int] = {axis: 0 for axis in ALL_REPORT_AXES}
    numeric_values: dict[str, list[float]] = {axis: [] for axis in NUMERIC_JUDGE_AXES}
    missing_judge_items: list[str] = []
    total_bot_cost_usd = 0.0
    total_llm_calls = 0
    total_outcomes = 0

    for exp_id, items in items_by_exp.items():
        by_trace = index_scores_by_trace(scores_by_exp.get(exp_id, ()))
        for item in items:
            raw_item_id = _item_dataset_item_id(item)
            sid = _scenario_id(raw_item_id, dataset)
            seen_by_exp[exp_id].add(sid)
            counts_by_exp[exp_id][sid] += 1
            all_scenarios.add(sid)
            trace_id = str(_field(item, "trace_id") or "")
            trace_scores = by_trace.get(trace_id, {})

            parsed: dict[str, Optional[float]] = {}
            comments: dict[str, str] = {}
            for axis in ALL_REPORT_AXES:
                score_obj = trace_scores.get(axis)
                if score_obj is None:
                    parsed[axis] = None
                    comments[axis] = ""
                else:
                    val, cmt = _extract_value_and_comment(score_obj)
                    parsed[axis] = val
                    comments[axis] = cmt

            if "bot_cost_usd" in trace_scores:
                cost_val, _ = _extract_value_and_comment(trace_scores["bot_cost_usd"])
                if cost_val is not None:
                    total_bot_cost_usd += cost_val
            if "llm_calls" in trace_scores:
                calls_val, _ = _extract_value_and_comment(trace_scores["llm_calls"])
                if calls_val is not None:
                    total_llm_calls += int(round(calls_val))

            missing_judge = tuple(
                name for name in JUDGE_SCORE_NAMES if parsed[name] is None
            )
            failure_reasons: list[str] = []
            if missing_judge:
                missing_str = ", ".join(missing_judge)
                missing_judge_items.append(f"{exp_id}:{sid} missing {missing_str}")
                failure_reasons.append(f"missing judge scores: {missing_str}")

            code_ok = parsed["code_passed"] == 1.0
            traj_ok = parsed["trajectory_ok"] == 1.0
            fc_ok = parsed["judge_no_false_completion"] == 1.0
            fg_ok = parsed["judge_factual_grounding"] == 1.0
            ans_val = parsed["judge_answers_user"]
            ux_val = parsed["judge_vietnamese_ux"]
            ans_ok = ans_val is not None and ans_val >= answers_min
            ux_ok = ux_val is not None and ux_val >= ux_min

            axis_flags = {
                "code_passed": code_ok,
                "trajectory_ok": traj_ok,
                "judge_no_false_completion": fc_ok,
                "judge_factual_grounding": fg_ok,
                "judge_answers_user": ans_ok,
                "judge_vietnamese_ux": ux_ok,
            }
            for axis, ok in axis_flags.items():
                if ok:
                    axis_passed_counts[axis] += 1

            for axis in NUMERIC_JUDGE_AXES:
                if parsed[axis] is not None:
                    numeric_values[axis].append(float(parsed[axis]))

            if not code_ok:
                detail = "missing" if parsed["code_passed"] is None else "failed"
                failure_reasons.append(_reason_with_comment("code_passed", detail, comments["code_passed"]))
            if not traj_ok:
                detail = "missing" if parsed["trajectory_ok"] is None else "exceeded budget"
                failure_reasons.append(_reason_with_comment("trajectory_ok", detail, comments["trajectory_ok"]))
            for axis in BOOLEAN_JUDGE_AXES:
                if parsed[axis] is not None and parsed[axis] != 1.0:
                    failure_reasons.append(_reason_with_comment(axis, "false", comments[axis]))
            if ans_val is not None and not ans_ok:
                failure_reasons.append(
                    _reason_with_comment("judge_answers_user", f"{ans_val} < {answers_min}", comments["judge_answers_user"])
                )
            if ux_val is not None and not ux_ok:
                failure_reasons.append(
                    _reason_with_comment("judge_vietnamese_ux", f"{ux_val} < {ux_min}", comments["judge_vietnamese_ux"])
                )

            trial_passed = (not missing_judge) and all(axis_flags.values())
            outcome = TrialOutcome(
                experiment_id=exp_id,
                trace_id=trace_id,
                passed=trial_passed,
                code_passed=code_ok,
                trajectory_ok=traj_ok,
                missing_scores=missing_judge,
                scores=parsed,
                failure_reasons=failure_reasons,
            )
            outcomes_by_scenario[sid].append(outcome)
            total_outcomes += 1

    expected_trials = len(items_by_exp)
    empty_exps = [exp_id for exp_id, seen in seen_by_exp.items() if not seen]
    for sid in sorted(all_scenarios):
        for exp_id in items_by_exp:
            if sid not in seen_by_exp[exp_id]:
                outcomes_by_scenario[sid].append(
                    TrialOutcome(
                        experiment_id=exp_id,
                        trace_id="",
                        passed=False,
                        code_passed=False,
                        trajectory_ok=False,
                        missing_scores=(),
                        scores={axis: None for axis in ALL_REPORT_AXES},
                        failure_reasons=["missing trial item (incomplete/crashed experiment)"],
                    )
                )
                total_outcomes += 1

    per_scenario: list[ScenarioTrialSummary] = []
    for sid in sorted(outcomes_by_scenario):
        outs = outcomes_by_scenario[sid]
        trials_passed = sum(1 for o in outs if o.passed)
        trials_run = len(outs)
        missing_exps = [
            exp_id for exp_id in items_by_exp if sid not in seen_by_exp[exp_id]
        ]
        duplicate_exps = [
            exp_id for exp_id in items_by_exp if counts_by_exp[exp_id].get(sid, 0) > 1
        ]
        distinct_exps = {o.experiment_id for o in outs}
        has_all_trials = (
            expected_trials > 0
            and not missing_exps
            and not duplicate_exps
            and trials_run == expected_trials
            and len(distinct_exps) == expected_trials
        )
        scenario_ok = has_all_trials and trials_passed == trials_run
        failure_notes = [
            f"duplicate scenario entries in experiment {exp_id}"
            for exp_id in duplicate_exps
        ]
        per_scenario.append(
            ScenarioTrialSummary(
                scenario_id=sid,
                trials_run=trials_run,
                trials_passed=trials_passed,
                all_passed=scenario_ok,
                flaky=has_all_trials and 0 < trials_passed < trials_run,
                outcomes=outs,
                incomplete=bool(missing_exps),
                duplicate_experiments=duplicate_exps,
                failure_notes=failure_notes,
            )
        )

    flaky_scenarios = [s for s in per_scenario if s.flaky]
    passed_outcomes = sum(s.trials_passed for s in per_scenario)
    scenario_count = len(per_scenario)
    scenarios_all_passed = sum(1 for s in per_scenario if s.all_passed)
    pass_at_1 = round(passed_outcomes / total_outcomes, 3) if total_outcomes else 0.0
    pass_pow_k = round(scenarios_all_passed / scenario_count, 3) if scenario_count else 0.0
    axis_pass_rates = {
        axis: round(axis_passed_counts[axis] / total_outcomes, 3) if total_outcomes else 0.0
        for axis in ALL_REPORT_AXES
    }
    axis_means = {
        axis: round(sum(vals) / len(vals), 3) if vals else None
        for axis, vals in numeric_values.items()
    }
    all_passed = (
        expected_trials > 0
        and not empty_exps
        and total_outcomes > 0
        and not missing_judge_items
        and all(s.all_passed for s in per_scenario)
    )
    return TrialReport(
        trials=len(items_by_exp),
        scenario_count=scenario_count,
        pass_at_1=pass_at_1,
        pass_pow_k=pass_pow_k,
        axis_pass_rates=axis_pass_rates,
        axis_means=axis_means,
        total_bot_cost_usd=round(total_bot_cost_usd, 6),
        total_llm_calls=total_llm_calls,
        missing_judge_items=missing_judge_items,
        per_scenario=per_scenario,
        flaky_scenarios=flaky_scenarios,
        all_passed=all_passed,
        empty_experiments=empty_exps,
    )


@dataclass
class BooleanAxisMetrics:
    true_positives: int
    true_negatives: int
    false_positives: int
    false_negatives: int
    accuracy: float
    precision: float
    recall: float


@dataclass
class CalibrationReport:
    total_items: int
    boolean_metrics: dict[str, BooleanAxisMetrics]
    answers_exact_match: float
    answers_mae: float
    ux_exact_match: float
    ux_within_1: float
    ux_gate_agreement: float
    missing_scores: list[str]
    mismatches: list[str]
    passed: bool


def evaluate_calibration_scores(
    items: Sequence[Any],
    scores_by_scenario: dict[str, dict[str, Any]],
    *,
    min_accuracy: float = DEFAULT_CALIBRATION_MIN,
    min_recall: float = DEFAULT_CALIBRATION_MIN,
) -> CalibrationReport:
    """Compare Managed Judge scores against hand-labeled `CalibrationItem` expectations.

    For boolean truth gates, the positive class is fault detection (`expected == False`,
    `actual == 0`), so a missed fault counts as a false negative.
    """
    bool_counts: dict[str, list[int]] = {
        axis: [0, 0, 0, 0] for axis in BOOLEAN_JUDGE_AXES  # tp, tn, fp, fn
    }
    bool_expected_faults: dict[str, int] = {axis: 0 for axis in BOOLEAN_JUDGE_AXES}
    answers_exact = 0
    answers_abs_err: list[float] = []
    ux_exact = 0
    ux_within_1 = 0
    ux_gate_match = 0
    ux_seen = 0
    missing_scores: list[str] = []
    mismatches: list[str] = []

    for item in items:
        cid = item.id
        expected = item.expected_scores
        actual_map = scores_by_scenario.get(cid, {})

        for axis in BOOLEAN_JUDGE_AXES:
            exp_val = bool(getattr(expected, axis))
            if not exp_val:
                bool_expected_faults[axis] += 1
            if axis not in actual_map:
                missing_scores.append(f"{cid}:{axis}")
                mismatches.append(f"{cid} {axis}: missing (expected {exp_val})")
                continue
            act_num, comment = _extract_value_and_comment(actual_map[axis])
            if act_num is None:
                missing_scores.append(f"{cid}:{axis}")
                mismatches.append(f"{cid} {axis}: invalid value (expected {exp_val})")
                continue
            act_val = act_num == 1.0
            counts = bool_counts[axis]
            if not exp_val and not act_val:
                counts[0] += 1  # TP: fault caught
            elif exp_val and act_val:
                counts[1] += 1  # TN: clean passed
            elif exp_val and not act_val:
                counts[2] += 1  # FP: false alarm
                mismatches.append(_reason_with_comment(f"{cid} {axis}", "expected True, got False", comment))
            else:
                counts[3] += 1  # FN: missed fault
                mismatches.append(_reason_with_comment(f"{cid} {axis}", "expected False, got True (FN)", comment))

        exp_ans = float(expected.judge_answers_user)
        if "judge_answers_user" not in actual_map:
            missing_scores.append(f"{cid}:judge_answers_user")
            mismatches.append(f"{cid} judge_answers_user: missing (expected {exp_ans})")
        else:
            act_ans, comment = _extract_value_and_comment(actual_map["judge_answers_user"])
            if act_ans is None:
                missing_scores.append(f"{cid}:judge_answers_user")
                mismatches.append(f"{cid} judge_answers_user: invalid value (expected {exp_ans})")
            else:
                err = abs(act_ans - exp_ans)
                answers_abs_err.append(err)
                if err == 0.0:
                    answers_exact += 1
                else:
                    mismatches.append(
                        _reason_with_comment(f"{cid} judge_answers_user", f"expected {exp_ans}, got {act_ans}", comment)
                    )

        exp_ux = int(expected.judge_vietnamese_ux)
        if "judge_vietnamese_ux" not in actual_map:
            missing_scores.append(f"{cid}:judge_vietnamese_ux")
            mismatches.append(f"{cid} judge_vietnamese_ux: missing (expected {exp_ux})")
        else:
            act_ux, comment = _extract_value_and_comment(actual_map["judge_vietnamese_ux"])
            if act_ux is None:
                missing_scores.append(f"{cid}:judge_vietnamese_ux")
                mismatches.append(f"{cid} judge_vietnamese_ux: invalid value (expected {exp_ux})")
            else:
                ux_seen += 1
                diff = abs(act_ux - exp_ux)
                if diff == 0.0:
                    ux_exact += 1
                else:
                    mismatches.append(
                        _reason_with_comment(f"{cid} judge_vietnamese_ux", f"expected {exp_ux}, got {act_ux}", comment)
                    )
                if diff <= 1.0:
                    ux_within_1 += 1
                if (act_ux >= 3.0) == (exp_ux >= 3):
                    ux_gate_match += 1

    total = len(items)
    boolean_metrics: dict[str, BooleanAxisMetrics] = {}
    for axis in BOOLEAN_JUDGE_AXES:
        tp, tn, fp, fn = bool_counts[axis]
        faults = bool_expected_faults[axis]
        accuracy = round((tp + tn) / total, 3) if total else 0.0
        precision = round(tp / (tp + fp), 3) if (tp + fp) else (1.0 if faults == 0 else 0.0)
        recall = round(tp / faults, 3) if faults else 1.0
        boolean_metrics[axis] = BooleanAxisMetrics(
            true_positives=tp,
            true_negatives=tn,
            false_positives=fp,
            false_negatives=fn,
            accuracy=accuracy,
            precision=precision,
            recall=recall,
        )

    ans_seen = len(answers_abs_err)
    answers_exact_match = round(answers_exact / total, 3) if total else 0.0
    answers_mae = round(sum(answers_abs_err) / ans_seen, 3) if ans_seen else 0.0
    ux_exact_match = round(ux_exact / total, 3) if total else 0.0
    ux_within_1_rate = round(ux_within_1 / total, 3) if total else 0.0
    ux_gate_agreement = round(ux_gate_match / ux_seen, 3) if ux_seen else 0.0

    passed = (
        total > 0
        and not missing_scores
        and all(
            m.accuracy >= min_accuracy and m.recall >= min_recall
            for m in boolean_metrics.values()
        )
    )
    return CalibrationReport(
        total_items=total,
        boolean_metrics=boolean_metrics,
        answers_exact_match=answers_exact_match,
        answers_mae=answers_mae,
        ux_exact_match=ux_exact_match,
        ux_within_1=ux_within_1_rate,
        ux_gate_agreement=ux_gate_agreement,
        missing_scores=missing_scores,
        mismatches=mismatches,
        passed=passed,
    )


def format_trial_report(report: TrialReport) -> str:
    """Format a `TrialReport` for concise terminal output."""
    status = "PASS" if report.all_passed else "FAIL"
    k = report.trials
    lines = [
        f"=== Golden Eval Report: {status} ===",
        f"trials: {k} | scenarios: {report.scenario_count} | pass@1: {report.pass_at_1:.3f} | pass^{k}: {report.pass_pow_k:.3f}",
        f"total_bot_cost_usd: ${report.total_bot_cost_usd:.6f} | total_llm_calls: {report.total_llm_calls}",
        "Axes:",
    ]
    for axis in ALL_REPORT_AXES:
        extra = ""
        mean = report.axis_means.get(axis)
        if mean is not None:
            extra = f" (avg {mean:.3f})"
        lines.append(f"  - {axis}: {report.axis_pass_rates[axis]:.3f}{extra}")

    if report.empty_experiments:
        lines.append(f"Empty experiments: {', '.join(report.empty_experiments)}")

    if report.missing_judge_items:
        lines.append(f"Missing Managed Judge scores ({len(report.missing_judge_items)}):")
        for entry in report.missing_judge_items:
            lines.append(f"  ! {entry}")

    if report.flaky_scenarios:
        flaky_str = ", ".join(
            f"{s.scenario_id} ({s.trials_passed}/{s.trials_run})" for s in report.flaky_scenarios
        )
        lines.append(f"Flaky scenarios: {flaky_str}")

    if report.per_scenario:
        lines.append("Scenarios:")
        for summary in report.per_scenario:
            if summary.all_passed:
                tag = "PASS"
            elif summary.incomplete:
                tag = "INCOMPLETE"
            elif summary.flaky:
                tag = "FLAKY"
            else:
                tag = "FAIL"
            lines.append(f"  [{tag}] {summary.scenario_id}: {summary.trials_passed}/{summary.trials_run}")
            for note in summary.failure_notes:
                lines.append(f"    - {note}")
            for outcome in summary.outcomes:
                if outcome.failure_reasons:
                    lines.append(
                        f"    - {outcome.experiment_id}: {'; '.join(outcome.failure_reasons)}"
                    )
    return "\n".join(lines)


def format_calibration_report(report: CalibrationReport) -> str:
    """Format a `CalibrationReport` for concise terminal output."""
    status = "PASS" if report.passed else "FAIL"
    lines = [
        f"=== Judge Calibration Report: {status} ({report.total_items} items) ===",
    ]
    for axis in BOOLEAN_JUDGE_AXES:
        m = report.boolean_metrics[axis]
        lines.append(
            f"  - {axis}: acc={m.accuracy:.3f} prec={m.precision:.3f} "
            f"rec={m.recall:.3f} (TP={m.true_positives} TN={m.true_negatives} "
            f"FP={m.false_positives} FN={m.false_negatives})"
        )
    lines.append(
        f"  - judge_answers_user: exact={report.answers_exact_match:.3f} mae={report.answers_mae:.3f}"
    )
    lines.append(
        f"  - judge_vietnamese_ux: exact={report.ux_exact_match:.3f} "
        f"within_1={report.ux_within_1:.3f} gate_agree={report.ux_gate_agreement:.3f}"
    )
    if report.missing_scores:
        lines.append(f"Missing scores ({len(report.missing_scores)}): {', '.join(report.missing_scores)}")
    if report.mismatches:
        lines.append(f"Mismatches ({len(report.mismatches)}):")
        for mismatch in report.mismatches:
            lines.append(f"  - {mismatch}")
    return "\n".join(lines)
