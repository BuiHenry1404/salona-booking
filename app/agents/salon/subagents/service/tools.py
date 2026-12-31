"""Read active catalog services and their current price ranges and durations."""
from __future__ import annotations

import json
from typing import Literal, Optional

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field, create_model

from app.agents.salon.subagents.dispatch import RunContext
from app.models.service import Service, ServiceCategory, canonical_service_id
from app.services.service_catalog import ServiceCatalogService


def _dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _view(service: Service) -> dict:
    """Một dịch vụ cho model: giá là KHOẢNG (VND), thời lượng tính bằng phút."""
    return {
        "id": str(service.id),
        "name": service.name,
        "category": service.category,
        "price_min": service.price_min,
        "price_max": service.price_max,
        "duration_minutes": service.duration_minutes,
    }


async def make_service_tools(ctx: RunContext) -> list[BaseTool]:
    catalog = ServiceCatalogService(ctx.db)
    active_ids = [str(service.id) for service in await catalog.list()]

    async def search_services(query: str) -> str:
        found = await catalog.search_with_match(query)
        return _dumps({
            "query": query,
            "services": [{**_view(service), "match_type": match_type} for service, match_type in found],
        })

    async def get_service(service_id: str) -> str:
        found = await catalog.lookup_by_ids([service_id])
        service = found.get(canonical_service_id(service_id))
        # Ngừng giữa lúc dựng enum và lúc gọi — coi như không có. `lookup_by_ids`
        # đọc qua bản nhớ Redis (TTL 600s): nếu danh mục bị sửa ngoài
        # `upsert_many` (vd. thẳng trong Mongo), chỗ này có thể trả trạng thái
        # cũ tới 10 phút. Vô hại vì đây chỉ để hiển thị — lúc tạo đề xuất,
        # `check_service_grounding` kiểm lại thẳng MongoDB nên dịch vụ vừa
        # ngừng vẫn bị từ chối đúng lúc.
        if service is None or not service.active:
            return _dumps({"error": "service_not_found"})
        return _dumps({"service": _view(service)})

    async def list_services(category: ServiceCategory | None = None) -> str:
        services = await catalog.list(category)
        return _dumps({"category": category, "services": [_view(s) for s in services]})

    tools: list[BaseTool] = [
        StructuredTool.from_function(
            coroutine=search_services, name="search_services",
            description=(
                "Find active services whose name or alias matches `query`, as JSON `services` (each with "
                "id, name, category, price_min, price_max in VND, duration_minutes, and match_type "
                '("full" or "partial")). Use the customer\'s own words for one service per call. '
                "An empty list means no match."),
            args_schema=create_model(
                "SearchServicesArgs", __base__=BaseModel,
                query=(str, Field(description="The service as the customer named it.")),
            ),
        ),
        StructuredTool.from_function(
            coroutine=list_services, name="list_services",
            description=(
                "Every active service, or only one category (nail or toc = hair), as JSON "
                "`services` with prices and durations. Use it when the customer asks for the "
                "price list, or when a search finds nothing."),
            args_schema=create_model(
                "ListServicesArgs", __base__=BaseModel,
                category=(Optional[ServiceCategory], Field(
                    default=None, description="nail, toc (hair), or null for all.")),
            ),
        ),
    ]
    if active_ids:
        tools.insert(1, StructuredTool.from_function(
            coroutine=get_service, name="get_service",
            description=("One service by its id (from a search or list result), as JSON `service` with price range and duration."),
            args_schema=create_model(
                "GetServiceArgs", __base__=BaseModel,
                service_id=(Literal[tuple(active_ids)], Field(
                    description="The service id, copied from a tool result.")),
            ),
        ))
    return tools
