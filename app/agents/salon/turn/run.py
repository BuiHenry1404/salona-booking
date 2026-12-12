"""Run a customer turn through the thread-persistent SalonGraph and stream guarded results."""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, AsyncIterator, Awaitable, Literal, Optional
from weakref import WeakValueDictionary

from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.booking.queue import promote_next_requests
from app.agents.salon.memory.long_term import consolidate_memory
from app.agents.salon.memory.store import get_store
from app.agents.salon.orchestrator.agent import recursion_limit
from app.agents.salon.orchestrator.graph import build_salon_graph, get_salon_graph  # noqa: F401
from app.agents.salon.orchestrator.middleware.budget import LlmBudgetExceeded
from app.agents.salon.orchestrator.middleware.turn_start import broken_message_ids
from app.agents.salon.orchestrator.middleware.turns import BUTTON_MARK, has_calls
from app.agents.salon.orchestrator.state import SalonContext, SalonGraphState
from app.agents.salon.orchestrator.verify import code_fallback_reply
from app.agents.salon.shared.artifacts import (
    artifact_facts,
    current_artifacts,
    is_verify_hint,
)
from app.agents.salon.shared.context import SnapshotHolder, address_phrase
from app.agents.salon.shared.ledger import EndedBy, TurnLedger
from app.agents.salon.shared.schemas import PendingOutcome, TurnFact
from app.agents.salon.shared.templates import BUTTON_STALE_REPLY, button_reply
from app.agents.salon.turn.events import AgentEvent, current_interrupt, tool_event
from app.core.clock import now_ms, now_utc, to_local
from app.core.config import settings
from app.core.errors import RateLimitedError
from app.core.langfuse import get_callbacks, get_trace_metadata
from app.core.logging import get_logger
from app.core.text import single_line
from app.core.vi_format import format_vi_datetime
from app.models.user import User
from app.services.conversation_thread import ConversationThreadService
from app.services.proposal import ProposalService
from app.services.rate_limit import RateLimitService, too_fast_message

logger = get_logger(__name__)

TURN_ERROR_MESSAGE = "Máy đang bận chút xíu, anh chị nhắn lại giúp em nhé."

# Chữ khách: một dòng, tối đa 1000 ký tự (như gói cũ).
CUSTOMER_TEXT_MAX_CHARS = 1000

# Chữ trên nút — ghi vào `conversations` thay cho câu khách gõ.
BUTTON_LABELS = {"approve": "Đồng ý", "reject": "Không", "change_time": "Chọn giờ khác"}

CODE_SOURCE = {"salon_source": "code"}
_LIMIT_ERRORS = (ModelCallLimitExceededError, ToolCallLimitExceededError)
_INFLIGHT: set[asyncio.Future] = set()


@dataclass(frozen=True)
class ButtonReply:
    proposal_id: str
    decision: Literal["yes", "no"]


@dataclass(frozen=True)
class ResumeAction:
    action: Literal["approve", "reject", "change_time"]


@dataclass
class _Answer:
    text: str
    source: Literal["llm", "code"]
    ended_by: EndedBy
    facts: list[TurnFact] = field(default_factory=list)


class _Rejected(Exception):
    def __init__(self, code: str):
        self.code = code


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
    mark_protected: Callable[[], None] | None = None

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
                            question=question, preset=None,
                            mark_protected=self.mark_protected,
                            user=self.user, holder=self.holder)


# ---------------------------------------------------------------------------
# Hạ tầng nhỏ
# ---------------------------------------------------------------------------


async def _shielded(awaitable: Awaitable[Any]) -> Any:
    """Chạy tới cùng dù lượt bị huỷ giữa chừng (ghi DB không bỏ dở)."""
    task = asyncio.ensure_future(awaitable)
    _INFLIGHT.add(task)
    task.add_done_callback(_INFLIGHT.discard)
    return await asyncio.shield(task)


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
    deadline = loop.time() + settings.orch_orchestrate_timeout_seconds if turn.kind == "typed" else None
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


