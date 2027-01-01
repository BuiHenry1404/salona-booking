"""Cache Redis cho trạng thái/giờ mở cửa tiệm (Task 11).

Quy tắc controller: cache DỮ LIỆU THÔ (document Mongo), không cache view đã
tính (`minutes_left` tính từ `busy_until` sẽ cũ dần nếu cache luôn cả nó) —
test `test_minutes_left_keeps_counting_down_while_served_from_cache` chốt
đúng quy tắc này.
"""
import asyncio
import json
from datetime import timedelta

import pytest

from app.core.clock import now_utc
from app.infrastructure import redis as redis_module
from app.infrastructure.redis import cache_set
from app.services import shop as shop_module
from app.services.shop import ShopService, shop_hours_key, shop_status_key
from tests.fake_redis import stored_payload

pytestmark = pytest.mark.asyncio


async def test_status_is_served_from_cache_within_ttl(test_db, fake_redis, monkeypatch):
    svc = ShopService(test_db)
    await svc.set_busy(30)
    fake_redis.store.clear()  # giả lập cache nguội, chỉ Mongo có dữ liệu

    calls = {"n": 0}
    real_find_one = svc.status.find_one

    async def counting_find_one(*args, **kwargs):
        calls["n"] += 1
        return await real_find_one(*args, **kwargs)

    monkeypatch.setattr(svc.status, "find_one", counting_find_one)

    await svc.get_status()
    await svc.get_status()

    assert calls["n"] == 1


async def test_hours_is_served_from_cache_within_ttl(test_db, fake_redis, monkeypatch):
    svc = ShopService(test_db)
    await svc.set_hours("09:00", "18:00", [0])
    fake_redis.store.clear()  # giả lập cache nguội, chỉ Mongo có dữ liệu

    calls = {"n": 0}
    real_find_one = svc.hours.find_one

    async def counting_find_one(*args, **kwargs):
        calls["n"] += 1
        return await real_find_one(*args, **kwargs)

    monkeypatch.setattr(svc.hours, "find_one", counting_find_one)

    await svc.get_hours()
    await svc.get_hours()

    assert calls["n"] == 1


async def test_set_busy_writes_through_new_status_without_mongo_reload(test_db, fake_redis, monkeypatch):
    """Review fix (round 1): `set_busy`/`set_free` dùng `cache_refresh` (đọc
    LẠI Mongo ngay lúc ghi Redis) thay vì ghi thẳng giá trị tự tính — nhưng
    `get_status()` NGAY SAU đó vẫn đọc được từ cache, không cần đọc lại Mongo
    một lần thứ hai."""
    svc = ShopService(test_db)

    calls = {"n": 0}
    real_find_one = svc.status.find_one

    async def counting_find_one(*args, **kwargs):
        calls["n"] += 1
        return await real_find_one(*args, **kwargs)

    monkeypatch.setattr(svc.status, "find_one", counting_find_one)

    status = await svc.set_busy(30)
    assert status.is_busy is True
    calls_after_set_busy = calls["n"]
    cached = json.loads(stored_payload(fake_redis.store[shop_status_key(test_db.name)]))
    assert cached["is_busy"] is True
    assert cached["busy_until"] is not None

    # get_status() ngay sau đó đọc được từ cache vừa ghi — không gọi thêm
    # find_one nào nữa.
    again = await svc.get_status()
    assert again.is_busy is True
    assert calls["n"] == calls_after_set_busy

    freed = await svc.set_free()
    assert freed.is_busy is False
    calls_after_set_free = calls["n"]
    cached = json.loads(stored_payload(fake_redis.store[shop_status_key(test_db.name)]))
    assert cached == {"is_busy": False, "busy_until": None}

    again_free = await svc.get_status()
    assert again_free.is_busy is False
    assert calls["n"] == calls_after_set_free


async def test_set_hours_writes_through_new_hours_without_mongo_reload(test_db, fake_redis, monkeypatch):
    svc = ShopService(test_db)

    calls = {"n": 0}
    real_find_one = svc.hours.find_one

    async def counting_find_one(*args, **kwargs):
        calls["n"] += 1
        return await real_find_one(*args, **kwargs)

    monkeypatch.setattr(svc.hours, "find_one", counting_find_one)

    await svc.set_hours("09:00", "18:00", [0])
    calls_after_first_set = calls["n"]
    cached = json.loads(stored_payload(fake_redis.store[shop_hours_key(test_db.name)]))
    assert cached == {"open_time": "09:00", "close_time": "18:00", "closed_days": [0]}

    hours = await svc.get_hours()
    assert hours.open_time == "09:00"
    assert calls["n"] == calls_after_first_set

    await svc.set_hours("10:00", "17:00", [1])
    calls_after_second_set = calls["n"]
    hours = await svc.get_hours()
    assert hours.open_time == "10:00"
    assert calls["n"] == calls_after_second_set


