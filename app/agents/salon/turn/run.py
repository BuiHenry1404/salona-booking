"""Turn coordinator for the thread-persistent SalonGraph.

Owns single-worker admission, ledger reservation, superseding replaceable writers,
composer lock, publication, and subscriber lifecycle (`run_turn` / `open_booking_thread`).
Gate resolution, crash recovery, and event streaming live in `recovery.py` and `stream.py`.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from typing import Any
from weakref import WeakValueDictionary

from langchain_core.messages import HumanMessage
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.memory.long_term import consolidate_memory
from app.agents.salon.memory.store import get_store
from app.agents.salon.orchestrator import graph as graph_module
from app.agents.salon.orchestrator.agent import recursion_limit
from app.agents.salon.orchestrator.graph import (  # noqa: F401
    build_salon_graph,
    get_salon_graph,
)
from app.agents.salon.orchestrator.state import SalonContext  # noqa: F401
from app.agents.salon.shared.context import SnapshotHolder, address_phrase
from app.agents.salon.shared.ledger import TurnLedger
from app.agents.salon.shared.templates import BUTTON_STALE_REPLY
from app.agents.salon.turn.events import AgentEvent, current_interrupt
from app.agents.salon.turn.recovery import (
    final_answer,
    live_projections,
    mark_dropped_reported,
    recover_checkpoint_answer,
    recover_fallback,
    recover_unpublished,
    resolve_gate_input,
    turn_projections,
)
from app.agents.salon.turn.stream import (
    LIMIT_ERRORS,
    log_turn_failure,
    stream_graph_events,
)
from app.agents.salon.turn.types import (
    BUTTON_LABELS,
    CUSTOMER_TEXT_MAX_CHARS,
    TURN_ERROR_MESSAGE,
    ButtonReply,
    ResumeAction,
    RunningTurn,
    TurnAnswer,
    TurnHandle,
    TurnRejected,
)
from app.core.clock import now_ms, now_utc, to_local
from app.core.config import settings
from app.core.errors import RateLimitedError
from app.core.langfuse import get_callbacks, get_trace_metadata
from app.core.logging import get_logger
from app.core.text import single_line
from app.models.user import User
from app.services.conversation_thread import ConversationThreadService
from app.services.proposal import ProposalService
from app.services.rate_limit import RateLimitService, too_fast_message

logger = get_logger(__name__)

# Single-worker live coroutine coordination; durable state survives restarts in MongoDB.
_INFLIGHT: set[asyncio.Future] = set()
_RUNNING: dict[str, RunningTurn] = {}
_ACTIVE_TURNS: dict[str, RunningTurn] = {}
_THREAD_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

# Module-level hook preserved for tests patching `run_module._orchestrate`.
_orchestrate = stream_graph_events


async def _shielded(awaitable: Awaitable[Any]) -> Any:
    """Run an awaitable to completion even if the caller's turn task is cancelled."""
    task = asyncio.ensure_future(awaitable)
    _INFLIGHT.add(task)
    task.add_done_callback(_INFLIGHT.discard)
    return await asyncio.shield(task)


async def _consolidate(
    db: AsyncIOMotorDatabase,
    user: User,
    previous_thread_id: str,
    now: datetime,
    ids: dict,
) -> None:
    """Consolidate long-term memory on the first turn of a new thread (best-effort, shielded)."""
    try:
        await _shielded(asyncio.wait_for(
            consolidate_memory(
                db, get_store(), user,
                previous_thread_id=previous_thread_id, now=now, turn_id=ids["turn_id"],
            ),
            timeout=settings.salon_memory_timeout_seconds,
        ))
    except Exception as exc:
        logger.warning(
            "memory_consolidate_failed",
            extra={**ids, "previous_thread_id": previous_thread_id, "error_type": type(exc).__name__},
        )


