"""Bản nhớ Redis cho danh mục dịch vụ — mọi đường chỉ hiển thị tên/tra cứu đi
qua `_load_all`, đường kiểm tra trước khi tạo đề xuất và ghi lịch vẫn đọc
thẳng Mongo (`get_many`, `duration_for`, ...)."""
import json

import pytest

from app.core.errors import UnknownServiceError
from app.infrastructure import redis as redis_module
from app.models.service import Service
from app.repositories.service import ServiceRepository
from app.services.service_catalog import ServiceCatalogService, services_cache_key

pytestmark = pytest.mark.asyncio


def gel(price=150000, active=True):
    return Service(
        category="nail", name="Sơn gel", price_min=price, price_max=price,
        duration_minutes=60, active=active,
    )


def _haircut(price=100000):
    return Service(
        category="toc", name="Cắt tóc", price_min=price, price_max=price,
        duration_minutes=30,
    )


def _nail_art(active=False):
    return Service(
        category="nail", name="Đắp bột", price_min=300000, price_max=300000,
        duration_minutes=90, active=active,
    )


def count_find(monkeypatch):
    """Bọc các hàm đọc Mongo của `ServiceRepository` để đếm số lần gọi, dưới
    đúng 3 khoá mà brief đã chốt. `find_valid_by_ids` (phiên bản khoan dung
    của `find_by_ids`, dùng trong `lookup_by_ids`) được tính GỘP vào khoá
    `find_by_ids` — khác hàm Python nhưng cùng một lượt đọc Mongo qua id, nên
    số đó phải phản ánh đúng mọi lượt đọc kiểu này, không chỉ đường nghiêm
    ngặt."""
    calls = {"find_all": 0, "find_by_ids": 0, "find_by_service_id": 0}
    counted_as = {
        "find_all": "find_all",
        "find_by_ids": "find_by_ids",
        "find_valid_by_ids": "find_by_ids",
        "find_by_service_id": "find_by_service_id",
    }
    for name, key in counted_as.items():
        real = getattr(ServiceRepository, name)

        def _wrap(real_fn, key):
            async def _counting(self, *args, **kwargs):
                calls[key] += 1
                return await real_fn(self, *args, **kwargs)
            return _counting

        monkeypatch.setattr(ServiceRepository, name, _wrap(real, key))
    return calls


@pytest.fixture
async def catalog(test_db, fake_redis):
    """`fake_redis` phải là tham số TRỰC TIẾP (không chỉ ở test) để fixture
    này chạy sau khi `get_redis` đã được monkeypatch — nếu không, `upsert_many`
    dưới đây thấy Redis "tắt" (chưa patch) và không làm ấm được bản nhớ."""
    svc = ServiceCatalogService(test_db)
    svc._test_ids = await svc.upsert_many([gel(), _haircut(), _nail_art()])
    return svc


@pytest.fixture
def ids(catalog):
    return catalog._test_ids


async def test_ten_price_questions_read_mongo_once(test_db, catalog, fake_redis, monkeypatch):
    fake_redis.store.clear()
    calls = count_find(monkeypatch)
    for _ in range(10):
        assert [s.name for s in await catalog.search("sơn gel")] == ["Sơn gel"]
    assert calls == {"find_all": 1, "find_by_ids": 0, "find_by_service_id": 0}
    assert fake_redis.set_calls[-1][0] == services_cache_key(test_db.name)
    assert fake_redis.set_calls[-1][2] == 600


async def test_list_from_cache_matches_mongo_and_hides_inactive(catalog, fake_redis):
    await catalog.list()
    assert await catalog.list() == await catalog.repo.find_active()
    assert [s.name for s in await catalog.list("nail")] == ["Sơn gel"]


async def test_overwrite_replaces_cached_price_immediately(catalog, fake_redis):
    [old] = await catalog.search("sơn gel")
    await catalog.upsert_many([gel(price=180000)], overwrite=True)
    [new] = await catalog.search("sơn gel")
    assert (new.id, new.price_min) == (old.id, 180000)