async def test_admin_write_landing_last_wins_over_a_stale_concurrent_load(test_db, fake_redis):
    """`set_busy` dùng `cache_refresh` (Task 3 review round 1): đọc LẠI Mongo
    ngay lúc ghi Redis, không dùng giá trị tự tính sẵn. Một bản đọc CŨ
    (`cache_set` trực tiếp, mô phỏng một `get_status()` khác đọc Mongo lúc
    tiệm còn rảnh rồi tự ghi cache) hoàn tất TRƯỚC `set_busy()` không còn là
    "thắng nhờ tới sau cùng" nữa — `set_busy()` LUÔN đọc đúng Mongo mới nhất
    tại thời điểm nó ghi, nên cache luôn đúng bất kể thứ tự."""
    svc = ShopService(test_db)
    stale_raw = {"is_busy": False, "busy_until": None}
    # Bản đọc cũ (từ trước khi set_busy chạy) "hoàn tất" và tự ghi cache trước.
    await cache_set(shop_status_key(test_db.name), stale_raw, 30, encode=json.dumps)

    status = await svc.set_busy(30)  # ghi Mongo rồi cache_refresh đọc lại Mongo

    assert status.is_busy is True
    cached = json.loads(stored_payload(fake_redis.store[shop_status_key(test_db.name)]))
    assert cached["is_busy"] is True
    assert cached["busy_until"] is not None

    read_back = await svc.get_status()
    assert read_back.is_busy is True


async def test_write_through_redis_error_does_not_raise(test_db, fake_redis):
    """Lỗi Redis lúc ghi thẳng (sau khi Mongo đã ghi xong) chỉ đáng một dòng
    warning — `set_busy` vẫn phải trả view đúng, không ném lỗi ra ngoài."""
    fake_redis.fail = True
    svc = ShopService(test_db)

    status = await svc.set_busy(30)

    assert status.is_busy is True
    assert 28 <= status.minutes_left <= 30


async def test_cache_backend_error_reads_mongo(test_db, fake_redis):
    svc = ShopService(test_db)
    await svc.set_busy(45)
    fake_redis.fail = True

    status = await svc.get_status()

    assert status.is_busy is True
    assert status.minutes_left is not None


async def test_minutes_left_keeps_counting_down_while_served_from_cache(
    test_db, fake_redis, monkeypatch
):
    """Cache RAW busy_until, không cache ShopStatusView — minutes_left tính
    lại từ đồng hồ hiện tại mỗi lần đọc, kể cả khi đọc từ cache."""
    svc = ShopService(test_db)
    base = now_utc()
    monkeypatch.setattr(shop_module, "now_utc", lambda: base)
    await svc.set_busy(30)

    first = await svc.get_status()
    assert first.minutes_left == 30

    later = base + timedelta(minutes=10)
    monkeypatch.setattr(shop_module, "now_utc", lambda: later)
    second = await svc.get_status()

    assert second.minutes_left == 20
    assert second.is_busy is True


async def test_redis_disabled_behaves_like_today(test_db, monkeypatch):
    monkeypatch.setattr(redis_module, "get_redis", lambda: None)
    svc = ShopService(test_db)

    await svc.set_busy(30)
    status = await svc.get_status()

    assert status.is_busy is True
    assert 28 <= status.minutes_left <= 30


async def test_shop_cache_is_scoped_by_database(test_db, fake_redis):
    """Khoá cache theo tên database — script chạy trên database khác (vd.
    `evals/runner.py`) không đổi trạng thái tiệm thật."""
    db_a = test_db.client[f"{test_db.name}_a"]
    db_b = test_db.client[f"{test_db.name}_b"]
    try:
        svc_a = ShopService(db_a)
        svc_b = ShopService(db_b)

        await svc_a.set_busy(30)
        status_b = await svc_b.get_status()

        assert status_b.is_busy is False
    finally:
        await test_db.client.drop_database(db_a.name)
        await test_db.client.drop_database(db_b.name)


async def test_mongo_write_cancelled_inside_update_one_distrusts_the_key(
    test_db, fake_redis, monkeypatch
):
    """Ruling B (Task 3 review round 1), siết lại ở review round 2 (finding
    2): bản cũ của test này mock hẳn `update_one` nên Mongo KHÔNG BAO GIỜ đổi
    — test đó qua kể cả khi `distrust()` là no-op, vì bản "rảnh" cũ và Mongo
    thật (chưa ai sửa) tình cờ khớp nhau. Ở đây Mongo THẬT SỰ ghi "bận" xong
    rồi coroutine mới bị cancel — chỉ `distrust()` hoạt động đúng mới khiến
    lần đọc sau thấy "bận" thay vì bản "rảnh" cũ còn xác nhận trong Redis."""
    svc = ShopService(test_db)
    await svc.set_free()  # có một bản cache "rảnh" đã xác nhận trong Redis

    real_update_one = svc.status.update_one

    async def commits_then_cancels(*args, **kwargs):
        await real_update_one(*args, **kwargs)  # Mongo THẬT SỰ ghi "bận" xong
        raise asyncio.CancelledError()  # nhưng coroutine bị huỷ NGAY SAU ĐÓ

    monkeypatch.setattr(svc.status, "update_one", commits_then_cancels)

    with pytest.raises(asyncio.CancelledError):
        await svc.set_busy(30)

    # Mongo ĐÃ ghi "bận" — khoá phải hết được xác nhận để lần đọc sau thấy
    # đúng, không phải bản "rảnh" cũ còn xác nhận trong Redis.
    status = await svc.get_status()
    assert status.is_busy is True