async def _graph_turn(turn: TurnHandle, record: dict, running: RunningTurn) -> TurnAnswer | None:
    request = record["request"]
    text = request.get("message", "")
    context = turn.context(question=text)
    opener = HumanMessage(text, id=turn.opener_id)
    recovered = await recover_checkpoint_answer(turn, record, context, opener)
    if recovered:
        return recovered
    graph_input = await resolve_gate_input(turn, record, context)
    try:
        async for event in _orchestrate(turn, graph_input, context):
            running.publish(event)
        state = dict((await turn.agent.aget_state(turn.config)).values or {})
        answer = final_answer(turn, state, opener)
        if answer is None:
            raise RuntimeError("turn_ended_without_reply")
        if answer.source == "code" and running.streamed_text:
            running.publish(AgentEvent("stream_reset", {}))
        return answer
    except Exception as exc:
        if running.streamed_text:
            running.publish(AgentEvent("stream_reset", {}))
        log_turn_failure(turn, exc)
        saved = await turn.ledger.reservation(turn.turn_id)
        if saved.get("decision"):
            recovered = await recover_checkpoint_answer(turn, saved, context, opener)
            if recovered:
                return recovered
        return await recover_fallback(turn, opener, context, limit=isinstance(exc, LIMIT_ERRORS))


# ---------------------------------------------------------------------------
# Thread open & admission helpers
# ---------------------------------------------------------------------------


async def open_booking_thread(db: AsyncIOMotorDatabase, user: User, *, thread_id=None) -> dict:
    """Expose an owned live confirmation gate on chat open without admitting a new turn."""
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
        await asyncio.wait({writer.task})


async def _open_gate(db: AsyncIOMotorDatabase, user: User, thread_id: str, day: str) -> dict:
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
        previous_id = snapshot.values.get("resume_turn_id") or snapshot.values.get("turn_id")
        if snapshot.next and previous_id:
            previous = await TurnLedger(db).reservation(previous_id)
            if previous and previous.get("dispatch_mode") and not previous.get("complete"):
                return result
        context = SalonContext(
            user_id, f"open-{thread_id}", thread_id, now, "", None, user=user, holder=holder,
        )
        await graph.ainvoke(
            {"prepare_only": True}, config, context=context,
            durability=graph_module.CHECKPOINT_DURABILITY,
        )
        snapshot = await graph.aget_state(config)
    current, projection = await live_projections(db, user, thread_id, snapshot)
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
    raise TurnRejected("invalid_request")


async def _resolve(db, user, question, client_message_id, thread_id, interrupt_id, selection):
    if not isinstance(client_message_id, str) or not client_message_id.strip():
        raise TurnRejected("invalid_request")
    if any(v is not None and (not isinstance(v, str) or not v.strip()) for v in (thread_id, interrupt_id)):
        raise TurnRejected("invalid_request")
    request = _canonical(question, interrupt_id)
    user_id = str(user.id)
    ledger = TurnLedger(db)
    threads = ConversationThreadService(db)
    if thread_id is not None:
        owned = await threads.owned(user_id, thread_id)
        if not owned:
            raise TurnRejected("invalid_thread")
        thread_id = str(owned.id)
    record = None
    if thread_id and interrupt_id:
        record = await ledger.reservation(ledger.identity(user_id, thread_id, interrupt_id, client_message_id))
    if record is None:
        bound = await ledger.binding(user_id, client_message_id)
        if not (thread_id and interrupt_id) or (
            bound
            and bound["thread_id"] == thread_id
            and (bound["interrupt_id"] or bound.get("bound_interrupt_id")) == interrupt_id
        ):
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
        record = await ledger.reserve(
            user_id=user_id,
            thread_id=resolved,
            interrupt_id=interrupt_id,
            client_message_id=client_message_id,
            request=request,
            implicit=implicit,
            asked_at=asked_at,
            open_thread=create,
            previous_thread_id=previous,
        )
    if (
        record["request"] != request
        or (thread_id and record["thread_id"] != thread_id)
        or (interrupt_id and interrupt_id != (record["interrupt_id"] or record.get("bound_interrupt_id")))
    ):
        raise TurnRejected("conflict")
    return ledger, record


async def _can_replace_at_gate(turn: TurnHandle, expected: str, previous: RunningTurn) -> bool:
    snapshot = await turn.agent.aget_state(turn.config)
    current = current_interrupt(snapshot)
    if current:
        return current["id"] == expected
    owner = snapshot.values.get("resume_turn_id") or snapshot.values.get("turn_id")
    if turn.kind != "typed" or not snapshot.next or owner != previous.turn_id:
        return False
    prior = await turn.ledger.reservation(owner)
    return prior is not None and prior.get("execution_interrupt_id") == expected