def _final_answer(turn: _Turn, state: dict, opener: HumanMessage) -> _Answer | None:
    """Câu trả lời = AIMessage cuối (không tool call) của lượt này trong state."""
    segment = _segment(list(state.get("messages", [])), opener.id)
    reply = segment[-1] if segment else None
    if not isinstance(reply, AIMessage) or has_calls(reply) or not reply.text.strip():
        return None
    code = reply.additional_kwargs.get("salon_source") == "code"
    same = _same_turn(state, turn.turn_id)
    facts = artifact_facts(current_artifacts(segment, turn.turn_id)) if same else []
    ended_by: EndedBy = "fallback" if code else "answer"
    if turn.kind == "button":
        ended_by = "stale_button" if state.get("decision_status") == "stale" else "button"
    return _Answer(reply.text, "code" if code else "llm", ended_by, facts)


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
    facts = artifact_facts(current_artifacts(segment, turn.turn_id))
    live_prop = await ProposalService(turn.db).get_live_pending(turn.user, thread_id=turn.thread_id)
    has_live = live_prop is not None
    if not (limit or facts or has_live or state.get("dropped_notices")):
        return None
    text = await code_fallback_reply(turn.db, turn.holder, state, context)
    drop = set(broken_message_ids(segment))
    drop.update(m.id for m in segment if m.id is not None and (is_verify_hint(m) or (isinstance(m, AIMessage) and not m.tool_calls)))
    reply_id = f"reply-{turn.turn_id}"
    messages = [m for m in messages if m.id not in drop and m.id != reply_id]
    messages.append(AIMessage(text, id=reply_id, additional_kwargs=dict(CODE_SOURCE)))
    state["turn_id"] = turn.turn_id
    state["messages"] = messages
    state["verify_route"] = "done"
    await turn.agent.aupdate_state(turn.config, state, as_node="verify_reply")
    await turn.agent.ainvoke({"prepare_only": True}, turn.config, context=context)
    return _Answer(text, "code", "limit" if limit else "fallback", facts)


