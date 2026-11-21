"""Bộ eval hội thoại trên Langfuse. Xem `evals/README.md`.

    PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py validate
    PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py sync
    PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes [--only ID,ID] [--run-name TÊN]
    PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes --local [--only ID,ID]

`validate` và `sync` KHÔNG gọi model. `run` gọi Azure OpenAI thật cho mọi lượt
gõ chữ — CONTEXT.md quyết định 7: chỉ chạy khi chủ dự án đồng ý, nên bắt buộc
`--yes`. `run` dùng DB eval riêng (mặc định `<mongo_db_name>_eval`), xoá sạch
DB đó trước MỖI kịch bản, và từ chối chạy nếu tên DB eval trùng DB dev.
`--local` chạy không cần Langfuse, in kết quả ra màn hình.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any, Optional

from app.core.config import settings
from evals.scenarios import Scenario, load_scenarios

_db: Any = None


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


def _database():
    """Motor client tạo lười, trong event loop đang chạy task."""
    global _db
    if _db is None:
        from motor.motor_asyncio import AsyncIOMotorClient
        _db = AsyncIOMotorClient(str(settings.mongo_uri), tz_aware=True)[settings.mongo_db_name]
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


async def _run_local(scenarios: list[Scenario]) -> int:
    from evals.runner import run_scenario
    passed = 0
    for scenario in scenarios:
        output = (await run_scenario(_database(), scenario)).to_output()
        _print_run(output)
        passed += output["passed"]
    print(f"\n{passed}/{len(scenarios)} kịch bản đạt")
    return 0 if passed == len(scenarios) else 1


def _run_langfuse(scenarios: list[Scenario], run_name: Optional[str]) -> int:
    from evals.langfuse_sync import (
        DATASET_NAME, item_evaluator, item_id, run_evaluator, scenario_of, sync_dataset)
    from evals.runner import run_scenario

    client = _langfuse()
    sync_dataset(client, load_scenarios())          # chạy đúng bản đang có trong git
    wanted = {item_id(DATASET_NAME, s.id) for s in scenarios}
    items = [item for item in client.get_dataset(DATASET_NAME).items if item.id in wanted]

    async def task(*, item: Any, **_: Any) -> dict:
        output = (await run_scenario(_database(), scenario_of(item))).to_output()
        _print_run(output)
        return output

    result = client.run_experiment(
        name="salon-booking-eval",
        run_name=run_name,
        description=f"DB {settings.mongo_db_name}, model {settings.azure_openai_deployment}",
        data=items,
        task=task,
        evaluators=[item_evaluator],
        run_evaluators=[run_evaluator],
        max_concurrency=1,        # mỗi kịch bản dọn cùng một DB eval: chạy tuần tự
    )
    client.flush()
    print(result.format())
    failed = [r for r in result.item_results
              if not any(e.name == "pass" and e.value == 1 for e in r.evaluations)]
    return 0 if not failed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate", help="kiểm file kịch bản, không mạng")
    sub.add_parser("sync", help="đẩy kịch bản lên Langfuse Datasets, không gọi model")
    run = sub.add_parser("run", help="chạy kịch bản (GỌI AZURE THẬT)")
    run.add_argument("--yes", action="store_true", help="xác nhận đã được phép gọi Azure")
    run.add_argument("--only", help="chỉ chạy các id này, cách nhau bằng dấu phẩy")
    run.add_argument("--local", action="store_true", help="không dùng Langfuse, in kết quả")
    run.add_argument("--db", help="tên DB eval (mặc định <mongo_db_name>_eval)")
    run.add_argument("--run-name", help="tên lần chạy trên Langfuse")
    args = parser.parse_args()

    scenarios = load_scenarios()
    if args.command == "validate":
        for s in scenarios:
            print(f"{s.id}: {len(s.turns)} lượt — {s.title}")
        print(f"{len(scenarios)} kịch bản hợp lệ")
        return 0
    if args.command == "sync":
        from evals.langfuse_sync import sync_dataset
        client = _langfuse()
        report = sync_dataset(client, scenarios)
        client.flush()
        print(f"dataset mới: {report.created_dataset}; cập nhật {len(report.upserted)}; "
              f"lưu trữ {len(report.archived)} {report.archived or ''}")
        return 0

    if not args.yes:
        sys.exit("`run` gọi Azure OpenAI thật. Thêm --yes khi chủ dự án đã đồng ý (CONTEXT.md quyết định 7).")
    picked = _pick(scenarios, args.only)
    eval_db = _use_eval_db(args.db)
    print(f"DB eval: {eval_db} — xoá sạch trước mỗi kịch bản; {len(picked)} kịch bản")
    if args.local:
        return asyncio.run(_run_local(picked))
    return _run_langfuse(picked, args.run_name)


if __name__ == "__main__":
    sys.exit(main())
