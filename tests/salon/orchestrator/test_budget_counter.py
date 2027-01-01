"""TDD Task 5: đếm lời gọi AI mỗi giờ bằng Redis, MongoDB là đường lùi khi
Redis không dùng được (spec §8, Global Constraints). Khoá
`quota:llm:<tên database>:<user_id>`, cửa sổ 3600s, trần test đặt 2."""
import asyncio

import pytest
from redis.exceptions import ResponseError

from app.agents.salon.orchestrator.middleware.budget import (
    LlmBudgetExceeded,
    consume_llm_budget,
    has_llm_budget,
)
from app.core.config import settings
from app.infrastructure import redis as redis_module

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _cap(monkeypatch):
    monkeypatch.setattr(settings, "orch_llm_calls_per_user_per_hour", 2)


async def test_limit_is_enforced_in_redis(test_db, fake_redis):
    uid = "u-counter-1"
    await consume_llm_budget(test_db, uid)
    await consume_llm_budget(test_db, uid)
    with pytest.raises(LlmBudgetExceeded):
        await consume_llm_budget(test_db, uid)

    assert await test_db["rate_limits"].count_documents({"key": {"$regex": "^llm:user:"}}) == 0


async def test_has_budget_matches_consume(test_db, fake_redis):
    uid = "u-counter-2"
    await consume_llm_budget(test_db, uid)
    assert await has_llm_budget(test_db, uid) is True
    await consume_llm_budget(test_db, uid)
    assert await has_llm_budget(test_db, uid) is False


async def test_parallel_calls_never_pass_the_limit(test_db, fake_redis):
    uid = "u-counter-3"

    async def _try():
        try:
            await consume_llm_budget(test_db, uid)
            return True
        except LlmBudgetExceeded:
            return False

    results = await asyncio.gather(*[_try() for _ in range(10)])
    assert sum(results) == 2


async def test_counter_always_expires(test_db, fake_redis):
    """Review round 1: một lần `counter_hit` lỡ chạy INCR trước SET NX (hay
    dùng `transaction=False`) có thể tạo khoá rồi để SET NX sau đó bị chính
    khoá vừa tạo chặn — khoá tồn tại mà KHÔNG BAO GIỜ có hạn. Test này đọc
    thẳng TTL thật trong fake (không chỉ tham số của lệnh SET đầu) nên lộ
    được ca đó."""
    uid = "u-counter-4"
    key = f"quota:llm:{test_db.name}:{uid}"

    await consume_llm_budget(test_db, uid)

    assert fake_redis.ttls[key] == 3600
    assert fake_redis.pipeline_transactions[-1] is True

    # Giả lập hạn đã đếm ngược một lúc — hit sau không được gia hạn lại.
    fake_redis.ttls[key] = 10
    await consume_llm_budget(test_db, uid)
    assert fake_redis.ttls[key] == 10

    set_calls = [c for c in fake_redis.set_calls if c[0] == key]
    assert len(set_calls) == 2
    for _key, _value, ex, nx in set_calls:
        assert ex == 3600
        assert nx is True


async def test_counter_missing_ttl_is_repaired_on_next_hit(test_db, fake_redis):
    """`pipe.expire(key, window_s, nx=True)` vá một bộ đếm lỡ không có hạn
    (vd. ghi tay, hay một bug cũ) — không đổi số trả về."""
    uid = "u-counter-7"
    key = f"quota:llm:{test_db.name}:{uid}"
    fake_redis.store[key] = "1"  # khoá có sẵn, CHƯA có hạn (không ở trong ttls)
    assert key not in fake_redis.ttls

    await consume_llm_budget(test_db, uid)

    assert fake_redis.ttls[key] == 3600


async def test_counter_existing_ttl_is_kept_not_reset(test_db, fake_redis):
    uid = "u-counter-8"
    key = f"quota:llm:{test_db.name}:{uid}"
    fake_redis.store[key] = "1"
    fake_redis.ttls[key] = 42

    await consume_llm_budget(test_db, uid)

    assert fake_redis.ttls[key] == 42


async def test_corrupt_counter_falls_back_to_mongo_without_counting_as_outage(test_db, fake_redis):
    uid = "u-counter-9"
    key = f"quota:llm:{test_db.name}:{uid}"
    fake_redis.store[key] = "not-a-number"

    await consume_llm_budget(test_db, uid)

    assert redis_module._consecutive_failures == 0
    assert await test_db["rate_limits"].count_documents({"key": f"llm:user:{uid}"}) == 1


async def test_has_budget_with_corrupt_counter_falls_back_without_outage(test_db, fake_redis):
    uid = "u-counter-10"
    key = f"quota:llm:{test_db.name}:{uid}"
    fake_redis.store[key] = "not-a-number"

    assert await has_llm_budget(test_db, uid) is True
    assert redis_module._consecutive_failures == 0


async def test_counter_hit_treats_wrongtype_as_bad_data_not_outage(test_db, fake_redis, monkeypatch):
    uid = "u-counter-11"

    def _bad_incr(self, key):
        raise ResponseError("WRONGTYPE Operation against a key holding the wrong kind of value")

    monkeypatch.setattr(type(fake_redis), "_apply_incr", _bad_incr)

    await consume_llm_budget(test_db, uid)

    assert redis_module._consecutive_failures == 0
    assert await test_db["rate_limits"].count_documents({"key": f"llm:user:{uid}"}) == 1


async def test_counter_get_treats_wrongtype_as_bad_data_not_outage(test_db, fake_redis, monkeypatch):
    uid = "u-counter-12"

    async def _bad_get(key):
        raise ResponseError("WRONGTYPE Operation against a key holding the wrong kind of value")

    monkeypatch.setattr(fake_redis, "get", _bad_get)

    assert await has_llm_budget(test_db, uid) is True
    assert redis_module._consecutive_failures == 0


async def test_counter_hit_treats_unicode_decode_error_as_bad_data_not_outage(test_db, fake_redis, monkeypatch):
    uid = "u-counter-13"

    def _bad_incr(self, key):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(type(fake_redis), "_apply_incr", _bad_incr)

    await consume_llm_budget(test_db, uid)

    assert redis_module._consecutive_failures == 0
    assert await test_db["rate_limits"].count_documents({"key": f"llm:user:{uid}"}) == 1


async def test_counter_get_treats_unicode_decode_error_as_bad_data_not_outage(test_db, fake_redis, monkeypatch):
    uid = "u-counter-14"

    async def _bad_get(key):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(fake_redis, "get", _bad_get)

    assert await has_llm_budget(test_db, uid) is True
    assert redis_module._consecutive_failures == 0


async def test_redis_down_counts_in_mongo(test_db, fake_redis):
    fake_redis.fail = True
    uid = "u-counter-5"
    await consume_llm_budget(test_db, uid)
    await consume_llm_budget(test_db, uid)
    with pytest.raises(LlmBudgetExceeded):
        await consume_llm_budget(test_db, uid)

    assert await test_db["rate_limits"].count_documents({"key": f"llm:user:{uid}"}) == 2


async def test_customers_have_separate_counters(test_db, fake_redis):
    a, b = "u-counter-6a", "u-counter-6b"
    await consume_llm_budget(test_db, a)
    await consume_llm_budget(test_db, a)
    with pytest.raises(LlmBudgetExceeded):
        await consume_llm_budget(test_db, a)

    await consume_llm_budget(test_db, b)
    assert await has_llm_budget(test_db, b) is True