async def _current_input(turn: _Turn, record: dict, context: SalonContext):
    """Resolve the *execution* gate after the previous writer has finished checkpointing."""
    snapshot = await turn.agent.aget_state(turn.config)
    current = current_interrupt(snapshot)
    expected = record.get("interrupt_id") or record.get("bound_interrupt_id")
    request = record["request"]
    legacy = request.get("proposal_id")
    text = request["action"] == "message"
    state = snapshot.values
    mode = record.get("dispatch_mode")
    if mode == "ordinary":
        checkpoint_id = snapshot.config["configurable"].get("checkpoint_id")
        if current or (state.get("turn_id") != turn.turn_id and checkpoint_id != record.get("dispatch_checkpoint_id")):
            raise _Rejected("stale")
        return {"prepare_only": False}
    if not text and not current and mode == "resume" and record["execution_interrupt_id"] == expected:
        target = record["execution_proposal_id"]
        entry = {"action": request["action"], "client_message_id": record["client_message_id"]}
        if ((snapshot.next == ("decision",) and state.get("turn_id") == turn.turn_id
             and state.get("decision_target") == target and state.get("decision_action") == request["action"])
            or (snapshot.next == ("turn_entry",) and state.get("resume_turn_id") == turn.turn_id
                and state.get("resume_request") == entry
                and (state.get("proposal_interrupt_payload") or {}).get("proposal_id") == target)):
            # Only restart this authenticated button's already-persisted deterministic node.
            return None
    prepared = text and state.get("prepared_turn_id") == turn.turn_id
    if not current or prepared:
        # The cancelled turn identifies the exact proposal. prepared_turn_id
        # bridges a process cut between the prepare checkpoint and ledger binding.
        prior_id = snapshot.values.get("resume_turn_id") or snapshot.values.get("turn_id")
        prior = await turn.ledger.reservation(prior_id) if (snapshot.next or prepared) and prior_id else None
        if prior and (prior["user_id"] != str(turn.user.id) or prior["thread_id"] != turn.thread_id):
            raise _Rejected("stale")
        lost_gate = (prior or {}).get("execution_interrupt_id")
        target = (prior or {}).get("execution_proposal_id")
        own_execution = prior_id == turn.turn_id and lost_gate == record.get("execution_interrupt_id")
        recover = text and lost_gate and (expected is None or expected == lost_gate or own_execution)
        bootstrap = False
        if not current and not expected and not lost_gate and (text or legacy):
            candidate = await ProposalService(turn.db).get_live_pending(turn.user, thread_id=turn.thread_id)
            # Old checkpoints may contain visible history. Only the scoped DB row
            # can establish an unbound legacy gate for a fresh typed request.
            if candidate is not None:
                bootstrap = not legacy or str(candidate.id) == legacy
                if bootstrap:
                    target = str(candidate.id)
        if recover or bootstrap:
            if recover:
                expected = lost_gate
            if not prepared:
                await turn.agent.ainvoke({"prepare_only": True}, turn.config, context=context)
                snapshot = await turn.agent.aget_state(turn.config)
                current = current_interrupt(snapshot)
            if current and current["value"]["proposal_id"] != target:
                raise _Rejected("stale")
        elif expected and not (current and current["id"] == record.get("execution_interrupt_id")
                               and current["value"]["proposal_id"] == record.get("execution_proposal_id")):
            raise _Rejected("stale")
    elif current and expected and expected != current["id"]:
        raise _Rejected("stale")
    if not current:
        if not text:
            raise _Rejected("stale")
        await turn.ledger.ordinary(turn.turn_id, snapshot.config["configurable"].get("checkpoint_id"))
        return {"prepare_only": False}
    if legacy and current["value"]["proposal_id"] != legacy:
        raise _Rejected("stale")
    await turn.ledger.execution(turn.turn_id, current, expected or current["id"])
    if current != current_interrupt(await turn.agent.aget_state(turn.config)):
        raise _Rejected("stale")
    value = {"client_message_id": record["client_message_id"], "action": request["action"]}
    if text:
        value["message"] = request["message"]
    return Command(resume={current["id"]: value})


async def _checkpoint_answer(turn: _Turn, record: dict, context: SalonContext, opener: HumanMessage):
    """Recover an accepted turn after a process died before publishing its envelope."""
    snapshot = await turn.agent.aget_state(turn.config)
    if snapshot.values.get("turn_id") == turn.turn_id and (
            not snapshot.next or current_interrupt(snapshot)):
        answer = _final_answer(turn, snapshot.values, opener)
        if answer is not None:
            return answer
    if not record.get("decision"):
        return None
    # A committed decision is the durable authority, even when another request
    # has already advanced the thread and this turn's gate no longer exists.
    receipt = PendingOutcome.model_validate(record["decision"])
    if receipt.proposal_id != record.get("execution_proposal_id") and turn.kind == "button":
        raise _Rejected("conflict")
    if receipt.outcome == "not_approvable":
        data = await turn.holder.current()
        address = data.customer.address_phrase
        return _Answer(BUTTON_STALE_REPLY.format(address=address), "code", "stale_button")
    current = current_interrupt(snapshot)
    original_gate = current and current["id"] == record.get("execution_interrupt_id")
    unfinished = not current and snapshot.values.get("turn_id") in (None, turn.turn_id)
    if original_gate or unfinished:
        proposal = await ProposalService(turn.db).get(
            turn.user, receipt.proposal_id, thread_id=turn.thread_id,
        )
        if proposal is not None:
            promo = await promote_next_requests(
                turn.db,
                turn.user,
                thread_id=turn.thread_id,
                proposal=proposal,
                outcome=receipt,
                asked_at=turn.asked_at,
                holder=turn.holder,
                ledger=turn.ledger,
                turn_id=turn.turn_id,
            )
            receipt = promo.outcome or receipt
    data = await turn.holder.current()
    address = data.customer.address_phrase
    if receipt.outcome == "superseded":
        reply = f"{address[:1].upper() + address[1:]} muốn chọn khung giờ nào?"
    else:
        reply = button_reply(receipt, address=address, shop_phone=settings.shop_phone, today=data.today)
    if original_gate or unfinished:
        messages = list(snapshot.values.get("messages", []))
        if not _segment(messages, opener.id):
            if turn.kind == "button":
                label = {"approve": "Đồng ý", "reject": "Từ chối", "change_time": "Chọn giờ khác"}
                opener = HumanMessage(label[record["request"]["action"]], id=opener.id,
                                      additional_kwargs={BUTTON_MARK: True})
            messages.append(opener)
        reply_id = f"reply-{turn.turn_id}"
        messages = [m for m in messages if m.id != reply_id]
        messages.append(AIMessage(reply, id=reply_id, additional_kwargs=dict(CODE_SOURCE)))
        await turn.agent.aupdate_state(
            turn.config,
            {"turn_id": turn.turn_id, "decision_status": "decided", "messages": messages},
            as_node="orchestrator",
        )
        await turn.agent.ainvoke({"prepare_only": True}, turn.config, context=context)
    return _Answer(reply, "code", "button" if turn.kind == "button" else "fallback")


