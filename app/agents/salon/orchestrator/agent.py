"""Build the structured receptionist subgraph for one customer turn."""
from __future__ import annotations

from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langgraph.graph.state import CompiledStateGraph
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.llm import build_chat_model
from app.agents.salon.booking.contracts import TurnOutcomeDict
from app.agents.salon.memory.store import get_store
from app.agents.salon.orchestrator.middleware import orchestrator_middleware
from app.agents.salon.orchestrator.prompt import ORCHESTRATOR_PROMPT
from app.agents.salon.orchestrator.state import SalonContext, SalonState
from app.agents.salon.orchestrator.tools import make_orchestrator_tools
from app.agents.salon.shared.context import SnapshotHolder
from app.core.config import settings
from app.models.user import User


def build_orchestrator(db: AsyncIOMotorDatabase, user: User,
                       holder: SnapshotHolder) -> CompiledStateGraph:
    """Orchestrator của một lượt. Không stream (`streaming=False`): câu tới
    khách chỉ đi qua `complete` sau guard. `max_retries=0`: chỉ
    `ModelRetryMiddleware` thử lại, SDK không nhân thêm lần gọi."""
    store = get_store()
    return create_agent(
        model=build_chat_model(tags=["orchestrate"], streaming=False, max_retries=0,
                               reasoning_effort="low"),
        tools=make_orchestrator_tools(db, user, holder),
        system_prompt=ORCHESTRATOR_PROMPT,
        middleware=orchestrator_middleware(db, user, holder, store),
        state_schema=SalonState,
        context_schema=SalonContext,
        checkpointer=None,
        response_format=ToolStrategy(TurnOutcomeDict),
        store=store,
        name="orchestrator",
    )


def recursion_limit(agent: CompiledStateGraph) -> int:
    """`recursion_limit` cho config của một lượt — lưới an toàn, không phải trần.

    Mỗi hook middleware (`before_model`, `after_model`, …) là một node riêng, mỗi
    node chạy là một bước; một vòng gọi model đi qua mỗi node nhiều nhất một
    lần. Nên `số node × (trần gọi model + 1)` không bao giờ chạm trước
    `ModelCallLimitMiddleware` (`+1`: lần thử thứ trần+1 vẫn chạy các
    `before_model` rồi mới bị chặn). Không đặt thì `astream_events` lấy mặc
    định 25 của langchain-core — live run 1 (11/11) nổ ở lượt 2 agent con +
    1 lần viết lại."""
    graphs = [agent, *(child for name, child in agent.get_subgraphs() if name == "orchestrator")]
    nodes = sum(1 for graph in graphs for name in graph.nodes if name not in {"__start__", "__end__"})
    return nodes * (settings.salon_model_calls_per_turn + 1)
