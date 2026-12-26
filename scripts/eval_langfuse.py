"""CLI eval hội thoại Golden Dataset trên Langfuse. Xem `evals/README.md`.

    PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py validate [--suite regression|holdout|calibration|all]
    PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py sync [--suite regression|holdout|calibration|all]
    PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py sync-evaluators [--judge-provider NAME] [--judge-model claude-sonnet-4-6]
    PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py calibrate [--run-name cal-YYYYMMDD-HHMM] [--wait] [--timeout 180]
    PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes [--suite regression|holdout] [--only ID,ID] [--trials 1] [--run-name TÊN] [--local] [--db NAME]
    PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py report --suite regression|holdout --prefix TÊN [--wait] [--timeout 300] [--answers-min 1.0] [--ux-min 3.0]

`validate`, `sync`, `sync-evaluators`, `report` KHÔNG gọi model. `calibrate` không gọi Azure
(chỉ chạy 4 Managed Judge trên Langfuse). `run` gọi Azure OpenAI thật — CONTEXT.md quyết định 7:
chỉ chạy khi chủ dự án đồng ý, nên bắt buộc `--yes`.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional

from app.core.config import settings
from evals.scenarios import (
    Scenario,
    load_calibration,
    load_scenarios,
    validate_service_names,
)
from scripts.seed_services import DATA_PATH

_db: Any = None
_db_loop: Any = None


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _known_services() -> list[str]:
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return [row["name"] for row in raw]


def _pick(scenarios: list[Scenario], only: Optional[str]) -> list[Scenario]:
    if not only:
        return scenarios
    wanted = [part.strip() for part in only.split(",") if part.strip()]
    known = {s.id for s in scenarios}
    missing = [w for w in wanted if w not in known]
    if missing:
        sys.exit(f"Không có kịch bản: {', '.join(missing)}")
    return [s for s in scenarios if s.id in wanted]


def _langfuse():
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        sys.exit("Chưa cấu hình LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY trong .env")
    from langfuse import Langfuse
    return Langfuse(
        public_key=settings.langfuse_public_key.get_secret_value(),
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        base_url=settings.langfuse_host or "https://cloud.langfuse.com",
        timeout=30,
    )


def _use_eval_db(name: Optional[str]) -> str:
    """Trỏ CẢ tiến trình (Motor, checkpointer, memory store) sang DB eval. Phải
    gọi trước khi bất kỳ client Mongo nào được tạo."""
    dev = settings.mongo_db_name
    eval_db = name or f"{dev}_eval"
    if eval_db == dev:
        sys.exit(f"DB eval ({eval_db}) trùng DB dev — eval xoá sạch DB mỗi kịch bản, không chạy.")
    settings.mongo_db_name = eval_db
    return eval_db


def _reset_trial_clients() -> None:
    """Đóng Mongo client và reset Redis cache giữa các trial (mỗi lần
    `Langfuse.run_experiment` tạo và đóng một event loop riêng)."""
    global _db, _db_loop
    if _db is not None:
        _db.client.close()
        _db = None
    _db_loop = None
    from app.infrastructure.redis import reset_redis_for_tests
    reset_redis_for_tests()


def _database():
    """Motor client tạo lười, gắn với event loop đang chạy task."""
    global _db, _db_loop
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None
    if _db is not None and (
        _db_loop is not current_loop
        or (_db_loop is not None and _db_loop.is_closed())
    ):
        _db.client.close()
        _db = None
        _db_loop = None
    if _db is None:
        from motor.motor_asyncio import AsyncIOMotorClient
        _db = AsyncIOMotorClient(str(settings.mongo_uri), tz_aware=True)[settings.mongo_db_name]
        _db_loop = current_loop
    return _db


def _print_run(output: dict) -> None:
    mark = "ĐẠT" if output["passed"] else "KHÔNG ĐẠT"
    print(f"\n=== {output['scenario']} ({output['today']}): {mark}")
    for i, turn in enumerate(output["turns"], 1):
        print(f"  {i}. khách: {turn['action']}")
        print(f"     bot ({turn['source']}, {turn['seconds']}s, tools={turn['tools']}): {turn['answer']}")
        if turn["error"]:
            print(f"     LỖI: {turn['error']}")
        for check in turn["checks"]:
            if not check["passed"]:
                print(f"     ✗ {check['name']}: {check['detail']}")
    for check in output.get("scenario_checks") or []:
        if not check["passed"]:
            print(f"  ✗ kịch bản {check['name']}: {check['detail']}")


def _cmd_validate(suite: str) -> int:
    known_services = _known_services()
    has_error = False
    if suite in ("regression", "holdout", "all"):
        scenarios = load_scenarios(suite=suite)
        service_errors = validate_service_names(scenarios, known_services)
        for s in scenarios:
            print(f"{s.id}: {len(s.turns)} lượt — {s.title}")
        if service_errors:
            has_error = True
            for err in service_errors:
                print(f"✗ {err}")
        else:
            print(f"{len(scenarios)} kịch bản hợp lệ ({suite})")
    if suite in ("calibration", "all"):
        cal_items = load_calibration()
        for item in cal_items:
            print(f"{item.id}: [{item.category}] — {item.title}")
        print(f"{len(cal_items)} mẫu calibration hợp lệ")
    return 1 if has_error else 0


def _cmd_sync(suite: str) -> int:
    from evals.langfuse_sync import dataset_for_suite, sync_calibration_dataset, sync_dataset

    client = _langfuse()
    if suite in ("regression", "holdout", "all"):
        scenario_suites = ("regression", "holdout") if suite == "all" else (suite,)
        for name in scenario_suites:
            scenarios = load_scenarios(suite=name)
            dataset = dataset_for_suite(name)
            report = sync_dataset(client, scenarios, dataset=dataset)
            print(
                f"[{dataset}] dataset mới: {report.created_dataset}; "
                f"cập nhật {len(report.upserted)}; lưu trữ {len(report.archived)} {report.archived or ''}"
            )
    if suite in ("calibration", "all"):
        cal_items = load_calibration()
        dataset = dataset_for_suite("calibration")
        report = sync_calibration_dataset(client, cal_items, dataset=dataset)
        print(
            f"[{dataset}] dataset mới: {report.created_dataset}; "
            f"cập nhật {len(report.upserted)}; lưu trữ {len(report.archived)} {report.archived or ''}"
        )
    client.flush()
    return 0


def _cmd_sync_evaluators(provider: Optional[str], model: str) -> int:
    from evals.evaluators import sync_evaluators

    client = _langfuse()
    resolved_provider = provider or os.environ.get("EVAL_JUDGE_PROVIDER")
    report = sync_evaluators(client, provider=resolved_provider, model=model)
    client.flush()
    print(f"provider={report.provider} model={report.model}")
    print(f"created={report.created} updated={report.updated}")
    print(f"rules_synced={report.rules_synced}")
    for warning in report.rule_warnings:
        print(f"WARNING: {warning}")
    return 0


def _cmd_calibrate(run_name: Optional[str], wait: bool, timeout: float) -> int:
    from evals.langfuse_sync import DATASET_CALIBRATION, item_id, sync_calibration_dataset
    from evals.report import (
        evaluate_calibration_scores,
        format_calibration_report,
        index_scores_by_trace,
        wait_for_judge_scores,
    )

    cal_items = load_calibration()
    client = _langfuse()
    sync_calibration_dataset(client, cal_items, dataset=DATASET_CALIBRATION)
    wanted = {item_id(DATASET_CALIBRATION, item.id) for item in cal_items}
    items = [it for it in client.get_dataset(DATASET_CALIBRATION).items if _field(it, "id") in wanted]
    effective_run_name = run_name or f"cal-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}"

    def task(*, item: Any, **_: Any) -> dict[str, Any]:
        payload = _field(item, "input") or {}
        return {"passed": True, "judge_packet": payload["judge_packet"]}

    result = client.run_experiment(
        name=DATASET_CALIBRATION,
        run_name=effective_run_name,
        description="Zero-Azure calibration run for Langfuse Managed Evaluators",
        data=items,
        task=task,
        max_concurrency=1,
        metadata={"suite": "calibration"},
    )
    client.flush()
    print(result.format())
    if not wait:
        print(f"Đã chạy calibration {effective_run_name!r} ({len(items)} mẫu). Dùng --wait để chờ và chấm điểm.")
        return 0

    exp_id = str(_field(result, "experiment_id"))
    trace_to_cid: dict[str, str] = {}
    prefix = f"{DATASET_CALIBRATION}--"
    for item_res in _field(result, "item_results") or []:
        trace_id = _field(item_res, "trace_id")
        raw_id = str(_field(_field(item_res, "item"), "id") or "")
        cid = raw_id[len(prefix):] if raw_id.startswith(prefix) else raw_id
        if trace_id and cid:
            trace_to_cid[str(trace_id)] = cid

    scores_by_exp = wait_for_judge_scores(
        client,
        experiments=[SimpleNamespace(id=exp_id, name=effective_run_name)],
        expected_items_by_exp={exp_id: set(trace_to_cid)},
        timeout_seconds=timeout,
    )
    by_trace = index_scores_by_trace(scores_by_exp.get(exp_id, ()))
    scores_by_scenario = {
        cid: by_trace.get(trace_id, {}) for trace_id, cid in trace_to_cid.items()
    }
    report = evaluate_calibration_scores(cal_items, scores_by_scenario)
    print(format_calibration_report(report))
    return 0 if report.passed else 1


async def _run_local(scenarios: list[Scenario], trials: int) -> int:
    from evals.runner import run_scenario

    per_scenario: dict[str, list[bool]] = {s.id: [] for s in scenarios}
    total_cost = 0.0
    total_calls = 0
    for trial_idx in range(1, trials + 1):
        if trials > 1:
            print(f"\n--- Trial {trial_idx}/{trials} ---")
        for scenario in scenarios:
            output = (await run_scenario(_database(), scenario)).to_output()
            _print_run(output)
            per_scenario[scenario.id].append(bool(output["passed"]))
            total_cost += float(output.get("total_bot_cost_usd", 0.0))
            total_calls += int(output.get("total_llm_calls", 0))

    total_runs = sum(len(results) for results in per_scenario.values())
    total_passed = sum(sum(results) for results in per_scenario.values())
    all_ok_scenarios = sum(1 for results in per_scenario.values() if results and all(results))
    flaky = [
        f"{sid} ({sum(res)}/{len(res)})"
        for sid, res in per_scenario.items()
        if 0 < sum(res) < len(res)
    ]
    pass_at_1 = round(total_passed / total_runs, 3) if total_runs else 0.0
    pass_pow_k = round(all_ok_scenarios / len(per_scenario), 3) if per_scenario else 0.0
    print(f"\nCode + Trajectory pass@1: {pass_at_1:.3f} | pass^{trials}: {pass_pow_k:.3f} ({all_ok_scenarios}/{len(per_scenario)} kịch bản)")
    print(f"total_bot_cost_usd: ${total_cost:.6f} | total_llm_calls: {total_calls}")
    if flaky:
        print(f"Flaky: {', '.join(flaky)}")
    print("Lưu ý: --local chỉ chấm Code + Trajectory tại chỗ, KHÔNG chạy 4 Managed Judges trên Langfuse.")
    return 0 if all_ok_scenarios == len(per_scenario) and per_scenario else 1


def _run_langfuse(
    all_suite_scenarios: list[Scenario],
    scenarios: list[Scenario],
    *,
    suite: str,
    run_name: Optional[str],
    trials: int,
) -> int:
    from evals.langfuse_sync import (
        dataset_for_suite,
        item_evaluator,
        item_id,
        run_evaluator,
        scenario_of,
        sync_dataset,
    )
    from evals.runner import run_scenario

    dataset_name = dataset_for_suite(suite)
    client = _langfuse()
    sync_dataset(client, all_suite_scenarios, dataset=dataset_name)
    wanted = {item_id(dataset_name, s.id) for s in scenarios}
    items = [item for item in client.get_dataset(dataset_name).items if _field(item, "id") in wanted]
    base_name = run_name or f"{suite}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}"

    async def task(*, item: Any, **_: Any) -> dict:
        output = (await run_scenario(_database(), scenario_of(item))).to_output()
        _print_run(output)
        return output

    any_failed = False
    for trial_idx in range(1, trials + 1):
        trial_run_name = base_name if trials == 1 else f"{base_name}-t{trial_idx}"
        metadata = {
            "trial_group": base_name,
            "trial_index": str(trial_idx),
            "trials_total": str(trials),
            "suite": suite,
        }
        try:
            result = client.run_experiment(
                name=f"{dataset_name}-eval",
                run_name=trial_run_name,
                description=f"DB {settings.mongo_db_name}, model {settings.azure_openai_deployment}",
                data=items,
                task=task,
                evaluators=[item_evaluator],
                run_evaluators=[run_evaluator],
                max_concurrency=1,        # mỗi kịch bản dọn cùng một DB eval: chạy tuần tự
                metadata=metadata,
            )
            client.flush()
        finally:
            _reset_trial_clients()
        print(result.format())
        failed = [
            r for r in result.item_results
            if not any(e.name == "pass" and e.value == 1 for e in r.evaluations)
        ]
        if failed:
            any_failed = True

    print(f"\nĐể xem điểm tổng hợp (gồm 4 Managed Judge): scripts/eval_langfuse.py report --suite {suite} --prefix {base_name} --wait")
    return 1 if any_failed else 0


def _cmd_report(
    *,
    suite: str,
    prefix: str,
    wait: bool,
    timeout: float,
    answers_min: float,
    ux_min: float,
) -> int:
    from evals.langfuse_sync import dataset_for_suite
    from evals.report import (
        aggregate_trials,
        fetch_all_experiments,
        fetch_experiment_items,
        fetch_experiment_scores,
        format_trial_report,
        wait_for_judge_scores,
    )

    dataset_name = dataset_for_suite(suite)
    client = _langfuse()
    dataset_id = _field(client.get_dataset(dataset_name), "id")
    if not dataset_id:
        print(f"Không lấy được dataset_id cho {dataset_name!r}")
        return 1

    experiments = fetch_all_experiments(client, dataset_id=str(dataset_id), prefix=prefix)
    if not experiments:
        print(f"Không tìm thấy lần chạy khớp prefix {prefix!r} trên dataset {dataset_name!r}")
        return 1

    items_by_exp: dict[str, list[Any]] = {}
    expected_items_by_exp: dict[str, set[str]] = {}
    default_from = datetime.now(timezone.utc) - timedelta(days=30)
    for exp in experiments:
        exp_id = str(_field(exp, "id"))
        start = _field(exp, "start_time")
        from_start_time = (start - timedelta(minutes=5)) if isinstance(start, datetime) else default_from
        if from_start_time.tzinfo is None:
            from_start_time = from_start_time.replace(tzinfo=timezone.utc)
        exp_items = fetch_experiment_items(client, experiment_id=exp_id, from_start_time=from_start_time)
        items_by_exp[exp_id] = exp_items
        expected_items_by_exp[exp_id] = {
            str(_field(item, "trace_id")) for item in exp_items if _field(item, "trace_id")
        }

    if wait:
        scores_by_exp = wait_for_judge_scores(
            client,
            experiments=experiments,
            expected_items_by_exp=expected_items_by_exp,
            timeout_seconds=timeout,
        )
    else:
        scores_by_exp = {
            str(_field(exp, "id")): fetch_experiment_scores(
                client,
                experiment_id=str(_field(exp, "id")),
                trace_ids=expected_items_by_exp.get(str(_field(exp, "id"))) or None,
            )
            for exp in experiments
        }

    report = aggregate_trials(
        items_by_exp,
        scores_by_exp,
        dataset=dataset_name,
        answers_min=answers_min,
        ux_min=ux_min,
    )
    print(format_trial_report(report))
    return 0 if report.all_passed else 1


def _build_parser() -> argparse.ArgumentParser:
    from evals.evaluators import DEFAULT_JUDGE_MODEL

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="kiểm file kịch bản / calibration, không mạng")
    validate.add_argument("--suite", choices=("regression", "holdout", "calibration", "all"), default="regression")

    sync = sub.add_parser("sync", help="đẩy dataset lên Langfuse, không gọi model")
    sync.add_argument("--suite", choices=("regression", "holdout", "calibration", "all"), default="regression")

    sync_evals = sub.add_parser("sync-evaluators", help="upsert 4 Langfuse Managed Evaluators từ Git")
    sync_evals.add_argument("--judge-provider", default=None, help="tên LLM Connection provider trên Langfuse")
    sync_evals.add_argument("--judge-model", default=DEFAULT_JUDGE_MODEL, help=f"model (mặc định {DEFAULT_JUDGE_MODEL})")

    calibrate = sub.add_parser("calibrate", help="chạy judge calibration ($0 Azure)")
    calibrate.add_argument("--run-name", default=None, help="tên run calibration trên Langfuse")
    calibrate.add_argument("--wait", action="store_true", help="poll Managed Judge scores và chấm kết quả")
    calibrate.add_argument("--timeout", type=float, default=180.0, help="thời gian chờ tối đa (giây)")

    run = sub.add_parser("run", help="chạy kịch bản (GỌI AZURE THẬT)")
    run.add_argument("--yes", action="store_true", help="xác nhận đã được phép gọi Azure")
    run.add_argument("--suite", choices=("regression", "holdout"), default="regression")
    run.add_argument("--only", help="chỉ chạy các id này, cách nhau bằng dấu phẩy")
    run.add_argument("--trials", type=int, default=1, help="số lần chạy lặp mỗi kịch bản (>= 1)")
    run.add_argument("--local", action="store_true", help="không dùng Langfuse, in kết quả")
    run.add_argument("--db", help="tên DB eval (mặc định <mongo_db_name>_eval)")
    run.add_argument("--run-name", help="tên lần chạy (hoặc prefix khi --trials > 1)")

    report = sub.add_parser("report", help="kéo điểm từ Langfuse và tính pass@1 / pass^k")
    report.add_argument("--suite", choices=("regression", "holdout"), default="regression")
    report.add_argument("--prefix", required=True, help="tên run hoặc prefix (khớp exact hoặc <prefix>-t<n>)")
    report.add_argument("--wait", action="store_true", help="poll đến khi đủ 4 Managed Judge scores")
    report.add_argument("--timeout", type=float, default=300.0, help="thời gian chờ tối đa (giây)")
    report.add_argument("--answers-min", type=float, default=1.0, help="ngưỡng tối thiểu judge_answers_user")
    report.add_argument("--ux-min", type=float, default=3.0, help="ngưỡng tối thiểu judge_vietnamese_ux")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.command == "validate":
        return _cmd_validate(args.suite)
    if args.command == "sync":
        return _cmd_sync(args.suite)
    if args.command == "sync-evaluators":
        return _cmd_sync_evaluators(args.judge_provider, args.judge_model)
    if args.command == "calibrate":
        return _cmd_calibrate(args.run_name, args.wait, args.timeout)
    if args.command == "report":
        return _cmd_report(
            suite=args.suite,
            prefix=args.prefix,
            wait=args.wait,
            timeout=args.timeout,
            answers_min=args.answers_min,
            ux_min=args.ux_min,
        )

    if not args.yes:
        sys.exit("`run` gọi Azure OpenAI thật. Thêm --yes khi chủ dự án đã đồng ý (CONTEXT.md quyết định 7).")
    if args.trials < 1:
        sys.exit("--trials phải >= 1")

    scenarios = load_scenarios(suite=args.suite)
    service_errors = validate_service_names(scenarios, _known_services())
    if service_errors:
        sys.exit("Tên dịch vụ không hợp lệ:\n" + "\n".join(service_errors))
    picked = _pick(scenarios, args.only)
    eval_db = _use_eval_db(args.db)
    print(f"DB eval: {eval_db} — xoá sạch trước mỗi kịch bản; {len(picked)} kịch bản; {args.trials} trial")
    if args.local:
        return asyncio.run(_run_local(picked, args.trials))
    return _run_langfuse(
        scenarios,
        picked,
        suite=args.suite,
        run_name=args.run_name,
        trials=args.trials,
    )


if __name__ == "__main__":
    sys.exit(main())
