"""Run a customer turn through the thread-persistent SalonGraph and stream guarded results."""
from __future__ import annotations

import asyncio
import contextlib
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, AsyncIterator, Awaitable, Literal, Optional

from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.guard.results import artifact_facts, current_artifacts
from app.agents.salon.guard.templates import BUTTON_STALE_REPLY, grounded_fallback
from app.agents.salon.memory.long_term import consolidate_memory
from app.agents.salon.memory.store import get_store
from app.agents.salon.orchestrator.agent import recursion_limit
from app.agents.salon.orchestrator.graph import build_salon_graph
from app.agents.salon.orchestrator.middleware.budget import LlmBudgetExceeded
from app.agents.salon.orchestrator.middleware.reply_guard import reply_inputs_for
from app.agents.salon.orchestrator.middleware.turn_start import broken_message_ids
from app.agents.salon.orchestrator.middleware.turns import clean_model_output, has_calls
from app.agents.salon.orchestrator.state import (
    SalonContext,
    SalonGraphState,
    read_facts,
)
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.schemas import TurnFact
from app.agents.salon.turn.events import AgentEvent, current_interrupt, tool_event
from app.agents.salon.turn.ledger import EndedBy, TurnLedger
from app.core.clock import now_ms, now_utc, to_local
from app.core.config import settings
from app.core.langfuse import get_callbacks, get_trace_metadata
from app.core.logging import get_logger
from app.core.text import single_line
from app.core.vi_format import format_vi_datetime
from app.models.user import User
from app.services.conversation import ConversationService
from app.services.conversation_thread import ConversationThreadService
from app.services.proposal import ProposalService
from app.services.waiting_session import WaitingSessionService

logger = get_logger(__name__)

TURN_ERROR_MESSAGE = "Máy đang bận chút xíu, anh chị nhắn lại giúp em nhé."

# Chữ khách: một dòng, tối đa 1000 ký tự (như gói cũ).
CUSTOMER_TEXT_MAX_CHARS = 1000

# Chữ trên nút — ghi vào `conversations` thay cho câu khách gõ.
BUTTON_LABELS = {"yes": "Đồng ý", "no": "Không"}

SUPERSEDE_WAIT_SECONDS = 2.0

CODE_SOURCE = {"salon_source": "code"}

_LIMIT_ERRORS = (ModelCallLimitExceededError, ToolCallLimitExceededError)

# Lượt đang chạy của từng khách. Một tiến trình, một worker (Telegram long
# polling bắt buộc) nên khoá trong bộ nhớ là đủ.
_ACTIVE_TURNS: dict[str, asyncio.Task] = {}

# Giữ tham chiếu mạnh tới việc ghi đang được shield — event loop chỉ giữ
# weak-ref, lượt bị huỷ thì không còn ai `await` chúng.
_INFLIGHT: set[asyncio.Future] = set()


@dataclass
class ButtonReply:
    """Khách bấm Đồng ý (`yes`) / Không (`no`) trên đề xuất `proposal_id`."""

    proposal_id: str
    decision: Literal["yes", "no"]


@dataclass
class _Answer:
    text: str
    source: Literal["llm", "code"]
    ended_by: EndedBy
    facts: list[TurnFact] = field(default_factory=list)
    # `turn_id` trong sổ lượt mà câu khách nhận đã báo: `plan.announce_turn_ids()`
    # (guard ghi `announced_turn_ids` cho câu model lẫn câu mẫu; câu mẫu của
    # `run.py` tự dựng kế hoạch), hoặc lượt nút bấm mà câu báo của nó đã nêu.
    announced: list[str] = field(default_factory=list)


@dataclass
class _Box:
    """Kết quả của một nhánh lượt (nhánh là async generator phát sự kiện tool)."""

    answer: Optional[_Answer] = None


@dataclass
class _Progress:
    """Lượt đã tới đâu — để nhánh huỷ biết có phải đóng phiên không."""

    user_id: str
    turn_id: Optional[str] = None
    thread_id: Optional[str] = None
    completed: bool = False

    def ids(self) -> dict[str, Optional[str]]:
        return {"user_id": self.user_id, "turn_id": self.turn_id, "thread_id": self.thread_id}