async def _graph_turn(turn: _Turn, record: dict, events: asyncio.Queue) -> _Answer | None:
    request = record["request"]
    text = request.get("message", "")
    context = turn.context(question=text)
    opener = HumanMessage(text, id=turn.opener_id)
    recovered = await _checkpoint_answer(turn, record, context, opener)
    if recovered:
        return recovered
    graph_input = await _current_input(turn, record, context)
    try:
        async for event in _orchestrate(turn, graph_input, context):
            events.put_nowait(event)
        answer = _final_answer(turn, await _state(turn), opener)
        if answer is None:
            raise RuntimeError("turn_ended_without_reply")
        return answer
    except Exception as exc:
        _log_failure(turn, exc)
        saved = await turn.ledger.reservation(turn.turn_id)
        if saved.get("decision"):
            recovered = await _checkpoint_answer(turn, saved, context, opener)
            if recovered:
                return recovered
        return await _fallback(turn, opener, context, limit=isinstance(exc, _LIMIT_ERRORS))


async def _projections(turn: _Turn):
    snapshot = await turn.agent.aget_state(turn.config)
    if snapshot.values.get("turn_id") != turn.turn_id:
        return None, None
    return await _live_projections(turn.db, turn.user, turn.thread_id, snapshot)


async def _live_projections(db, user, thread_id, snapshot):
    current = current_interrupt(snapshot)
    if current:
        proposal = await ProposalService(db).get(user, current["value"]["proposal_id"], thread_id=thread_id)
        if proposal and proposal.status == "pending" and proposal.expires_at > now_utc():
            return current, {"id": str(proposal.id), "kind": proposal.kind,
                             "expires_at": to_local(proposal.expires_at).isoformat(),
                             "when_spoken": format_vi_datetime(proposal.start_at)}
    return None, None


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


@dataclass
class _Running:
    turn_id: str
    protected: bool
    task: asyncio.Task | None = None
    subscribers: int = 0
    admitted: asyncio.Event = field(default_factory=asyncio.Event)


# The application runs one worker. Reservations and published results survive
# restart in Mongo. These maps only coordinate live coroutines in that worker.
_RUNNING: dict[str, _Running] = {}
_ACTIVE_TURNS: dict[str, _Running] = {}
_THREAD_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