async def _supersede(turn: TurnHandle, running: RunningTurn, record: dict) -> None:
    thread_id = turn.thread_id
    lock = _THREAD_LOCKS.setdefault(thread_id, asyncio.Lock())
    async with lock:
        previous = _ACTIVE_TURNS.get(thread_id)
        if previous and not previous.task.done():
            if record.get("dispatch_mode"):
                raise TurnRejected("stale")
            expected = record.get("interrupt_id") or record.get("bound_interrupt_id")
            if expected and not previous.protected and not await _can_replace_at_gate(turn, expected, previous):
                raise TurnRejected("stale")
            if not previous.protected:
                previous.task.cancel()
            await asyncio.wait({previous.task})
        _ACTIVE_TURNS[thread_id] = running


def _build_turn(
    db: AsyncIOMotorDatabase,
    user: User,
    ledger: TurnLedger,
    record: dict,
    *,
    mark_protected: Callable[[], None] | None = None,
) -> TurnHandle:
    turn_id, thread_id, asked_at = record["turn_id"], record["thread_id"], record["asked_at"]
    holder = SnapshotHolder(db, user, asked_at=asked_at, thread_id=thread_id, turn_id=turn_id)
    agent = get_salon_graph(db)
    metadata = get_trace_metadata(user_id=str(user.id), conversation_id=thread_id)
    return TurnHandle(
        db, user, turn_id, thread_id, asked_at, record["kind"], ledger, holder, agent,
        {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": recursion_limit(agent),
            "callbacks": get_callbacks(),
            "metadata": {**metadata, "salon_turn_id": turn_id},
        },
        mark_protected=mark_protected,
    )


async def _publish(
    turn: TurnHandle,
    record: dict,
    answer: TurnAnswer,
    current,
    proposal,
    answered_at: datetime,
) -> AgentEvent:
    payload = {
        "answer": answer.text,
        "proposal": proposal,
        "interrupt": current,
        "thread_id": turn.thread_id,
        "turn_id": turn.turn_id,
        "client_message_id": record["client_message_id"],
    }
    thread = await ConversationThreadService(turn.db).owned(str(turn.user.id), turn.thread_id)
    if thread is not None:
        payload["thread_day"] = thread.day.isoformat()
    request = record["request"]
    customer_text = request.get("message") or BUTTON_LABELS[request["action"]]
    saved = await turn.ledger.complete(
        turn.turn_id,
        payload,
        facts=answer.facts,
        ended_by=answer.ended_by,
        source=answer.source,
        customer_text=customer_text,
        answered_at=max(answered_at, turn.asked_at),
    )
    return AgentEvent("complete", saved)


# ---------------------------------------------------------------------------
# Execution & public entrypoint
# ---------------------------------------------------------------------------