async def test_lookup_keeps_inactive_service_names(catalog, fake_redis, ids, monkeypatch):
    calls = count_find(monkeypatch)
    assert (await catalog.lookup_by_ids([ids["Đắp bột"]]))[ids["Đắp bột"]].name == "Đắp bột"
    assert calls == {"find_all": 0, "find_by_ids": 0, "find_by_service_id": 0}


async def test_lookup_falls_back_to_mongo_for_id_missing_from_cache(catalog, fake_redis, monkeypatch):
    await catalog.list()
    added = await catalog.repo.create({"category": "nail", "name": "Vẽ móng",
        "price_min": 50000, "price_max": 50000, "duration_minutes": 15})
    calls = count_find(monkeypatch)
    assert (await catalog.lookup_by_ids([str(added.id)]))[str(added.id)].name == "Vẽ móng"
    assert calls["find_by_ids"] == 1


async def test_lookup_accepts_uppercase_id_and_ignores_invalid(catalog, fake_redis, ids, monkeypatch):
    calls = count_find(monkeypatch)
    found = await catalog.lookup_by_ids([ids["Sơn gel"].upper(), "khong-phai-id"])
    assert list(found) == [ids["Sơn gel"]]
    # "Sơn gel" (canonicalised) vẫn ra từ bản nhớ, không chạm Mongo; "khong-phai-id"
    # không khớp cache nên vẫn gọi `find_valid_by_ids` cho riêng id lạ đó (dù
    # bản thân hàm đó lọc id không hợp lệ trước khi thật sự hỏi Mongo).
    assert calls == {"find_all": 0, "find_by_ids": 1, "find_by_service_id": 0}


async def test_lookup_by_ids_empty_list_skips_redis_and_mongo(catalog, fake_redis, monkeypatch):
    calls = count_find(monkeypatch)
    fake_redis.get_calls.clear()
    assert await catalog.lookup_by_ids([]) == {}
    assert fake_redis.get_calls == []
    assert calls == {"find_all": 0, "find_by_ids": 0, "find_by_service_id": 0}


async def test_lookup_skips_invalid_row_but_keeps_good_names_cache_warm(catalog, fake_redis, ids):
    bad = await catalog.repo.collection.insert_one({
        "category": "nail", "name": "Dòng hỏng", "aliases": [],
        "price_min": 10000, "price_max": 10000, "duration_minutes": 7,
        "active": False,
    })
    bad_id = str(bad.inserted_id)

    found = await catalog.lookup_by_ids([ids["Sơn gel"], bad_id])

    assert found[ids["Sơn gel"]].name == "Sơn gel"
    assert bad_id not in found


async def test_lookup_skips_invalid_row_when_load_all_fails(catalog, fake_redis, ids, monkeypatch):
    bad = await catalog.repo.collection.insert_one({
        "category": "nail", "name": "Dòng hỏng", "aliases": [],
        "price_min": 10000, "price_max": 10000, "duration_minutes": 7,
        "active": False,
    })
    bad_id = str(bad.inserted_id)

    async def _boom(self, *args, **kwargs):
        raise RuntimeError("mongo lỗi")

    monkeypatch.setattr(ServiceRepository, "find_all", _boom)

    found = await catalog.lookup_by_ids([ids["Sơn gel"], bad_id])

    assert found[ids["Sơn gel"]].name == "Sơn gel"
    assert bad_id not in found


@pytest.mark.parametrize("raw", ["{hỏng", '[{"name": "thiếu trường"}]', "null"])
async def test_bad_cache_content_reads_mongo(test_db, catalog, fake_redis, raw):
    fake_redis.store[services_cache_key(test_db.name)] = raw
    assert len(await catalog.list()) == 2


async def test_redis_down_reads_mongo(catalog, fake_redis):
    fake_redis.fail = True
    assert len(await catalog.list()) == 2
    await catalog.upsert_many([gel(price=190000)], overwrite=True)
    assert (await catalog.search("sơn gel"))[0].price_min == 190000