@dataclass
class _Turn:
    db: AsyncIOMotorDatabase
    user: User
    turn_id: str
    thread_id: str
    asked_at: datetime
    kind: Literal["typed", "button"]
    ledger: TurnLedger
    holder: SnapshotHolder
    agent: CompiledStateGraph
    config: dict

    @property
    def ids(self) -> dict[str, str]:
        return {"user_id": str(self.user.id), "turn_id": self.turn_id, "thread_id": self.thread_id}

    @property
    def opener_id(self) -> str:
        """Id của message mở lượt — để tìm lại phần thread của lượt này."""
        return f"turn-{self.turn_id}"

    def context(self, *, question: str) -> SalonContext:
        return SalonContext(user_id=str(self.user.id), turn_id=self.turn_id,
                            thread_id=self.thread_id, asked_at=self.asked_at,
                            question=question, preset=None)


# ---------------------------------------------------------------------------
# Hạ tầng nhỏ
# ---------------------------------------------------------------------------


async def _shielded(awaitable: Awaitable[Any]) -> Any:
    """Chạy tới cùng dù lượt bị huỷ giữa chừng (ghi DB không bỏ dở)."""
    task = asyncio.ensure_future(awaitable)
    _INFLIGHT.add(task)
    task.add_done_callback(_INFLIGHT.discard)
    return await asyncio.shield(task)


async def _supersede(me: Optional[asyncio.Task], previous: Optional[asyncio.Task]) -> None:
    """Huỷ lượt cũ còn chạy của cùng khách và chờ nó dừng (tối đa 2 giây — quá
    thì chạy tiếp, không để khách chờ theo một lượt đã treo). Lượt này đã ĐĂNG
    KÝ trước khi gọi: lượt thứ ba tới lúc ta còn chờ sẽ huỷ ta, không huỷ lại
    lượt đầu."""
    if previous is not None and previous is not me and not previous.done():
        previous.cancel()
        await asyncio.wait({previous}, timeout=SUPERSEDE_WAIT_SECONDS)


async def _close_sessions(db: AsyncIOMotorDatabase, ids: dict, *, reason: str,
                          keep: Optional[str] = None) -> None:
    """Đóng phiên chờ mở / đổi trong lượt — khách không nghe câu hỏi của chúng.
    `keep`: phiên mà câu mẫu code đã hỏi câu hỏi của nó (Ruling R12) — giữ mở."""
    try:
        closed = await _shielded(WaitingSessionService(db).close_opened_in_turn(
            ids["user_id"], ids["turn_id"], reason=reason, keep=keep))
    except Exception as exc:
        logger.warning("sessions_close_failed", extra={**ids, "error_type": type(exc).__name__})
        return
    if closed:
        logger.info("sessions_closed", extra={**ids, "agents": closed, "reason": reason})


def _segment(messages: list[BaseMessage], opener_id: str) -> list[BaseMessage]:
    """Phần thread của lượt này (từ message mở lượt); rỗng nếu nó chưa được ghi."""
    for index, message in enumerate(messages):
        if message.id == opener_id:
            return messages[index:]
    return []


def _same_turn(state: dict, turn_id: str) -> bool:
    """Khoá theo lượt trong state là của lượt NÀY (lỗi trước `before_agent` thì
    chúng vẫn là của lượt trước)."""
    return state.get("turn_id") == turn_id


# ---------------------------------------------------------------------------
# Stream the outer graph and read the guarded reply from its checkpoint.
# ---------------------------------------------------------------------------


