"""Run a customer turn through the thread-persistent SalonGraph and stream guarded results."""
from __future__ import annotations

import asyncio
import contextlib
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

from app.agents.salon.booking.lifecycle import reconcile
from app.agents.salon.guard.results import artifact_facts, current_artifacts
from app.agents.salon.guard.templates import (
    BUTTON_STALE_REPLY,
    button_reply,
    grounded_fallback,
)
from app.agents.salon.memory.long_term import consolidate_memory
from app.agents.salon.memory.store import get_store
from app.agents.salon.orchestrator.agent import recursion_limit
from app.agents.salon.orchestrator.graph import build_salon_graph
from app.agents.salon.orchestrator.middleware.budget import LlmBudgetExceeded
from app.agents.salon.orchestrator.middleware.reply_guard import reply_inputs_for
from app.agents.salon.orchestrator.middleware.turn_start import broken_message_ids
from app.agents.salon.orchestrator.middleware.turns import (
    BUTTON_MARK,
    clean_model_output,
    has_calls,
)
from app.agents.salon.orchestrator.state import (
    SalonContext,
    SalonGraphState,
    read_facts,
)
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.schemas import PendingOutcome, TurnFact
from app.agents.salon.turn.events import AgentEvent, current_interrupt, tool_event
from app.agents.salon.turn.ledger import EndedBy, TurnLedger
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
    return _Answer(reply.text, "code" if code else "llm", "fallback" if code else "answer", facts)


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
    return _Answer(text, "code", "limit" if limit else "fallback", results.turn_facts)


async def _current_input(turn: _Turn, record: dict, context: SalonContext):
    """Resolve the *execution* gate after the previous writer has finished checkpointing."""
    snapshot = await turn.agent.aget_state(turn.config)
    current = current_interrupt(snapshot)
    expected = record.get("interrupt_id") or record.get("bound_interrupt_id")
    request = record["request"]
    legacy = request.get("proposal_id")
    text = request["action"] == "message"
    prepared = text and snapshot.values.get("prepared_turn_id") == turn.turn_id
    if not current or prepared:
        # The cancelled turn identifies the exact proposal. prepared_turn_id
        # bridges a process cut between the prepare checkpoint and ledger binding.
        prior_id = snapshot.values.get("resume_turn_id") or snapshot.values.get("turn_id")
        prior = await turn.ledger.reservation(prior_id) if (snapshot.next or prepared) and prior_id else None
        if prior and (prior["user_id"] != str(turn.user.id) or prior["thread_id"] != turn.thread_id):
            raise _Rejected("stale")
        lost_gate = (prior or {}).get("execution_interrupt_id")
        target = (prior or {}).get("execution_proposal_id")
        recover = text and lost_gate and (expected is None or expected == lost_gate)
        bootstrap = legacy and not expected and not snapshot.next and not snapshot.values
        if bootstrap:
            named = await ProposalService(turn.db).get(turn.user, legacy, thread_id=turn.thread_id)
            bootstrap = named and named.status == "pending"
        if recover or bootstrap:
            if recover:
                expected = lost_gate
            if not prepared:
                await turn.agent.ainvoke({"prepare_only": True}, turn.config, context=context)
                current = current_interrupt(await turn.agent.aget_state(turn.config))
            if recover and current and current["value"]["proposal_id"] != target:
                raise _Rejected("stale")
        elif expected and not (current and current["id"] == record.get("execution_interrupt_id")
                               and current["value"]["proposal_id"] == record.get("execution_proposal_id")):
            raise _Rejected("stale")
    elif current and expected and expected != current["id"]:
        raise _Rejected("stale")
    if not current:
        if not text:
            raise _Rejected("stale")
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
        answer = await _final_answer(turn, opener)
        if turn.kind == "button":
            status = (snapshot.values.get("booking_control_result") or {}).get("status")
            answer.ended_by = "stale_button" if status == "stale" else "button"
        return answer
    if not record.get("decision"):
        return None
    # A committed decision is the durable authority, even when another request
    # has already advanced the thread and this turn's gate no longer exists.
    receipt = PendingOutcome.model_validate(record["decision"])
    if receipt.proposal_id != record.get("execution_proposal_id") and turn.kind == "button":
        raise _Rejected("conflict")
    data = await turn.holder.current()
    address = data.customer.address_phrase
    if receipt.outcome == "superseded":
        reply = f"{address[:1].upper() + address[1:]} muốn chọn khung giờ nào?"
    else:
        reply = button_reply(receipt, address=address, shop_phone=settings.shop_phone, today=data.today)
    current = current_interrupt(snapshot)
    original_gate = current and current["id"] == record.get("execution_interrupt_id")
    unfinished = not current and snapshot.values.get("turn_id") in (None, turn.turn_id)
    if original_gate or unfinished:
        patch = await reconcile(snapshot.values, db=turn.db, user=turn.user, thread_id=turn.thread_id,
                                holder=turn.holder, asked_at=turn.asked_at, recovery_turn_id=turn.turn_id)
        messages = list(snapshot.values.get("messages", []))
        if not _segment(messages, opener.id):
            if turn.kind == "button":
                label = {"approve": "Đồng ý", "reject": "Từ chối", "change_time": "Chọn giờ khác"}
                opener = HumanMessage(label[record["request"]["action"]], id=opener.id,
                                      additional_kwargs={BUTTON_MARK: True})
            messages.append(opener)
        messages.append(AIMessage(reply, id=f"reply-{turn.turn_id}", additional_kwargs=dict(CODE_SOURCE)))
        await turn.agent.aupdate_state(turn.config, {**patch, "turn_id": turn.turn_id, "messages": messages},
                                       as_node="orchestrator")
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
    await ConversationThreadService(turn.db).repository.touch(turn.thread_id, last_turn_at=turn.asked_at)
    try:
        async for event in _orchestrate(turn, graph_input, context):
            events.put_nowait(event)
        answer = await _final_answer(turn, opener)
        if turn.kind == "button":
            state = await _state(turn)
            status = (state.get("booking_control_result") or {}).get("status")
            answer.ended_by = "stale_button" if status == "stale" else "button"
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
    current = current_interrupt(await turn.agent.aget_state(turn.config))
    if current:
        proposal = await ProposalService(turn.db).get(
            turn.user, current["value"]["proposal_id"], thread_id=turn.thread_id)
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
    protected: bool
    task: asyncio.Task | None = None
    subscribers: int = 0