async def test_empty_catalog_is_replaced_after_seed(test_db, fake_redis):
    svc = ServiceCatalogService(test_db)
    assert await svc.list() == []
    await svc.upsert_many([gel()])
    assert [s.name for s in await svc.list()] == ["Sơn gel"]


async def test_booking_reads_ignore_stale_cache(catalog, fake_redis, ids):
    await catalog.list()
    await catalog.repo.update(ids["Sơn gel"], {"active": False})
    with pytest.raises(UnknownServiceError):
        await catalog.duration_for([ids["Sơn gel"]])


async def test_one_bad_row_does_not_hide_the_others(test_db, catalog, fake_redis, ids):
    """Một dòng Mongo hỏng (không dựng được `Service`) không được làm mất tên
    của mọi dịch vụ khác — `find_all` bỏ qua dòng hỏng, không ném."""
    await catalog.repo.collection.insert_one({
        "category": "nail", "name": "Dòng hỏng", "aliases": [],
        "price_min": 10000, "price_max": 10000, "duration_minutes": 7,
        "active": False,
    })
    fake_redis.store.clear()

    names = {s.name for s in await catalog.list()}
    assert names == {"Sơn gel", "Cắt tóc"}

    looked = await catalog.lookup_by_ids([ids["Đắp bột"]])
    assert looked[ids["Đắp bột"]].name == "Đắp bột"


async def test_partial_upsert_failure_still_refreshes_the_written_row(catalog, fake_redis, monkeypatch):
    """Dòng đầu ghi xong, dòng sau ném lỗi giữa chừng: lỗi gốc phải nổi lên
    (không bị `finally`/`refresh_cache` che), nhưng bản nhớ vẫn phải được làm
    mới với dòng ĐÃ ghi — đọc lại sau đó thấy giá mới của dòng đó."""
    real_find_one_and_update = catalog.repo.collection.find_one_and_update
    calls = {"n": 0}

    async def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("mongo lỗi giữa chừng")
        return await real_find_one_and_update(*args, **kwargs)

    monkeypatch.setattr(catalog.repo.collection, "find_one_and_update", flaky)

    with pytest.raises(RuntimeError):
        await catalog.upsert_many([gel(price=200000), _haircut(price=120000)], overwrite=True)

    [cached_gel] = await catalog.search("sơn gel")
    assert cached_gel.price_min == 200000


async def test_partial_upsert_failure_is_visible_to_another_process(
    catalog, fake_redis, monkeypatch
):
    """`distrust()` chỉ đổi bộ nhớ của TIẾN TRÌNH NÀY. Nếu
    `seed_services.py --overwrite` (một tiến trình khác)
    thất bại giữa chừng, tiến trình APP đang chạy vẫn giữ token xác nhận CŨ
    của chính nó, không hề hay biết — nếu script chỉ gọi `distrust()` mà
    không ghi gì vào Redis, app có thể phục vụ giá CŨ tới hết TTL dù dòng mới
    đã nằm trong Mongo. `upsert_many` phải gọi thêm `refresh_cache()` sau
    `distrust()` với lỗi thường — thao tác đó GHI ĐÈ Redis bằng token của
    SCRIPT, khiến app (token khác) coi lần đọc sau là cache miss và tự đọc
    lại Mongo, không cần biết gì về script.

    Mô phỏng "hai tiến trình" bằng cách tráo `_PROCESS_ID`/`_confirmed`/
    `_key_version` của `app.infrastructure.redis` — chỉ Redis giả (`fake_redis`)
    là CHUNG giữa hai "tiến trình", đúng như Redis thật."""
    await catalog.list()  # "app" đã đọc ấm, xác nhận bằng token của chính nó

    real_find_one_and_update = catalog.repo.collection.find_one_and_update
    calls = {"n": 0}

    async def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("mongo lỗi giữa chừng")
        return await real_find_one_and_update(*args, **kwargs)

    monkeypatch.setattr(catalog.repo.collection, "find_one_and_update", flaky)

    app_process_id = redis_module._PROCESS_ID
    app_confirmed = dict(redis_module._confirmed)
    app_key_version = dict(redis_module._key_version)
    redis_module._PROCESS_ID = "script-process"
    redis_module._confirmed = {}
    redis_module._key_version = {}
    try:
        with pytest.raises(RuntimeError):
            await catalog.upsert_many(
                [gel(price=777000), _haircut(price=999000)], overwrite=True
            )
    finally:
        redis_module._PROCESS_ID = app_process_id
        redis_module._confirmed = app_confirmed
        redis_module._key_version = app_key_version

    # "App" vẫn tưởng khoá của nó còn xác nhận (script không đổi gì trong bộ
    # nhớ của app) — nhưng Redis giờ mang token của script, nên app phải miss
    # và đọc lại Mongo, thấy đúng dòng script vừa ghi được.
    [cached_gel] = await catalog.search("sơn gel")
    assert cached_gel.price_min == 777000


