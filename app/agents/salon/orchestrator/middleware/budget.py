"""Ngân sách lời gọi LLM theo khách (spec §3.3 hàng "Ngân sách", §8).

`BudgetMiddleware.awrap_model_call` đếm MỖI lời gọi model thật (kể cả lần thử
lại — nó nằm trong cùng, dưới `ModelRetryMiddleware`), cửa sổ 1 giờ, trần
`orch_llm_calls_per_user_per_hour`. Đếm bằng lệnh cộng số của Redis khi có,
khoá `quota:llm:<tên database>:<user_id>`; mất Redis thì đếm bằng MongoDB như
cũ, khoá `llm:user:{id}` (`LLM_KEY` dưới đây). Đã chạm trần →
`LlmBudgetExceeded`, KHÔNG gọi model; `run_turn` bắt lỗi và trả câu mẫu code.

Dùng cho Orchestrator VÀ mọi agent con (`orchestrator/tools.py` truyền vào
`run_subagent`). Lời gọi của `SummarizationMiddleware` gọi thẳng model, không
qua `wrap_model_call`, nên KHÔNG được đếm — chấp nhận (một lời gọi nén nhỏ khi
thread vượt ngưỡng).
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.core.config import settings
from app.core.errors import RateLimitedError
from app.core.logging import get_logger
from app.infrastructure.redis import counter_get, counter_hit
from app.services.rate_limit import RateLimitService

logger = get_logger(__name__)

LLM_KEY = "llm:user:{user_id}"
QUOTA_KEY = "quota:llm:{db_name}:{user_id}"
WINDOW_SECONDS = 3600


class LlmBudgetExceeded(Exception):
    """Khách đã dùng hết số lời gọi LLM trong giờ gần nhất."""


async def has_llm_budget(db: AsyncIOMotorDatabase, user_id: str) -> bool:
    """Return True if the user has remaining hourly LLM call budget."""
    current = await counter_get(QUOTA_KEY.format(db_name=db.name, user_id=user_id))
    if current is not None:
        return current < settings.orch_llm_calls_per_user_per_hour
    try:
        await RateLimitService(db).check(
            LLM_KEY.format(user_id=user_id),
            settings.orch_llm_calls_per_user_per_hour,
            WINDOW_SECONDS,
        )
    except RateLimitedError:
        return False
    return True


async def consume_llm_budget(db: AsyncIOMotorDatabase, user_id: str) -> None:
    """Enforce and record one LLM call against the user's hourly quota.

    Redis cộng số trước rồi mới so với trần, nên lời gọi bị từ chối cũng làm
    bộ đếm tăng — cố ý: cửa sổ cố định (EX) tự hết hạn, không cần bù trừ lại.
    """
    new_value = await counter_hit(QUOTA_KEY.format(db_name=db.name, user_id=user_id), WINDOW_SECONDS)
    if new_value is not None:
        if new_value > settings.orch_llm_calls_per_user_per_hour:
            raise LlmBudgetExceeded(user_id)
        return

    rl = RateLimitService(db)
    key = LLM_KEY.format(user_id=user_id)
    try:
        await rl.check(key, settings.orch_llm_calls_per_user_per_hour, WINDOW_SECONDS)
    except RateLimitedError as exc:
        raise LlmBudgetExceeded(user_id) from exc
    await rl.hit(key, WINDOW_SECONDS)


class BudgetMiddleware(AgentMiddleware[Any, Any]):
    def __init__(self, db: AsyncIOMotorDatabase, user_id: str | None = None) -> None:
        super().__init__()
        self.db = db
        self.rate_limit = RateLimitService(db)
        self.user_id = user_id
        self.key = LLM_KEY.format(user_id=user_id) if user_id else None

    async def awrap_model_call(
        self, request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        context = request.runtime.context if request.runtime is not None else None
        uid = self.user_id or (getattr(context, "user_id", None) if context is not None else None)
        if not uid:
            raise ValueError("BudgetMiddleware requires user_id on constructor or SalonContext")
        try:
            await consume_llm_budget(self.db, uid)
        except LlmBudgetExceeded:
            # Agent con không có context của lượt — log những gì có.
            logger.warning("llm_budget_exceeded", extra={
                "user_id": uid, "turn_id": getattr(context, "turn_id", None),
                "thread_id": getattr(context, "thread_id", None),
            })
            raise
        return await handler(request)