# The application runs one worker. Reservations and published results survive
# restart in Mongo. These maps only coordinate live coroutines in that worker.
_RUNNING: dict[str, _Running] = {}
_ACTIVE_TURNS: dict[str, _Running] = {}
_THREAD_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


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


async def _resolve(db, user, question, client_message_id, thread_id, interrupt_id):
    if not isinstance(client_message_id, str) or not client_message_id.strip():
        raise _Rejected("invalid_request")
    if any(v is not None and (not isinstance(v, str) or not v.strip()) for v in (thread_id, interrupt_id)):
        raise _Rejected("invalid_request")
    request = _canonical(question, interrupt_id)
    user_id = str(user.id)
    ledger = TurnLedger(db)
    threads = ConversationThreadService(db)
    if thread_id is not None:
        owned = await threads.repository.owned(user_id, thread_id)
        if not owned:
            raise _Rejected("invalid_thread")
        thread_id = str(owned.id)
    record = await ledger.binding(user_id, client_message_id)
    previous = None
    if not record:
        asked_at = now_ms()
        implicit = thread_id is None or interrupt_id is None
        resolved = thread_id
        if resolved is None:
            thread, opened = await threads.current(user_id, asked_at)
            resolved = str(thread.id)
            previous = thread.previous_id if opened else None
        record = await ledger.reserve(user_id=user_id, thread_id=resolved, interrupt_id=interrupt_id,
                                      client_message_id=client_message_id, request=request,
                                      implicit=implicit, asked_at=asked_at)
    if (record["request"] != request or (thread_id and record["thread_id"] != thread_id)
            or (interrupt_id and interrupt_id != (record["interrupt_id"] or record.get("bound_interrupt_id")))):
        raise _Rejected("conflict")
    return ledger, record, previous


async def _supersede(thread_id: str, running: _Running):
    lock = _THREAD_LOCKS.setdefault(thread_id, asyncio.Lock())
    async with lock:
        previous = _ACTIVE_TURNS.get(thread_id)
        if previous and not previous.task.done():
            if not previous.protected:
                previous.task.cancel()
            await asyncio.wait({previous.task})
        _ACTIVE_TURNS[thread_id] = running