async def test_lookup_survives_a_failing_catalogue_load(catalog, fake_redis, ids, monkeypatch):
    async def _boom(self, *args, **kwargs):
        raise RuntimeError("mongo lỗi")

    monkeypatch.setattr(ServiceRepository, "find_all", _boom)

    looked = await catalog.lookup_by_ids([ids["Sơn gel"]])
    assert looked[ids["Sơn gel"]].name == "Sơn gel"


async def test_lookup_cache_failure_logs_error_type_only(catalog, fake_redis, ids, monkeypatch):
    secret = "chi tiết nhạy cảm không được lộ ra log"
    fake_redis.store.clear()  # ép cache miss để `loader()` (bị boom) thật sự chạy

    async def _boom(self, *args, **kwargs):
        raise RuntimeError(secret)

    monkeypatch.setattr(ServiceRepository, "find_all", _boom)

    class _RecordingLogger:
        def __init__(self):
            self.calls = []

        def warning(self, event, **kwargs):
            self.calls.append((event, kwargs))

    recorder = _RecordingLogger()
    from app.services import service_catalog as service_catalog_module

    monkeypatch.setattr(service_catalog_module, "logger", recorder)

    await catalog.lookup_by_ids([ids["Sơn gel"]])

    assert recorder.calls
    for event, kwargs in recorder.calls:
        assert secret not in event
        assert secret not in repr(kwargs)
        assert "error_type" in kwargs
        assert "error" not in kwargs


async def test_service_tools_read_catalog_once(test_db, catalog, fake_redis, monkeypatch, ids):
    from app.agents.salon.subagents.dispatch import RunContext
    from app.agents.salon.subagents.service.tools import make_service_tools
    from tests.salon.subagents import a_user

    fake_redis.store.clear()
    calls = count_find(monkeypatch)
    user = await a_user(test_db)
    ctx = RunContext(test_db, user, "Search catalog")
    tools = {t.name: t for t in await make_service_tools(ctx)}
    await tools["search_services"].ainvoke({"query": "sơn gel"})
    await tools["get_service"].ainvoke({"service_id": ids["Sơn gel"]})
    await tools["list_services"].ainvoke({})
    assert calls == {"find_all": 1, "find_by_ids": 0, "find_by_service_id": 0}


async def test_get_service_hides_inactive(test_db, catalog, fake_redis, ids):
    from app.agents.salon.subagents.dispatch import RunContext
    from app.agents.salon.subagents.service.tools import make_service_tools
    from tests.salon.subagents import a_user

    user = await a_user(test_db)
    ctx = RunContext(test_db, user, "Search catalog")
    tools = {t.name: t for t in await make_service_tools(ctx)}
    get_service = tools["get_service"]

    await catalog.upsert_many([gel(active=False)], overwrite=True)

    out = json.loads(await get_service.ainvoke({"service_id": ids["Sơn gel"]}))
    assert out == {"error": "service_not_found"}