async def open_booking_thread(db: AsyncIOMotorDatabase, user: User, *, thread_id=None) -> dict:
    """Expose an owned gate on chat open without admitting a new customer turn."""
    user_id = str(user.id)
    threads = ConversationThreadService(db)
    if thread_id is None:
        async with threads.lock(user_id):
            thread_id, _, create = await threads.select(user_id, now_utc())
            if create:
                return {"thread_id": None, "thread_day": None, "proposal": None, "interrupt": None}
    if not isinstance(thread_id, str):
        return {"error": "invalid_thread"}
    thread = await threads.owned(user_id, thread_id)
    if thread is None:
        return {"error": "invalid_thread"}
    thread_id = str(thread.id)
    lock = _THREAD_LOCKS.setdefault(thread_id, asyncio.Lock())
    while True:
        async with lock:
            writer = _ACTIVE_TURNS.get(thread_id)
            if writer is None or writer.task.done():
                return await _open_gate(db, user, thread_id, thread.day.isoformat())
        # A fresh input can supersede a replaceable writer while chat opens.
        # Recheck ownership under the lock before touching the checkpoint.
        await asyncio.wait({writer.task})


async def _open_gate(db, user, thread_id, day):
    result = {"thread_id": thread_id, "thread_day": day, "proposal": None, "interrupt": None}
    user_id = str(user.id)
    now = now_utc()
    candidate = await ProposalService(db).get_live_pending(user, thread_id=thread_id)
    if candidate is None or candidate.expires_at <= now:
        return result
    holder = SnapshotHolder(db, user, asked_at=now, thread_id=thread_id)
    graph = get_salon_graph(db)
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": recursion_limit(graph)}
    snapshot = await graph.aget_state(config)
    if not current_interrupt(snapshot):
        # A process cut can leave a customer's decision or other dispatch
        # in the checkpoint. Its reserved writer owns recovery.
        previous_id = snapshot.values.get("resume_turn_id") or snapshot.values.get("turn_id")
        if snapshot.next and previous_id:
            previous = await TurnLedger(db).reservation(previous_id)
            if previous and previous.get("dispatch_mode") and not previous.get("complete"):
                return result
        context = SalonContext(
            user_id, f"open-{thread_id}", thread_id, now, "", None, user=user, holder=holder,
        )
        await graph.ainvoke({"prepare_only": True}, config, context=context)
        snapshot = await graph.aget_state(config)
    current, projection = await _live_projections(db, user, thread_id, snapshot)
    if projection and projection["id"] == str(candidate.id):
        result.update(interrupt=current, proposal=projection)
    return result


def _canonical(question, interrupt_id):
    if isinstance(question, str):
        text = single_line(question, CUSTOMER_TEXT_MAX_CHARS)
        if text:
            return {"action": "message", "message": text}
    elif isinstance(question, ResumeAction) and interrupt_id and question.action in ("approve", "reject", "change_time"):
        return {"action": question.action}
    elif isinstance(question, ButtonReply) and isinstance(question.proposal_id, str) and question.proposal_id:
        if question.decision in ("yes", "no"):
            return {"action": "approve" if question.decision == "yes" else "reject", "proposal_id": question.proposal_id}
    raise _Rejected("invalid_request")