def _build_turn(db, user, ledger, record):
    turn_id, thread_id, asked_at = record["turn_id"], record["thread_id"], record["asked_at"]
    holder = SnapshotHolder(db, user, asked_at=asked_at, thread_id=thread_id, services=ledger, turn_id=turn_id)
    agent = build_salon_graph(db, user, holder)
    return _Turn(db, user, turn_id, thread_id, asked_at, record["kind"], ledger, holder, agent, {
        "configurable": {"thread_id": thread_id}, "recursion_limit": recursion_limit(agent),
        "callbacks": get_callbacks(), "metadata": get_trace_metadata(user_id=str(user.id), conversation_id=thread_id)})


async def _execute(db, user, ledger, record, previous, running, events) -> AgentEvent:
    turn_id, thread_id = record["turn_id"], record["thread_id"]
    record = await ledger.reservation(turn_id)
    if record.get("complete"):
        return AgentEvent("complete", record["complete"])
    if record["kind"] == "typed":
        quota = RateLimitService(db)
        key = f"chat:user:{user.id}"
        try:
            await quota.check_and_hit(key, settings.chat_max_per_hour, 3600, turn_id=turn_id)
        except RateLimitedError:
            seconds = await quota.retry_after_seconds(key, settings.chat_max_per_hour, 3600)
            return AgentEvent("error", {"code": "rate_limited", "message": too_fast_message(seconds),
                                        "retry_after_seconds": seconds})
    await _supersede(thread_id, running)
    try:
        events.put_nowait(AgentEvent("turn_started"))
        turn = _build_turn(db, user, ledger, record)
        if previous:
            await _consolidate(db, user, previous, turn.asked_at, turn.ids)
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
        payload = {"answer": answer.text, "proposal": proposal, "interrupt": current, "thread_id": thread_id,
                   "turn_id": turn_id, "client_message_id": record["client_message_id"]}
        request = record["request"]
        customer_text = request.get("message") or BUTTON_LABELS[request["action"]]
        saved = await ledger.complete(turn_id, payload, facts=answer.facts, ended_by=answer.ended_by,
                                      source=answer.source, customer_text=customer_text,
                                      answered_at=max(now_ms(), turn.asked_at))
        return AgentEvent("complete", saved)
    finally:
        if _ACTIVE_TURNS.get(thread_id) is running:
            del _ACTIVE_TURNS[thread_id]


async def run_turn(db: AsyncIOMotorDatabase, user: User, question: str | ResumeAction | ButtonReply, *,
                   client_message_id: str, thread_id: str | None = None,
                   interrupt_id: str | None = None) -> AsyncIterator[AgentEvent]:
    try:
        ledger, record, previous = await _resolve(db, user, question, client_message_id, thread_id, interrupt_id)
        if record.get("complete"):
            yield AgentEvent("complete", record["complete"])
            return
        turn_id = record["turn_id"]
        running = _RUNNING.get(turn_id)
        queue = None
        if running is None:
            running = _Running(protected=record["kind"] == "button")
            queue = asyncio.Queue()

            def finished(task):
                if _RUNNING.get(turn_id) is running:
                    del _RUNNING[turn_id]
                if not task.cancelled():
                    task.exception()  # detached socket, still retrieve any execution failure
                queue.put_nowait(None)

            _RUNNING[turn_id] = running
            running.task = asyncio.create_task(_execute(db, user, ledger, record, previous, running, queue))
            running.task.add_done_callback(finished)
        running.subscribers += 1
        try:
            if queue is not None:
                while (event := await queue.get()) is not None:
                    yield event
            yield await asyncio.shield(running.task)
        finally:
            running.subscribers -= 1
            if not running.subscribers and not running.protected and not running.task.done():
                running.task.cancel()
                await asyncio.wait({running.task})
    except _Rejected as exc:
        yield AgentEvent("error", {"code": exc.code, "message": TURN_ERROR_MESSAGE})
    except Exception:
        logger.exception("agent_turn_failed", extra={"user_id": str(user.id)})
        yield AgentEvent("error", {"message": TURN_ERROR_MESSAGE})