async def test_describe_appointments_reads_catalog_cache_and_keeps_inactive_name(
    test_db, catalog, fake_redis, ids, monkeypatch,
):
    from app.core.clock import now_utc
    from app.models.appointment import Appointment
    from app.services.appointment import describe_appointments

    await catalog.repo.update(ids["Đắp bột"], {"active": False})
    await catalog.refresh_cache()
    await catalog.list()

    active_appt = Appointment(
        user_id="u1", user_name="A", phone="0900000000",
        start_at=now_utc(), duration_minutes=60, service_ids=[ids["Sơn gel"]],
    )
    inactive_appt = Appointment(
        user_id="u1", user_name="A", phone="0900000000",
        start_at=now_utc(), duration_minutes=90, service_ids=[ids["Đắp bột"]],
    )

    calls = count_find(monkeypatch)
    details = await describe_appointments(catalog, [active_appt, inactive_appt])
    assert {r.name for d in details for r in d.services} == {"Sơn gel", "Đắp bột"}
    details = await describe_appointments(catalog, [active_appt, inactive_appt])
    assert {r.name for d in details for r in d.services} == {"Sơn gel", "Đắp bột"}
    assert calls == {"find_all": 0, "find_by_ids": 0, "find_by_service_id": 0}

    await catalog.repo.update(ids["Sơn gel"], {"name": "Sơn gel cao cấp"})
    await catalog.refresh_cache()
    calls_after_refresh = dict(calls)
    details = await describe_appointments(catalog, [active_appt, inactive_appt])
    assert {r.name for d in details for r in d.services} == {"Sơn gel cao cấp", "Đắp bột"}
    assert calls == calls_after_refresh


async def test_resolve_service_names_uses_catalog_cache(test_db, catalog, fake_redis, ids, monkeypatch):
    from app.core.clock import now_utc
    from app.models.proposal import Proposal
    from app.services.proposal import ProposalService

    await catalog.list()
    now = now_utc()
    proposal = Proposal(
        user_id="u1", kind="book", start_at=now, duration_minutes=60,
        service_ids=[ids["Sơn gel"]], expires_at=now,
    )

    calls = count_find(monkeypatch)
    names = await ProposalService(test_db).resolve_service_names(proposal)
    assert names == ["Sơn gel"]
    assert calls["find_by_ids"] == 0


async def test_grounding_display_uses_cache_while_validation_reads_mongo(
    test_db, catalog, fake_redis, ids, monkeypatch,
):
    from app.agents.salon.booking import grounding
    from app.services.appointment import AppointmentService

    await catalog.list()
    appts = AppointmentService(test_db)
    await catalog.repo.update(ids["Sơn gel"], {"active": False})

    calls = count_find(monkeypatch)
    names = await grounding.service_names(appts, [ids["Sơn gel"]])
    assert names == ["Sơn gel"]
    assert calls["find_by_ids"] == 0

    refused = await grounding.check_service_grounding(
        appts, turn_id="t1", kind="book", sids=[ids["Sơn gel"]],
        moment=None, target_id=None, target_appt=None, active_rev=None,
        recent=[], current_only=[], messages=[],
    )
    assert refused is not None
    content, _artifact = refused
    assert content["error"] == "unknown_service"
    assert calls["find_by_ids"] == 1


async def test_refresh_cache_returns_false_without_redis_url(test_db):
    """`_no_real_redis` (autouse) đã đặt `settings.redis_url = None` — đúng
    tình huống `seed_services.py` chạy từ máy host, không tới được Redis
    trong mạng compose."""
    assert await ServiceCatalogService(test_db).refresh_cache() is False


async def test_refresh_cache_returns_false_when_redis_down(test_db, fake_redis):
    fake_redis.fail = True
    assert await ServiceCatalogService(test_db).refresh_cache() is False


async def test_refresh_cache_returns_true_when_redis_up(test_db, fake_redis):
    assert await ServiceCatalogService(test_db).refresh_cache() is True