async def _resolve(db, user, question, client_message_id, thread_id, interrupt_id, selection):
    if not isinstance(client_message_id, str) or not client_message_id.strip():
        raise _Rejected("invalid_request")
    if any(v is not None and (not isinstance(v, str) or not v.strip()) for v in (thread_id, interrupt_id)):
        raise _Rejected("invalid_request")
    request = _canonical(question, interrupt_id)
    user_id = str(user.id)
    ledger = TurnLedger(db)
    threads = ConversationThreadService(db)
    if thread_id is not None:
        owned = await threads.owned(user_id, thread_id)
        if not owned:
            raise _Rejected("invalid_thread")
        thread_id = str(owned.id)
    record = None
    if thread_id and interrupt_id:
        record = await ledger.reservation(ledger.identity(user_id, thread_id, interrupt_id, client_message_id))
    if record is None:
        bound = await ledger.binding(user_id, client_message_id)
        if not (thread_id and interrupt_id) or (bound and bound["thread_id"] == thread_id and
                (bound["interrupt_id"] or bound.get("bound_interrupt_id")) == interrupt_id):
            record = bound
    if not record and thread_id is None:
        await selection.enter_async_context(threads.lock(user_id))
        record = await ledger.binding(user_id, client_message_id)
    if not record:
        asked_at = now_ms()
        implicit = thread_id is None or interrupt_id is None
        resolved, previous, create = thread_id, None, False
        if resolved is None:
            resolved, previous, create = await threads.select(user_id, asked_at)
        record = await ledger.reserve(user_id=user_id, thread_id=resolved, interrupt_id=interrupt_id,
                                      client_message_id=client_message_id, request=request,
                                      implicit=implicit, asked_at=asked_at, open_thread=create, previous_thread_id=previous)
    if (record["request"] != request or (thread_id and record["thread_id"] != thread_id)
            or (interrupt_id and interrupt_id != (record["interrupt_id"] or record.get("bound_interrupt_id")))):
        raise _Rejected("conflict")
    return ledger, record


async def _can_replace_at_gate(turn: _Turn, expected: str, previous: _Running) -> bool:
    snapshot = await turn.agent.aget_state(turn.config)
    current = current_interrupt(snapshot)
    if current:
        return current["id"] == expected
    # Only text can recover the exact gate consumed by the current writer.
    owner = snapshot.values.get("resume_turn_id") or snapshot.values.get("turn_id")
    if turn.kind != "typed" or not snapshot.next or owner != previous.turn_id:
        return False
    prior = await turn.ledger.reservation(owner)
    return prior is not None and prior.get("execution_interrupt_id") == expected


async def _supersede(turn: _Turn, running: _Running, record: dict):
    thread_id = turn.thread_id
    lock = _THREAD_LOCKS.setdefault(thread_id, asyncio.Lock())
    async with lock:
        previous = _ACTIVE_TURNS.get(thread_id)
        if previous and not previous.task.done():
            # Only a new customer action may replace a live writer. Decide
            # under the same lock that installs its successor.
            if record.get("dispatch_mode"):
                raise _Rejected("stale")
            expected = record.get("interrupt_id") or record.get("bound_interrupt_id")
            if expected and not previous.protected and not await _can_replace_at_gate(turn, expected, previous):
                raise _Rejected("stale")
            # The writer may have entered protected publication during the checkpoint read.
            if not previous.protected:
                previous.task.cancel()
            await asyncio.wait({previous.task})
        _ACTIVE_TURNS[thread_id] = running


def _build_turn(db, user, ledger, record, *, mark_protected: Callable[[], None] | None = None):
    turn_id, thread_id, asked_at = record["turn_id"], record["thread_id"], record["asked_at"]
    holder = SnapshotHolder(db, user, asked_at=asked_at, thread_id=thread_id, turn_id=turn_id)
    agent = get_salon_graph(db)
    metadata = get_trace_metadata(user_id=str(user.id), conversation_id=thread_id)
    return _Turn(db, user, turn_id, thread_id, asked_at, record["kind"], ledger, holder, agent, {
        "configurable": {"thread_id": thread_id}, "recursion_limit": recursion_limit(agent),
        "callbacks": get_callbacks(), "metadata": {**metadata, "salon_turn_id": turn_id},
    }, mark_protected=mark_protected)


async def _publish(turn: _Turn, record: dict, answer: _Answer, current, proposal, answered_at: datetime) -> AgentEvent:
    payload = {"answer": answer.text, "proposal": proposal, "interrupt": current, "thread_id": turn.thread_id,
               "turn_id": turn.turn_id, "client_message_id": record["client_message_id"]}
    thread = await ConversationThreadService(turn.db).owned(str(turn.user.id), turn.thread_id)
    if thread is not None:
        payload["thread_day"] = thread.day.isoformat()
    request = record["request"]
    customer_text = request.get("message") or BUTTON_LABELS[request["action"]]
    saved = await turn.ledger.complete(turn.turn_id, payload, facts=answer.facts, ended_by=answer.ended_by,
                                       source=answer.source, customer_text=customer_text,
                                       answered_at=max(answered_at, turn.asked_at))
    return AgentEvent("complete", saved)