async def _execute(db, user, ledger, record, running: RunningTurn) -> AgentEvent:
    def _mark_protected() -> None:
        running.protected = True

    turn_id, thread_id = record["turn_id"], record["thread_id"]
    record = await ledger.reservation(turn_id)
    if record.get("complete"):
        return AgentEvent("complete", record["complete"])
    turn = None
    if record.get("dispatch_mode"):
        turn = _build_turn(db, user, ledger, record, mark_protected=_mark_protected)
        recovered = await recover_unpublished(turn, record, publish=_publish)
        if recovered:
            return recovered
    if record["kind"] == "typed":
        quota = RateLimitService(db)
        key = f"chat:user:{user.id}"
        try:
            await quota.check_and_hit(key, settings.chat_max_per_hour, 3600, turn_id=turn_id)
        except RateLimitedError:
            seconds = await quota.retry_after_seconds(key, settings.chat_max_per_hour, 3600)
            return AgentEvent(
                "error",
                {"code": "rate_limited", "message": too_fast_message(seconds), "retry_after_seconds": seconds},
            )
    previous = None
    threads = ConversationThreadService(db)
    if record.get("open_thread"):
        thread, opened = await threads.open_automatic(
            user_id=str(user.id),
            day=to_local(record["asked_at"]).date(),
            started_at=record["asked_at"],
            previous_id=record["previous_thread_id"],
            thread_id=thread_id,
        )
        if str(thread.id) != thread_id:
            raise TurnRejected("invalid_thread")
        if opened:
            previous = thread.previous_id
    if not record.get("dispatch_mode"):
        await threads.touch(thread_id, last_turn_at=record["asked_at"])
    running.admitted.set()
    turn = turn or _build_turn(db, user, ledger, record, mark_protected=_mark_protected)
    await _supersede(turn, running, record)
    try:
        running.publish(AgentEvent("turn_started"))
        if previous:
            await _consolidate(db, user, previous, turn.asked_at, turn.ids)
        # Composer lock: refuse fresh typed messages while a confirmation card is live.
        if record["kind"] == "typed" and not record.get("dispatch_mode"):
            pre_snap = await turn.agent.aget_state(turn.config)
            cur_int, cur_prop = await live_projections(db, user, turn.thread_id, pre_snap)
            if cur_int is not None and cur_prop is not None:
                await RateLimitService(db).refund(f"chat:user:{user.id}", turn_id=turn.turn_id)
                running.protected = True
                refusal = TurnAnswer(
                    text=f"Dạ {address_phrase(user)} bấm một nút trên thẻ xác nhận đang mở giúp em để tiếp tục ạ.",
                    source="code",
                    ended_by="answer",
                    facts=[],
                )
                return await _publish(turn, record, refusal, cur_int, cur_prop, now_ms())
        try:
            answer = await _graph_turn(turn, record, running)
        except TurnRejected as exc:
            if exc.code != "stale" or "proposal_id" not in record["request"]:
                raise
            address = (await turn.holder.current()).customer.address_phrase
            answer = TurnAnswer(BUTTON_STALE_REPLY.format(address=address), "code", "stale_button")
        if answer is None:
            await ledger.finish(turn_id, ended_by="error", answer_source="code")
            return AgentEvent("error", {"message": TURN_ERROR_MESSAGE})
        running.protected = True
        current, proposal = (None, None) if answer.ended_by == "stale_button" else await turn_projections(turn)
        event = await _publish(turn, record, answer, current, proposal, now_ms())
        if record["kind"] == "typed":
            post_snap = await turn.agent.aget_state(turn.config)
            await mark_dropped_reported(db, user, turn.thread_id, post_snap.values)
        return event
    finally:
        if _ACTIVE_TURNS.get(thread_id) is running:
            del _ACTIVE_TURNS[thread_id]


async def run_turn(
    db: AsyncIOMotorDatabase,
    user: User,
    question: str | ResumeAction | ButtonReply,
    *,
    client_message_id: str,
    thread_id: str | None = None,
    interrupt_id: str | None = None,
) -> AsyncIterator[AgentEvent]:
    try:
        running = None
        queue = None
        try:
            async with contextlib.AsyncExitStack() as selection:
                ledger, record = await _resolve(
                    db, user, question, client_message_id, thread_id, interrupt_id, selection,
                )
                if record.get("complete"):
                    await selection.aclose()
                    yield AgentEvent("complete", record["complete"])
                    return
                turn_id = record["turn_id"]
                running = _RUNNING.get(turn_id)
                if running is None:
                    running = RunningTurn(turn_id=turn_id, protected=record["kind"] == "button")
                    queue = asyncio.Queue()
                    running.queues.add(queue)

                    def finished(task):
                        if _RUNNING.get(turn_id) is running:
                            del _RUNNING[turn_id]
                        if not task.cancelled():
                            task.exception()
                        running.admitted.set()
                        running.close()

                    _RUNNING[turn_id] = running
                    running.task = asyncio.create_task(_execute(db, user, ledger, record, running))
                    running.task.add_done_callback(finished)
                    running.subscribers += 1
                    await running.admitted.wait()
                else:
                    running.subscribers += 1
                    await running.admitted.wait()
                    queue = running.attach_subscriber()
            if queue is not None:
                while (event := await queue.get()) is not None:
                    yield event
            yield await asyncio.shield(running.task)
        finally:
            if running is not None:
                if queue is not None:
                    running.queues.discard(queue)
                running.subscribers -= 1
                if not running.subscribers and not running.protected and not running.task.done():
                    running.task.cancel()
                    await asyncio.wait({running.task})
    except TurnRejected as exc:
        yield AgentEvent("error", {"code": exc.code, "message": TURN_ERROR_MESSAGE})
    except Exception:
        logger.exception("agent_turn_failed", extra={"user_id": str(user.id)})
        yield AgentEvent("error", {"message": TURN_ERROR_MESSAGE})
