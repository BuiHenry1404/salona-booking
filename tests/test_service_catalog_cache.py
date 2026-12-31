"""Bản nhớ Redis cho danh mục dịch vụ (Task 1) — mọi đường chỉ hiển thị
tên/tra cứu đi qua `_load_all`, đường kiểm tra trước khi tạo đề xuất và ghi
lịch vẫn đọc thẳng Mongo (`get_many`, `duration_for`, ...)."""
import pytest

from app.core.errors import UnknownServiceError
from app.models.service import Service
from app.repositories.service import ServiceRepository
from app.services.service_catalog import ServiceCatalogService, services_cache_key

pytestmark = pytest.mark.asyncio


def gel(price=150000):
    return Service(
        category="nail", name="Sơn gel", price_min=price, price_max=price,
        duration_minutes=60,
    )


def _haircut():
    return Service(
        category="toc", name="Cắt tóc", price_min=100000, price_max=100000,
        duration_minutes=30,
    )


def _nail_art(active=False):
    return Service(
        category="nail", name="Đắp bột", price_min=300000, price_max=300000,
        duration_minutes=90, active=active,
    )


def count_find(monkeypatch):
    calls = {"find_all": 0, "find_by_ids": 0, "find_by_service_id": 0}
    for name in calls:
        real = getattr(ServiceRepository, name)

        def _wrap(real_fn):
            async def _counting(self, *args, **kwargs):
                calls[real_fn.__name__] += 1
                return await real_fn(self, *args, **kwargs)
            return _counting

        monkeypatch.setattr(ServiceRepository, name, _wrap(real))
    return calls


@pytest.fixture
async def catalog(test_db):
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


async def test_lookup_keeps_inactive_service_names(catalog, fake_redis, ids):
    assert (await catalog.lookup_by_ids([ids["Đắp bột"]]))[ids["Đắp bột"]].name == "Đắp bột"


async def test_lookup_falls_back_to_mongo_for_id_missing_from_cache(catalog, fake_redis):
    await catalog.list()
    added = await catalog.repo.create({"category": "nail", "name": "Vẽ móng",
        "price_min": 50000, "price_max": 50000, "duration_minutes": 15})
    assert (await catalog.lookup_by_ids([str(added.id)]))[str(added.id)].name == "Vẽ móng"


async def test_lookup_accepts_uppercase_id_and_ignores_invalid(catalog, fake_redis, ids):
    found = await catalog.lookup_by_ids([ids["Sơn gel"].upper(), "khong-phai-id"])
    assert list(found) == [ids["Sơn gel"]]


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


async def test_lookup_survives_a_failing_catalogue_load(catalog, fake_redis, ids, monkeypatch):
    async def _boom(self, *args, **kwargs):
        raise RuntimeError("mongo lỗi")

    monkeypatch.setattr(ServiceRepository, "find_all", _boom)

    looked = await catalog.lookup_by_ids([ids["Sơn gel"]])
    assert looked[ids["Sơn gel"]].name == "Sơn gel"
