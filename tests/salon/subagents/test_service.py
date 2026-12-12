"""TDD cho agent Dịch vụ & giá (Task 17, spec §3.1, §4.1, §6): tool CHỈ ĐỌC
danh mục, enum `get_service` là id ĐANG HOẠT ĐỘNG dựng mỗi lần gọi, `ServiceFact`
mang giá / thời lượng CODE đọc lại từ danh mục (không từ chữ model, không từ
số trong ToolMessage), dịch vụ chưa rõ → `need_info` mở phiên với ứng viên.

Model là `scripted` (không Azure); Mongo thật, danh mục mock thật.
"""
from __future__ import annotations

import json

from langchain_core.utils.function_calling import convert_to_openai_tool

from app.agents.salon.subagents.dispatch import RunContext
from app.agents.salon.subagents.service.tools import make_service_tools
from app.models.service import Service
from app.services.service_catalog import ServiceCatalogService
from tests.salon.subagents import a_user, seed_mock_catalogue


async def _tools(db, user):
    return {t.name: t for t in await make_service_tools(RunContext(db, user, "Search catalog"))}


async def test_get_service_enum_is_the_active_catalogue(test_db):
    ids = await seed_mock_catalogue(test_db)
    inactive_ids = await ServiceCatalogService(test_db).upsert_many([
        Service(slug="toc-cu", category="toc", name="Duỗi kiểu cũ", price_min=100000,
                price_max=100000, duration_minutes=60, active=False),
    ])
    user = await a_user(test_db)
    tools = await _tools(test_db, user)
    active = {str(service.id) for service in await ServiceCatalogService(test_db).list()}

    schema = convert_to_openai_tool(tools["get_service"])["function"]["parameters"]
    assert set(schema["properties"]["service_id"]["enum"]) == active
    assert inactive_ids["toc-cu"] not in active

    payload = json.loads(await tools["get_service"].ainvoke({"service_id": ids["toc-nhuom"]}))
    assert payload["service"]["id"] == ids["toc-nhuom"]
    listed = json.loads(await tools["list_services"].ainvoke({"category": "toc"}))
    assert listed["services"] and {s["category"] for s in listed["services"]} == {"toc"}
    found = json.loads(await tools["search_services"].ainvoke({"query": "không có dịch vụ này"}))
    assert found == {"query": "không có dịch vụ này", "services": []}


async def test_empty_catalogue_has_no_get_service(test_db):
    user = await a_user(test_db)
    tools = await _tools(test_db, user)
    assert set(tools) == {"search_services", "list_services"}