async def _mark_dropped_reported(
    db: AsyncIOMotorDatabase, user: User, thread_id: str, state_values: dict | None,
) -> None:
    values = state_values or {}
    await ProposalService(db).mark_drops_reported(
        user,
        thread_id=thread_id,
        proposal_ids=values.get("dropped_proposal_ids") or (),
        retime_proposal_ids=values.get("dropped_retime_proposal_ids") or (),
    )


async def _unpublished(turn: _Turn, record: dict) -> AgentEvent | None:
    """Find this exact invocation's last guarded answer, even after later turns consumed its gate."""
    async for snap in turn.agent.aget_state_history(turn.config, filter={"salon_turn_id": turn.turn_id}):
        if snap.values.get("turn_id") != turn.turn_id:
            continue
        current = current_interrupt(snap)
        if snap.next and not current:
            continue
        opener = HumanMessage(record["request"].get("message", ""), id=turn.opener_id)
        answer = _final_answer(turn, snap.values, opener)
        if answer is None:
            continue
        proposal = None
        if current:
            value = current["value"]
            original = await ProposalService(turn.db).get_owned_raw(
                turn.user, value["proposal_id"], thread_id=turn.thread_id)
            if original is None or original.kind != value["kind"]:
                raise _Rejected("stale")
            proposal = {"id": value["proposal_id"], "kind": value["kind"], "expires_at": value["expires_at"],
                        "when_spoken": format_vi_datetime(original.start_at)}
        event = await _publish(turn, record, answer, current, proposal, datetime.fromisoformat(snap.created_at))
        if record["kind"] == "typed":
            await _mark_dropped_reported(turn.db, turn.user, turn.thread_id, snap.values)
        return event
    return None


async def _execute(db, user, ledger, record, running, events) -> AgentEvent:
    def _mark_protected() -> None:
        running.protected = True

    turn_id, thread_id = record["turn_id"], record["thread_id"]
    record = await ledger.reservation(turn_id)
    if record.get("complete"):
        return AgentEvent("complete", record["complete"])
    turn = None
    if record.get("dispatch_mode"):
        turn = _build_turn(db, user, ledger, record, mark_protected=_mark_protected)
        recovered = await _unpublished(turn, record)
        if recovered:
            return recovered
    if record["kind"] == "typed":
        quota = RateLimitService(db)
        key = f"chat:user:{user.id}"
        try:
            await quota.check_and_hit(key, settings.chat_max_per_hour, 3600, turn_id=turn_id)
        except RateLimitedError:
            seconds = await quota.retry_after_seconds(key, settings.chat_max_per_hour, 3600)
            return AgentEvent("error", {"code": "rate_limited", "message": too_fast_message(seconds),
                                        "retry_after_seconds": seconds})
    previous = None
    threads = ConversationThreadService(db)
    if record.get("open_thread"):
        thread, opened = await threads.open_automatic(
            user_id=str(user.id), day=to_local(record["asked_at"]).date(), started_at=record["asked_at"],
            previous_id=record["previous_thread_id"], thread_id=thread_id)
        if str(thread.id) != thread_id:
            raise _Rejected("invalid_thread")
        if opened:
            previous = thread.previous_id
    if not record.get("dispatch_mode"):
        await threads.touch(thread_id, last_turn_at=record["asked_at"])
    running.admitted.set()
    turn = turn or _build_turn(db, user, ledger, record, mark_protected=_mark_protected)
    await _supersede(turn, running, record)
    try:
        events.put_nowait(AgentEvent("turn_started"))
        if previous:
            await _consolidate(db, user, previous, turn.asked_at, turn.ids)
        # Composer lock (spec §3.4.2): a typed message never resumes a live card
        # gate. A record already bound for dispatch is a retry of admitted work.
        if record["kind"] == "typed" and not record.get("dispatch_mode"):
            pre_snap = await turn.agent.aget_state(turn.config)
            cur_int, cur_prop = await _live_projections(db, user, turn.thread_id, pre_snap)
            if cur_int is not None and cur_prop is not None:
                await RateLimitService(db).refund(f"chat:user:{user.id}", turn_id=turn.turn_id)
                running.protected = True
                addr = address_phrase(user)
                refusal = _Answer(
                    text=f"Dạ {addr} bấm một nút trên thẻ xác nhận đang mở giúp em để tiếp tục ạ.",
                    source="code",
                    ended_by="answer",
                    facts=[],
                )
                return await _publish(turn, record, refusal, cur_int, cur_prop, now_ms())
        try:
            answer = await _graph_turn(turn, record, events)
        except _Rejected as exc:
            if exc.code != "stale" or "proposal_id" not in record["request"]:
                raise
            address = (await turn.holder.current()).customer.address_phrase
            answer = _Answer(BUTTON_STALE_REPLY.format(address=address), "code", "stale_button")
        if answer is None:
            await ledger.finish(turn_id, ended_by="error", answer_source="code")
            return AgentEvent("error", {"message": TURN_ERROR_MESSAGE})
        running.protected = True
        current, proposal = (None, None) if answer.ended_by == "stale_button" else await _projections(turn)
        event = await _publish(turn, record, answer, current, proposal, now_ms())
        if record["kind"] == "typed":
            post_snap = await turn.agent.aget_state(turn.config)
            await _mark_dropped_reported(db, user, turn.thread_id, post_snap.values)
        return event
    finally:
        if _ACTIVE_TURNS.get(thread_id) is running:
            del _ACTIVE_TURNS[thread_id]