async def _orchestrate(turn: _Turn, graph_input, context: SalonContext) -> AsyncIterator[AgentEvent]:
    """Chạy Orchestrator trong trần `orch_orchestrate_timeout_seconds`, chỉ phát
    sự kiện tool có nhãn. Trần chỉ bọc lúc CHỜ graph, không bọc `yield`."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.orch_orchestrate_timeout_seconds
    stream = turn.agent.astream_events(graph_input, config=turn.config,
                                       context=context, version="v2")
    try:
        while True:
            try:
                async with asyncio.timeout_at(deadline):
                    raw = await anext(stream)
            except StopAsyncIteration:
                return
            event = tool_event(raw)
            if event is not None:
                yield event
    finally:
        with contextlib.suppress(Exception):
            await stream.aclose()


async def _state(turn: _Turn) -> dict:
    return dict((await turn.agent.aget_state(turn.config)).values or {})


async def _final_answer(turn: _Turn, opener: HumanMessage) -> _Answer:
    """Câu trả lời = AIMessage cuối (không tool call) của lượt này trong state."""
    state = await _state(turn)
    segment = _segment(list(state.get("messages", [])), opener.id)
    reply = segment[-1] if segment else None
    if not isinstance(reply, AIMessage) or has_calls(reply) or not reply.text.strip():
        raise RuntimeError("turn_ended_without_reply")
    code = reply.additional_kwargs.get("salon_source") == "code"
    same = _same_turn(state, turn.turn_id)
    facts = read_facts(state) + artifact_facts(current_artifacts(segment, turn.turn_id)) if same else []
    announced = list(state.get("announced_turn_ids", [])) if same else []
    return _Answer(reply.text, "code" if code else "llm", "fallback" if code else "answer", facts,
                   announced)


def _log_failure(turn: _Turn, exc: Exception) -> None:
    extra = {**turn.ids, "error_type": type(exc).__name__}
    if isinstance(exc, TimeoutError):
        logger.warning("orchestrator_timeout",
                       extra={**extra, "seconds": settings.orch_orchestrate_timeout_seconds})
    elif isinstance(exc, (*_LIMIT_ERRORS, LlmBudgetExceeded)):
        logger.warning("orchestrator_limit", extra=extra)
    else:
        logger.error("orchestrator_failed", extra=extra, exc_info=True)


async def _fallback(turn: _Turn, opener: HumanMessage, context: SalonContext, *, limit: bool) -> Optional[_Answer]:
    # An interrupted compiled child owns the most recent tool exchanges until it
    # returns to the parent. Only recover work from this exact customer turn.
    snapshot = await turn.agent.aget_state(turn.config, subgraphs=True)
    state = dict(snapshot.values or {})
    for task in snapshot.tasks:
        child = getattr(task.state, "values", None)
        if task.name == "orchestrator" and isinstance(child, dict) and child.get("turn_id") == turn.turn_id:
            state.update({key: value for key, value in child.items() if key in SalonGraphState.__annotations__})
    messages = list(state.get("messages", []))
    segment = _segment(messages, opener.id)
    if not segment:
        messages.append(opener)
    state["messages"] = messages
    results, plan = await reply_inputs_for(turn.db, turn.holder, state, context)
    if not (limit or results.turn_facts or results.pending_outcome or results.snapshot.pending or results.active_asks):
        return None
    text = grounded_fallback(results, plan)
    drop = set(broken_message_ids(segment))
    drop.update(m.id for m in clean_model_output(segment))
    messages = [m for m in messages if m.id not in drop]
    messages.append(AIMessage(text, id=f"reply-{turn.turn_id}", additional_kwargs=dict(CODE_SOURCE)))
    state["messages"] = messages
    await turn.agent.aupdate_state(turn.config, state, as_node="orchestrator")
    await turn.agent.ainvoke({"prepare_only": True}, turn.config, context=context)
    return _Answer(text, "code", "limit" if limit else "fallback", results.turn_facts, plan.announce_turn_ids())


async def _graph_turn(turn: _Turn, text: str, button: ButtonReply | None, box: _Box) -> AsyncIterator[AgentEvent]:
    context = turn.context(question=text)
    snapshot = await turn.agent.aget_state(turn.config)
    current = current_interrupt(snapshot)
    if not current and (button or snapshot.next == ("orchestrator",)):
        # An outstanding pre-cutover proposal, or a cancelled inquiry whose
        # gate was consumed. Preparing it does not append history or invoke the model.
        await turn.agent.ainvoke({"prepare_only": True}, turn.config, context=context)
        current = current_interrupt(await turn.agent.aget_state(turn.config))
    if button and (not current or current["value"]["proposal_id"] != button.proposal_id):
        address = (await turn.holder.current()).customer.address_phrase
        box.answer = _Answer(BUTTON_STALE_REPLY.format(address=address), "code", "stale_button")
        return
    graph_input = {"prepare_only": False}
    if current:
        request = {"client_message_id": turn.turn_id}
        if button:
            request["action"] = "approve" if button.decision == "yes" else "reject"
        else:
            request.update(action="message", message=text)
        graph_input = Command(resume={current["id"]: request})
    opener = HumanMessage(text, id=turn.opener_id)
    try:
        async for event in _orchestrate(turn, graph_input, context):
            yield event
        box.answer = await _final_answer(turn, opener)
        if button:
            state = await _state(turn)
            status = (state.get("booking_control_result") or {}).get("status")
            box.answer.ended_by = "stale_button" if status == "stale" else "button"
            if status in {"approved", "failed"}:
                box.answer.announced = [turn.turn_id]
    except Exception as exc:
        _log_failure(turn, exc)
        box.answer = await _fallback(turn, opener, context, limit=isinstance(exc, _LIMIT_ERRORS))


# ---------------------------------------------------------------------------
# Sau câu trả lời
# ---------------------------------------------------------------------------


async def _record(turn: _Turn, answer: _Answer, customer_text: str) -> None:
    """Ledger + nhật ký `conversations` — mất một dòng sổ sách không được biến
    một lượt đã có câu trả lời thành `error`."""
    try:
        await turn.ledger.add_facts(turn.turn_id, answer.facts)
        await turn.ledger.finish(turn.turn_id, ended_by=answer.ended_by,
                                 answer_source=answer.source)
    except Exception as exc:
        logger.warning("ledger_finish_failed", extra={**turn.ids, "error_type": type(exc).__name__})
    try:
        conversations = ConversationService(turn.db)
        user_id = str(turn.user.id)
        await conversations.append(user_id, "user", customer_text, created_at=turn.asked_at)
        await conversations.append(user_id, "assistant", answer.text, source=answer.source,
                                   created_at=max(now_ms(), turn.asked_at))
    except Exception as exc:
        logger.error("conversations_persist_failed",
                     extra={**turn.ids, "error_type": type(exc).__name__})


async def _mark_announced(turn: _Turn, answer: _Answer) -> None:
    """Đánh dấu ĐÃ BÁO các quyết định câu khách vừa nhận đã nêu: đúng
    `answer.announced` (`plan.announce_turn_ids()` của câu model / câu mẫu, hay
    lượt nút bấm mà câu báo của nó đã nêu)."""
    try:
        for turn_id in answer.announced:
            await turn.ledger.mark_announced(turn_id)
    except Exception as exc:
        logger.warning("mark_announced_failed", extra={**turn.ids, "error_type": type(exc).__name__})


async def _end_with_error(turn: _Turn) -> None:
    await _close_sessions(turn.db, turn.ids, reason="fallback")
    try:
        await _shielded(turn.ledger.finish(turn.turn_id, ended_by="error", answer_source="code"))
    except Exception as exc:
        logger.warning("ledger_finish_failed", extra={**turn.ids, "error_type": type(exc).__name__})


async def _proposal_payload(db: AsyncIOMotorDatabase, user: User, ids: dict, *, thread_id: str) -> Optional[dict]:
    """Nút Đồng ý/Không: đề xuất `pending` CÒN HẠN mới nhất, đọc lại từ DB. Lỗi
    đọc chỉ đáng mất nút, không mất cả lượt."""
    try:
        proposal = await ProposalService(db).latest(user, thread_id=thread_id)
    except Exception as exc:
        logger.warning("pending_proposal_payload_failed",
                       extra={**ids, "error_type": type(exc).__name__})
        return None
    if proposal is None or proposal.status != "pending" or proposal.expires_at <= now_utc():
        return None
    return {
        "id": str(proposal.id),
        "kind": proposal.kind,
        "expires_at": to_local(proposal.expires_at).isoformat(),
        "when_spoken": format_vi_datetime(proposal.start_at),
    }


async def _consolidate(db: AsyncIOMotorDatabase, user: User, previous_thread_id: str,
                       now: datetime, ids: dict) -> None:
    """Lượt đầu của cuộc mới: gom bộ nhớ dài hạn từ cuộc trước (spec §3.5).
    Lỗi / quá giờ chỉ log — lượt vẫn chạy với bộ nhớ cũ. Shield: lượt bị lượt
    mới thay giữa chừng thì việc gom vẫn chạy xong ở nền — lượt sau cùng cuộc
    không gom lại nữa (`created` đã là False)."""
    try:
        await _shielded(asyncio.wait_for(
            consolidate_memory(db, get_store(), user, previous_thread_id=previous_thread_id,
                               now=now, turn_id=ids["turn_id"]),
            timeout=settings.salon_memory_timeout_seconds,
        ))
    except Exception as exc:
        logger.warning("memory_consolidate_failed", extra={
            **ids, "previous_thread_id": previous_thread_id, "error_type": type(exc).__name__})


# ---------------------------------------------------------------------------
# run_turn
# ---------------------------------------------------------------------------


async def run_turn(db: AsyncIOMotorDatabase, user: User,
                   question: str | ButtonReply) -> AsyncIterator[AgentEvent]:
    """Một lượt chat. Phát `turn_started`, `tool_started` / `tool_finished`, rồi
    ĐÚNG MỘT `complete {"answer", "proposal"}` hoặc `error {"message"}`. Không
    có `token`."""
    user_id = str(user.id)
    me = asyncio.current_task()
    previous = _ACTIVE_TURNS.get(user_id)
    if me is not None:
        _ACTIVE_TURNS[user_id] = me          # đăng ký TRƯỚC khi huỷ / chờ lượt cũ
    progress = _Progress(user_id=user_id)
    try:
        await _supersede(me, previous)
        async for event in _run_turn(db, user, question, progress):
            yield event
    except (asyncio.CancelledError, GeneratorExit):
        if progress.turn_id is not None and not progress.completed:
            await _close_sessions(db, progress.ids(), reason="superseded")
        superseded = _ACTIVE_TURNS.get(user_id) is not me
        logger.info("turn_superseded" if superseded else "turn_cancelled", extra=progress.ids())
        raise
    finally:
        if me is not None and _ACTIVE_TURNS.get(user_id) is me:
            del _ACTIVE_TURNS[user_id]


async def _run_turn(db: AsyncIOMotorDatabase, user: User, question: str | ButtonReply,
                    progress: _Progress) -> AsyncIterator[AgentEvent]:
    yield AgentEvent("turn_started")
    turn: Optional[_Turn] = None
    try:
        button = question if isinstance(question, ButtonReply) else None
        if button is not None and button.decision not in BUTTON_LABELS:
            raise ValueError("bad_button_decision")
        if button is None and not isinstance(question, str):
            raise TypeError("bad_question_type")
        text = "" if button is not None else (single_line(question, CUSTOMER_TEXT_MAX_CHARS) or "")

        if button is None and not text:
            raise ValueError("empty_customer_message")

        asked_at = now_ms()
        turn_id = uuid.uuid4().hex
        progress.turn_id = turn_id
        thread, created = await ConversationThreadService(db).current(progress.user_id, asked_at)
        thread_id = str(thread.id)
        progress.thread_id = thread_id
        if created and thread.previous_id:
            await _consolidate(db, user, thread.previous_id, asked_at, progress.ids())

        ledger = TurnLedger(db)
        kind: Literal["typed", "button"] = "button" if button is not None else "typed"
        await ledger.start(turn_id=turn_id, user_id=progress.user_id, thread_id=thread_id,
                           asked_at=asked_at, kind=kind)
        holder = SnapshotHolder(db, user, asked_at=asked_at, thread_id=thread_id, services=ledger,
                                turn_id=turn_id)
        agent = build_salon_graph(db, user, holder)
        turn = _Turn(
            db=db, user=user, turn_id=turn_id, thread_id=thread_id, asked_at=asked_at,
            kind=kind, ledger=ledger, holder=holder, agent=agent,
            config={
                "configurable": {"thread_id": thread_id},
                # Khoá cấp cao nhất, không nằm trong `configurable` (docs LangGraph).
                "recursion_limit": recursion_limit(agent),
                "callbacks": get_callbacks(),
                "metadata": get_trace_metadata(user_id=progress.user_id, conversation_id=thread_id),
            },
        )
        logger.info("turn_started", extra={**turn.ids, "kind": kind, "new_conversation": created})

        box = _Box()
        async for event in _graph_turn(turn, text, button, box):
            yield event
        answer = box.answer

        if answer is None:
            await _end_with_error(turn)
            yield AgentEvent("error", {"message": TURN_ERROR_MESSAGE})
            return

        customer_text = BUTTON_LABELS[button.decision] if button is not None else text
        await _shielded(_record(turn, answer, customer_text))
        current = current_interrupt(await turn.agent.aget_state(turn.config))
        proposal = await _proposal_payload(db, user, turn.ids, thread_id=turn.thread_id) if current else None
        if current and (not proposal or proposal["id"] != current["value"]["proposal_id"]):
            current = proposal = None
        progress.completed = True
        logger.info("turn_finished", extra={**turn.ids, "ended_by": answer.ended_by,
                                            "answer_source": answer.source})
        yield AgentEvent("complete", {"answer": answer.text, "proposal": proposal, "interrupt": current})
        await _shielded(_mark_announced(turn, answer))
    except Exception as exc:
        logger.error("agent_turn_failed", extra={**progress.ids(), "error_type": type(exc).__name__},
                     exc_info=True)
        if progress.completed:
            return
        if turn is not None:
            await _end_with_error(turn)
        yield AgentEvent("error", {"message": TURN_ERROR_MESSAGE})
