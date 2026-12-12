"""Middleware stack for the Orchestrator (Spec v1.14 §3.3).

`orchestrator_middleware` returns the middleware list in outer-to-inner order:
`before_*` runs first -> last, `after_model` runs last -> first, `wrap_*` nests
from outer to inner.

`ModelRetryMiddleware(on_failure="error")` and `ModelCallLimitMiddleware(exit_behavior="error")`
ensure transient errors and limit exhaustion surface to `run_turn` rather than
returning English error AIMessages to the customer.
"""
from __future__ import annotations

from typing import Any

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
)
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.llm import build_chat_model
from app.agents.salon.memory.prompts import SUMMARY_PROMPT
from app.agents.salon.orchestrator.middleware.budget import (
    BudgetMiddleware,
    LlmBudgetExceeded,
)
from app.agents.salon.orchestrator.middleware.content_filter import (
    ContentFilterMiddleware,
)
from app.agents.salon.orchestrator.middleware.context import ContextMiddleware
from app.agents.salon.orchestrator.middleware.summary import HistorySummaryMiddleware
from app.agents.salon.orchestrator.middleware.tool_limit import (
    DomainToolCallLimitMiddleware,
)
from app.agents.salon.orchestrator.middleware.tool_rules import ToolRulesMiddleware
from app.agents.salon.orchestrator.middleware.turn_start import TurnStartMiddleware
from app.agents.salon.orchestrator.middleware.turns import VERIFY_HINT_MARK
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.subagents.dispatch import MODEL_RETRY_DELAY_SECONDS, is_transient
from app.core.config import settings
from app.models.user import User

# Ruling R11: mỗi lần nén gộp ít nhất chừng này message MỚI. Chỉ có ngưỡng
# token thì khi bản tóm tắt + `keep` message còn vượt ngưỡng, lần gọi model
# nào cũng nén lại (thêm một lời gọi LLM không đếm ngân sách mỗi lần).
SUMMARY_MIN_NEW_MESSAGES = 20

__all__ = [
    "BudgetMiddleware",
    "ContentFilterMiddleware",
    "ContextMiddleware",
    "LlmBudgetExceeded",
    "SUMMARY_MIN_NEW_MESSAGES",
    "ToolRulesMiddleware",
    "TurnStartMiddleware",
    "VERIFY_HINT_MARK",
    "orchestrator_middleware",
]


def orchestrator_middleware(
    db: AsyncIOMotorDatabase,
    user: User | None = None,
    holder: SnapshotHolder | None = None,
    store: Any = None,
) -> list[AgentMiddleware]:
    """Orchestrator middleware stack (stateless across turns when user/holder come from SalonContext)."""
    return [
        TurnStartMiddleware(),
        # Model nén nhỏ, tag riêng, không stream. Lời gọi này đi thẳng, không qua
        # `wrap_model_call`, nên BudgetMiddleware không đếm — chấp nhận.
        HistorySummaryMiddleware(
            db=db,
            holder=holder,
            model=build_chat_model(tags=["summary"], streaming=False, max_retries=0),
            # Mệnh đề AND: vượt ngưỡng token VÀ có ít nhất 20 message mới ngoài phần giữ.
            trigger={
                "tokens": settings.salon_summary_trigger_tokens,
                "messages": settings.salon_summary_keep_messages + SUMMARY_MIN_NEW_MESSAGES,
            },
            keep=("messages", settings.salon_summary_keep_messages),
            summary_prompt=SUMMARY_PROMPT,
        ),
        ContextMiddleware(db, holder, store),
        ToolRulesMiddleware(holder),
        ModelRetryMiddleware(
            max_retries=1,
            retry_on=is_transient,
            on_failure="error",
            initial_delay=MODEL_RETRY_DELAY_SECONDS,
        ),
        ContentFilterMiddleware(db, holder),
        ModelCallLimitMiddleware(run_limit=settings.salon_model_calls_per_turn, exit_behavior="error"),
        DomainToolCallLimitMiddleware(run_limit=settings.salon_tool_calls_per_turn, exit_behavior="error"),
        # Trong cùng: mỗi lần thử lại cũng được đếm.
        BudgetMiddleware(db, str(user.id) if user is not None else None),
    ]
