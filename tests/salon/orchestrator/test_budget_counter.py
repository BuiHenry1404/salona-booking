"""TDD Task 5: đếm lời gọi AI mỗi giờ bằng Redis, MongoDB là đường lùi khi
Redis không dùng được (spec §8, Global Constraints). Khoá
`quota:llm:<tên database>:<user_id>`, cửa sổ 3600s, trần test đặt 2."""
import asyncio

import pytest

from app.agents.salon.orchestrator.middleware.budget import (
    LlmBudgetExceeded,
    consume_llm_budget,
    has_llm_budget,
)
from app.core.config import settings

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
    uid = "u-counter-4"
    await consume_llm_budget(test_db, uid)
    await consume_llm_budget(test_db, uid)

    set_calls = [c for c in fake_redis.set_calls if c[0] == f"quota:llm:{test_db.name}:{uid}"]
    assert len(set_calls) == 2
    for _key, _value, ex, nx in set_calls:
        assert ex == 3600
        assert nx is True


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
