import json
from collections.abc import Sequence
from typing import Literal, Optional

from motor.motor_asyncio import AsyncIOMotorDatabase

from app.core.config import settings
from app.core.errors import ServiceUnavailableError, UnknownServiceError
from app.core.logging import get_logger
from app.core.text import normalize_for_match, strip_diacritics
from app.infrastructure.redis import cache_get_or_load, cache_refresh, distrust
from app.models.service import Service, ServiceCategory, canonical_service_id
from app.repositories.service import ServiceRepository

MatchType = Literal["full", "partial"]

SERVICES_CACHE_TTL_SECONDS = 600

logger = get_logger(__name__)


def services_cache_key(db_name: str) -> str:
    return f"services:all:{db_name}"


def _encode_services(services: list[Service]) -> str:
    return json.dumps([s.model_dump(mode="json", by_alias=True) for s in services])


def _decode_services(raw: str) -> list[Service]:
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("services cache phải là list")
    return [Service(**row) for row in data]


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
        self._db_name = db.name

    async def _load_all(self) -> list[Service]:
        """Toàn bộ danh mục (gồm `active=False`) qua bản nhớ Redis 600s; nội
        dung hỏng/không phải list khiến `cache_get_or_load` tự quay về Mongo."""
        return await cache_get_or_load(
            services_cache_key(self._db_name),
            SERVICES_CACHE_TTL_SECONDS,
            self.repo.find_all,
            encode=_encode_services,
            decode=_decode_services,
        )

    async def refresh_cache(self) -> bool:
        """Đọc lại Mongo rồi ghi đè bản nhớ ngay (`cache_refresh` tự đọc lại,
        không dùng giá trị tính sẵn) — để hai lần sửa dịch vụ không theo đúng
        thứ tự vẫn luôn đọc được bản Mongo mới nhất tại lúc ghi Redis."""
        return await cache_refresh(
            services_cache_key(self._db_name), SERVICES_CACHE_TTL_SECONDS,
            self.repo.find_all, encode=_encode_services,
        )

    async def lookup_by_ids(self, ids: Sequence[str]) -> dict[str, Service]:
        """Chỉ dùng để hiển thị/tra cứu — đọc qua bản nhớ, id thiếu khỏi bản
        nhớ (hoặc cả bản nhớ lỗi) thì rơi về Mongo cho riêng các id đó, bằng
        `find_valid_by_ids` (bỏ qua dòng hỏng) chứ không phải `find_by_ids`
        nghiêm ngặt — một id hỏng không được làm mất tên các id lành khác."""
        if not ids:
            return {}
        canonical_ids = [canonical_service_id(i) for i in ids]
        try:
            cached = await self._load_all()
            by_id = {str(s.id): s for s in cached}
        except Exception as exc:
            logger.warning("service_lookup_cache_failed", error_type=type(exc).__name__)
            return await self.repo.find_valid_by_ids(canonical_ids)

        missing = [i for i in canonical_ids if i not in by_id]
        result = {i: by_id[i] for i in canonical_ids if i in by_id}
        if missing:
            result.update(await self.repo.find_valid_by_ids(missing))
        return result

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

    async def ensure_active(self, ids: Sequence[str], *, session=None) -> None:
        """Ném `ServiceUnavailableError` nếu có dịch vụ đã tắt hoặc không còn.
        Luôn đọc thẳng MongoDB: đây là bước kiểm lại ngay trước khi ghi lịch."""
        if not ids:
            return
        wanted = [canonical_service_id(s) for s in ids]
        found = await self.repo.find_valid_by_ids(wanted, session=session)
        stopped = [s for s in wanted if s not in found or not found[s].active]
        if stopped:
            raise ServiceUnavailableError([found[s].name for s in stopped if s in found])

    async def search_with_match(self, text: str) -> list[tuple[Service, MatchType]]:
        """Chỉ dịch vụ đang hoạt động; so khớp cụm từ liên tiếp theo ranh giới
        từ (0 regex), phân loại `full` (chứa trọn tên/alias) hay `partial`."""
        services = [s for s in await self._load_all() if s.active]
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
        services = [s for s in await self._load_all() if s.active]
        if category is not None:
            services = [s for s in services if s.category == category]
        return services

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
        key = services_cache_key(self._db_name)
        try:
            result = await self.repo.upsert_many(services, overwrite=overwrite)
        except Exception:
            # Lỗi THƯỜNG giữa chừng — Mongo ở trạng thái không chắc, nhưng
            # DÒNG ĐÃ GHI xong trước khi lỗi vẫn là sự thật mới. `distrust`
            # chỉ đổi bộ nhớ của TIẾN TRÌNH NÀY — nếu đây là một script chạy
            # riêng (`seed_services.py`), app đang chạy vẫn giữ token CŨ của
            # chính nó và không hề biết gì về việc này. Gọi `refresh_cache()`
            # ở đây GHI ĐÈ Redis bằng token của TIẾN TRÌNH NÀY — bất kỳ tiến
            # trình nào khác đọc khoá này sau đó sẽ thấy token lạ, coi là
            # cache miss, và tự đọc lại Mongo — nhờ vậy dòng vừa ghi hiện ra
            # ngay cả ở tiến trình khác, không phải đợi hết TTL.
            distrust(key)
            try:
                await self.refresh_cache()
            except Exception as exc:
                logger.warning(
                    "service_cache_refresh_failed", error_type=type(exc).__name__
                )
            raise
        except BaseException:
            # Bị huỷ giữa chừng (CancelledError) — import có thể ĐÃ GHI được
            # một phần trước khi huỷ, nên chỉ bỏ xác nhận (`distrust`), KHÔNG
            # gọi `refresh_cache()`: một tiến trình app đang chạy có thể vẫn
            # thấy giá CŨ tới hết TTL (`SERVICES_CACHE_TTL_SECONDS`, 10 phút);
            # chạy lại import sẽ tự sửa.
            distrust(key)
            raise
        try:
            await self.refresh_cache()
        except Exception as exc:
            logger.warning(
                "service_cache_refresh_failed", error_type=type(exc).__name__
            )
        return result
