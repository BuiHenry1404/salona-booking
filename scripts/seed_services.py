"""Nạp danh mục dịch vụ mock vào collection `services`. Chạy lại nhiều lần an
toàn (upsert theo `(category, name)`; mặc định chỉ chèn mới, truyền
`--overwrite` để ghi đè thông tin từ JSON).

    PYTHONPATH=. python scripts/seed_services.py [--overwrite]

Dữ liệu sai (ví dụ `duration_minutes` không phải bội số 15) thoát mã khác 0 và
KHÔNG ghi gì — validate toàn bộ trước, chỉ kết nối Mongo sau khi dữ liệu sạch.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from app.core.config import settings
from app.infrastructure.database import (
    create_mongodb_connection,
    ensure_indexes,
    verify_service_schema_migrated,
)
from app.models.service import Service
from app.services.service_catalog import ServiceCatalogService

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "mock" / "services.json"


async def main(overwrite: bool = False) -> None:
    try:
        raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        services = [Service(**row) for row in raw]
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        print(f"Dữ liệu dịch vụ sai, không ghi gì: {exc}", file=sys.stderr)
        sys.exit(1)

    conn = await create_mongodb_connection(str(settings.mongo_uri), settings.mongo_db_name)
    db = conn.get_database()
    try:
        await verify_service_schema_migrated(db)
        await ensure_indexes(db)

        catalog = ServiceCatalogService(db)
        seeded = await catalog.upsert_many(services, overwrite=overwrite)
        print(f"Đã nạp {len(seeded)} dịch vụ")

        if not await catalog.refresh_cache():
            print(
                "CẢNH BÁO: không ghi được bản nhớ Redis — giá mới có thể còn "
                "hiển thị bản cũ tối đa 10 phút (TTL cache)",
                file=sys.stderr,
            )
    finally:
        await conn.disconnect()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Nạp danh mục dịch vụ mock")
    parser.add_argument("--overwrite", action="store_true", help="Ghi đè dịch vụ đã có từ JSON")
    asyncio.run(main(overwrite=parser.parse_args().overwrite))