async def run_turn(db: AsyncIOMotorDatabase, user: User, question: str | ResumeAction | ButtonReply, *,
                   client_message_id: str, thread_id: str | None = None,
                   interrupt_id: str | None = None) -> AsyncIterator[AgentEvent]:
    try:
        running = None
        try:
            async with contextlib.AsyncExitStack() as selection:
                ledger, record = await _resolve(db, user, question, client_message_id, thread_id, interrupt_id, selection)
                if record.get("complete"):
                    await selection.aclose()
                    yield AgentEvent("complete", record["complete"])
                    return
                turn_id = record["turn_id"]
                running = _RUNNING.get(turn_id)
                queue = None
                if running is None:
                    running = _Running(turn_id=turn_id, protected=record["kind"] == "button")
                    queue = asyncio.Queue()

                    def finished(task):
                        if _RUNNING.get(turn_id) is running:
                            del _RUNNING[turn_id]
                        if not task.cancelled():
                            task.exception()  # detached socket, still retrieve any execution failure
                        running.admitted.set()
                        queue.put_nowait(None)

                    _RUNNING[turn_id] = running
                    running.task = asyncio.create_task(_execute(db, user, ledger, record, running, queue))
                    running.task.add_done_callback(finished)
                running.subscribers += 1
                # Release the automatic selector only after admission has resolved.
                # A retry can already find the reserved key and join this worker.
                await running.admitted.wait()
            if queue is not None:
                while (event := await queue.get()) is not None:
                    yield event
            yield await asyncio.shield(running.task)
        finally:
            if running is not None:
                running.subscribers -= 1
                if not running.subscribers and not running.protected and not running.task.done():
                    running.task.cancel()
                    await asyncio.wait({running.task})
    except _Rejected as exc:
        yield AgentEvent("error", {"code": exc.code, "message": TURN_ERROR_MESSAGE})
    except Exception:
        logger.exception("agent_turn_failed", extra={"user_id": str(user.id)})
        yield AgentEvent("error", {"message": TURN_ERROR_MESSAGE})
