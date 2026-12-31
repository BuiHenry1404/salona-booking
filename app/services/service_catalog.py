from collections.abc import Sequence
from typing import Literal, Optional

from motor.motor_asyncio import AsyncIOMotorDatabase

from app.core.config import settings
from app.core.errors import UnknownServiceError
from app.core.text import normalize_for_match, strip_diacritics
from app.models.service import Service, ServiceCategory, canonical_service_id
from app.repositories.service import ServiceRepository

MatchType = Literal["full", "partial"]

SERVICES_CACHE_TTL_SECONDS = 600


def services_cache_key(db_name: str) -> str:
    return f"services:all:{db_name}"


def _tokens(text: str) -> list[str]:
    normalized = normalize_for_match(text)
    return "".join(ch if ch.isalnum() else " " for ch in normalized).split()


def _has_diacritics(text: str) -> bool:
    return strip_diacritics(text) != text


def _contains_subseq(haystack: Sequence[str], needle: Sequence[str]) -> bool:
    n = len(needle)
    if n == 0 or n > len(haystack):
        return False
    target = list(needle)
    return any(list(haystack[i : i + n]) == target for i in range(len(haystack) - n + 1))


def _match_level(query: str, candidates: Sequence[str]) -> Optional[MatchType]:
    """So khớp cụm từ liên tiếp theo ranh giới từ (0 regex); chỉ bỏ dấu khi cả
    truy vấn không dấu và luôn quét đủ `[name, *aliases]` để `full` thắng `partial`."""
    q_toks = _tokens(query)
    if not q_toks:
        return None
    use_bare = not any(_has_diacritics(tok) for tok in q_toks)
    qq = [strip_diacritics(tok) for tok in q_toks] if use_bare else q_toks
    partial = False
    for candidate in candidates:
        c_toks = _tokens(candidate)
        if not c_toks:
            continue
        cc = [strip_diacritics(tok) for tok in c_toks] if use_bare else c_toks
        if _contains_subseq(qq, cc):
            return "full"
        if _contains_subseq(cc, qq):
            partial = True
    return "partial" if partial else None


class ServiceCatalogService:
    """Danh mục dịch vụ — mọi logic tra cứu/giá/thời lượng nằm ở đây, tool và
    REST chỉ bọc lại (AGENTS.md: mọi logic nghiệp vụ trong `app/services/`)."""

    def __init__(self, db: AsyncIOMotorDatabase):
        self.repo = ServiceRepository(db)

    async def get(self, service_id: str) -> Optional[Service]:
        """Đọc một dịch vụ kể cả đã ngừng (`active=False`)."""
        return await self.repo.find_by_service_id(service_id)

    async def get_by_name(self, name: str) -> Optional[Service]:
        return await self.repo.find_by_name(name)

    async def find_by_ids(self, ids: Sequence[str]) -> dict[str, Service]:
        """Fail-soft lookup by canonical service ids; missing ids are omitted."""
        if not ids:
            return {}
        return await self.repo.find_by_ids(ids)

    async def get_many(
        self, ids: Sequence[str], *, active_only: bool = False
    ) -> list[Service]:
        """Giữ đúng thứ tự `ids`; id lạ (hoặc đã ngừng nếu `active_only=True`)
        ném `UnknownServiceError` ngay, không âm thầm bỏ qua."""
        if not ids:
            return []
        found = await self.repo.find_by_ids(ids)
        result = []
        for service_id in ids:
            canonical = canonical_service_id(service_id)
            service = found.get(canonical)
            if service is None or (active_only and not service.active):
                raise UnknownServiceError()
            result.append(service)
        return result

    async def search_with_match(self, text: str) -> list[tuple[Service, MatchType]]:
        """Chỉ dịch vụ đang hoạt động; so khớp cụm từ liên tiếp theo ranh giới
        từ (0 regex), phân loại `full` (chứa trọn tên/alias) hay `partial`."""
        services = await self.repo.find_active()
        matched: list[tuple[Service, MatchType]] = []
        for service in services:
            level = _match_level(text, [service.name, *service.aliases])
            if level is not None:
                matched.append((service, level))
        return matched

    async def search(self, text: str) -> list[Service]:
        """Chỉ dịch vụ đang hoạt động; trả danh sách dịch vụ khớp `search_with_match`."""
        return [service for service, _ in await self.search_with_match(text)]

    async def list(self, category: Optional[ServiceCategory] = None) -> list[Service]:
        return await self.repo.find_active(category=category)

    async def duration_for(
        self, ids: Sequence[str], *, active_only: bool = True
    ) -> int:
        """Tổng thời lượng các dịch vụ; khách không nhắc dịch vụ (ids rỗng)
        thì giữ hành vi cũ — `settings.booking_slot_minutes`."""
        if not ids:
            return settings.booking_slot_minutes
        services = await self.get_many(ids, active_only=active_only)
        return sum(service.duration_minutes for service in services)

    async def price_range(self, ids: Sequence[str]) -> tuple[int, int]:
        services = await self.get_many(ids)
        return (
            sum(service.price_min for service in services),
            sum(service.price_max for service in services),
        )

    async def upsert_many(
        self, services: Sequence[Service], *, overwrite: bool = False
    ) -> dict[str, str]:
        return await self.repo.upsert_many(services, overwrite=overwrite)
