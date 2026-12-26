"""Native graph entry, DB decisions and durable suspension across customer turns."""
import asyncio
from datetime import timedelta

import httpx
import openai
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.mongodb import MongoDBSaver
from langgraph.types import Command
from pymongo import MongoClient

from app.agents import checkpoint
from app.agents.salon.orchestrator import agent, middleware
from app.agents.salon.orchestrator import graph as graph_module
from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.ledger import TurnLedger
from app.core.clock import now_utc, to_local
from app.models.proposal import RetimeRevisionDoc
from app.repositories.proposal import ProposalRepository
from app.services.proposal import ProposalService
from app.services.proposal_validator import ProposalValidator
from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI
from tests.fakes import Hang, scripted, tool_call
from tests.salon.orchestrator.test_middleware import THREAD_ID, _pending, recorder
from tests.salon.subagents import (
    a_user,
    default_hours,
    moment,
    result,
    seed_mock_catalogue,
    seed_services,
    tomorrow_at,
    use_model,
)

CONFIG = {"configurable": {"thread_id": THREAD_ID}}


def _model_filter():
    return openai.BadRequestError(
        "Filtered",
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
        body={"code": "content_filter", "message": "sensitive provider details"},
    )


def _queued_req(
    intent_id: str,
    hour: int | None,
    service_ids: list[str] = (),
    *,
    kind: str = "book",
    target=None,
    asked_at=None,
) -> dict:
    at = tomorrow_at(hour) if hour is not None else None
    base_day = at if at is not None else (target.start_at if target is not None else tomorrow_at(10))
    now = asked_at or now_utc()
    return {
        "intent_id": intent_id,
        "kind": kind,
        "service_ids": list(service_ids),
        "service_wanted": kind == "book" and bool(service_ids),
        "day": {"iso": to_local(base_day).date().isoformat(), "spoken": "ngày mai"},
        "held": moment(at) if at is not None else None,
        "target_id": str(target.id) if target is not None else None,
        "previous_at": moment(target.start_at) if target is not None else None,
        "asks": [],
        "opened_turn_id": "seed",
        "progress_turn_id": "seed",
        "expires_at": (now + timedelta(minutes=30)).isoformat(),
    }


async def _seed_queued_proposal(db, user, primary: dict, queued: list[dict], *, asked_at, thread_id: str = THREAD_ID):
    validated = await ProposalValidator(db).validate(user, primary, asked_at=asked_at)
    assert validated["status"] == "valid", validated
    recovery = {
        "request": {**primary, "next_requests": list(queued)},
        "commit_turn_id": "seed",
        "dropped_reported": False,
    }
    return await ProposalService(db).create_from_intent(
        user,
        thread_id=thread_id,
        intent=primary,
        validated=validated,
        recovery=recovery,
        asked_at=asked_at,
    )


async def _seed_retime_proposal(
    db,
    user,
    *,
    kind: str = "book",
    day: str,
    day_spoken: str,
    service_ids: list[str] = (),
    target_id: str | None = None,
    previous_at: dict | None = None,
    next_requests: list[dict] = (),
    source_proposal_id: str = "p-ttl",
    expires_at,
    created_at=None,
    thread_id: str = THREAD_ID,
):
    now = created_at or now_utc() - timedelta(minutes=2)
    rev = RetimeRevisionDoc(
        kind=kind,
        day=day,
        day_spoken=day_spoken,
        service_ids=list(service_ids),
        target_id=target_id,
        previous_at=previous_at,
        next_requests=list(next_requests),
        source_proposal_id=source_proposal_id,
        expires_at=expires_at,
    )
    return await ProposalRepository(db).insert(
        {
            "intent_id": f"retime-{source_proposal_id}",
            "assembly_key": f"k-retime-{source_proposal_id}",
            "kind": kind,
            "start_at": tomorrow_at(15),
            "duration_minutes": 45,
            "service_ids": list(service_ids),
            "appointment_id": target_id,
            "status": "superseded",
            "expires_at": now + timedelta(minutes=10),
            "retime_revision": rev.model_dump(),
        },
        user_id=str(user.id),
        thread_id=thread_id,
        now=now,
    )


@pytest.fixture
async def harness(test_db, monkeypatch):
    from app.agents.salon.orchestrator.graph import build_salon_graph

    user = await a_user(test_db)
    await default_hours(test_db)
    model = recorder([])
    ledger = TurnLedger(test_db)
    monkeypatch.setattr(agent, "build_chat_model", lambda **kwargs: model)
    monkeypatch.setattr(middleware, "build_chat_model", lambda **kwargs: scripted([]))

    async def build(turn_id, question="", *, kind="typed"):
        at = now_utc() + timedelta(seconds=1)
        ctx = SalonContext(str(user.id), turn_id, THREAD_ID, at, question, None)
        await ledger.start(turn_id=turn_id, user_id=ctx.user_id, thread_id=THREAD_ID, asked_at=at, kind=kind)
        holder = SnapshotHolder(test_db, user, asked_at=at, thread_id=THREAD_ID, turn_id=turn_id)
        graph = build_salon_graph(test_db, user, holder)
        return graph, ctx

    return user, model, build


async def prepare(build):
    graph, ctx = await build("prepare")
    await graph.ainvoke({"prepare_only": True}, CONFIG, context=ctx)
    state = await graph.aget_state(CONFIG)
    assert state.values["prepare_only"] is False
    assert not state.values.get("last_customer_at")
    assert not state.values.get("messages")
    return state.interrupts[0]


def resume(current, action, **data):
    return Command(resume={current.id: {"action": action, "client_message_id": "client-id", **data}})


async def test_resume_after_restart(test_db, harness):
    user, model, build = harness
    proposal = await _pending(test_db, user)
    with MongoClient(TEST_MONGO_URI) as first:
        checkpoint.set_checkpointer(MongoDBSaver(first, db_name=TEST_DB_NAME, serde=checkpoint.make_serde()))
        current = await prepare(build)
        assert current.value["proposal_id"] == str(proposal.id)
        assert [item["action"] for item in current.value["actions"]] == ["approve", "change_time", "reject"]
    with MongoClient(TEST_MONGO_URI) as second:
        checkpoint.set_checkpointer(MongoDBSaver(second, db_name=TEST_DB_NAME, serde=checkpoint.make_serde()))
        graph, ctx = await build("accept", kind="button")
        state = await graph.ainvoke(resume(current, "approve"), CONFIG, context=ctx)
        assert state["turn_id"] == ctx.turn_id
        assert state["decision_status"] == "decided"
        assert state["proposal_interrupt_payload"] is None
        assert (await graph.aget_state(CONFIG)).next == ()
    assert model.calls == []
    assert await test_db.appointments.count_documents({"status": "booked"}) == 1


@pytest.mark.parametrize("action", ["approve", "message"])
async def test_expired_button_vs_message(test_db, harness, action):
    user, model, build = harness
    proposal = await _pending(test_db, user)
    current = await prepare(build)
    await test_db.proposals.update_one({"_id": proposal.id}, {"$set": {"expires_at": now_utc()}})
    text = "Chào em" if action == "message" else ""
    graph, ctx = await build("expired", text, kind="typed" if text else "button")
    model.replies.append(AIMessage("Dạ em chào chị ạ."))
    state = await graph.ainvoke(resume(current, action, **({"message": text} if text else {})), CONFIG, context=ctx)
    assert len(model.calls) == bool(text)
    assert (await graph.aget_state(CONFIG)).next == ()
    if text:
        assert [m.text for m in state["messages"] if isinstance(m, HumanMessage)] == [text]
    else:
        assert state["decision_status"] == "stale"
    assert (await test_db.proposals.find_one({"_id": proposal.id}))["status"] == "expired"
    assert await test_db.appointments.count_documents({}) == 0


@pytest.mark.parametrize("filtered", [False, True], ids=["inquiry_reissues_interrupt", "fallback_preserves_pending"])
async def test_inquiry_reissues_interrupt(test_db, harness, filtered):
    user, model, build = harness
    proposal = await _pending(test_db, user)
    before = await test_db.proposals.find_one({"_id": proposal.id})
    current = await prepare(build)
    model.replies.append(_model_filter() if filtered else AIMessage("Dạ em chào chị ạ."))
    graph, ctx = await build("inquiry", "Chào em")
    state = await graph.ainvoke(resume(current, "message", message=ctx.question), CONFIG, context=ctx)
    new, = (await graph.aget_state(CONFIG)).interrupts
    assert new.id != current.id and new.value == current.value
    assert state["last_customer_at"] == ctx.asked_at.isoformat()
    assert len(model.calls) == 1
    assert bool(state["messages"][-1].additional_kwargs.get("salon_source")) == filtered
    assert before == await test_db.proposals.find_one({"_id": proposal.id})
    assert await test_db.appointments.count_documents({}) == 0


async def test_prepare_only_after_cancel(test_db, harness):
    user, model, build = harness
    await _pending(test_db, user)
    current = await prepare(build)
    model.replies.extend([Hang(), AIMessage("Dạ em chào chị ạ.")])
    graph, ctx = await build("cancelled", "Tin dở")
    running = asyncio.create_task(graph.ainvoke(resume(current, "message", message=ctx.question), CONFIG, context=ctx))
    async with asyncio.timeout(5):
        while not model.calls:
            await asyncio.sleep(0.01)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    lost = await graph.aget_state(CONFIG)
    assert lost.interrupts == () and lost.next == ("orchestrator",)
    graph, ctx = await build("recover", "Tin mới")
    await graph.ainvoke({"prepare_only": True}, CONFIG, context=ctx)
    restored = await graph.aget_state(CONFIG)
    replacement, = restored.interrupts
    assert replacement.id != current.id and replacement.value == current.value
    assert restored.values["last_customer_at"] == lost.values["last_customer_at"]
    assert len(model.calls) == 1
    state = await graph.ainvoke(resume(replacement, "message", message=ctx.question), CONFIG, context=ctx)
    assert len(model.calls) == 2
    assert [m.text for m in state["messages"] if isinstance(m, HumanMessage)] == ["Tin dở", "Tin mới"]


async def test_ordinary_after_cancel_uses_new_question(test_db, harness):
    user, model, build = harness
    row = await _pending(test_db, user)
    gate = await prepare(build)
    graph, ctx = await build("lost", "Lượt trước")
    model.replies.extend([Hang(), AIMessage("Dạ vâng ạ.")])
    running = asyncio.create_task(graph.ainvoke(resume(gate, "message", message=ctx.question), CONFIG, context=ctx))
    async with asyncio.timeout(5):
        while not model.calls:
            await asyncio.sleep(0.01)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    await test_db.proposals.update_one({"_id": row.id}, {"$set": {"status": "rejected"}})
    graph, ctx = await build("new", "Lượt mới")
    state = await graph.ainvoke({}, CONFIG, context=ctx)
    assert [m.text for m in state["messages"] if isinstance(m, HumanMessage)] == ["Lượt trước", "Lượt mới"]


async def test_cancel_change_time_rejected(test_db, harness):
    from app.services.appointment import AppointmentService
    from tests.proposal_fixtures import prepare_proposal
    from tests.salon.subagents import tomorrow_at

    user, model, build = harness
    target = await AppointmentService(test_db).create(user, tomorrow_at(10), None)
    proposal = await prepare_proposal(test_db, user, "cancel", tomorrow_at(10), thread_id=THREAD_ID, target=target)
    current = await prepare(build)
    assert [a["action"] for a in current.value["actions"]] == ["approve", "reject"]
    graph, ctx = await build("invalid", kind="button")
    before = await test_db.proposals.find_one({"_id": proposal.id})
    state = await graph.ainvoke(resume(current, "change_time"), CONFIG, context=ctx)
    assert state["decision_status"] == "invalid_action"
    assert "chỉ có thể xác nhận hoặc từ chối" in state["messages"][-1].text
    assert (await test_db.proposals.find_one({"_id": proposal.id})) == before
    assert (await test_db.appointments.find_one({"_id": target.id}))["status"] == "booked"
    assert model.calls == []


async def test_change_time_creates_retime_revision(test_db, harness):
    user, model, build = harness
    row = await _pending(test_db, user)
    gate = await prepare(build)
    graph, ctx = await build("change-time", kind="button")
    state = await graph.ainvoke(resume(gate, "change_time"), CONFIG, context=ctx)
    assert "booking_intent" not in state and "retime_revision" not in state
    rev = await ProposalService(test_db).active_retime_revision(user, thread_id=THREAD_ID, now=ctx.asked_at)
    assert rev is not None and rev.kind == "book" and rev.source_proposal_id == str(row.id)
    assert "khung giờ nào" in state["messages"][-1].text
    assert (await test_db.proposals.find_one({"_id": row.id}))["status"] == "superseded"
    assert (await graph.aget_state(CONFIG)).next == () and model.calls == []


async def test_turn_start_keeps_outer_results():
    from langgraph.runtime import Runtime

    from app.agents.salon.orchestrator.middleware.turn_start import TurnStartMiddleware

    dangling = tool_call("service_task", {"request": "search", "purpose": "inquiry"})
    dangling.id = "dangling"
    ctx = SalonContext("u", "recovered", THREAD_ID, now_utc(), "Chào", None)
    state = {
        "messages": [AIMessage("Chào"), dangling],
        "turn_id": ctx.turn_id,
        "decision_status": "decided",
        "dropped_notices": [],
    }
    patch = await TurnStartMiddleware().abefore_agent(state, Runtime(context=ctx))
    assert list(patch) == ["messages"] and [m.id for m in patch["messages"]] == ["dangling"]


async def test_nested_tool_rounds_at_budget(test_db, harness, monkeypatch):
    from app.core.config import settings

    _, model, build = harness
    monkeypatch.setattr(settings, "salon_model_calls_per_turn", 3)
    use_model(monkeypatch, scripted([tool_call("get_shop_hours", {}), result(status="ok")]))
    model.replies.extend([
        tool_call("shop_info_task", {"request": "Check hours"}),
        tool_call("remember_address", {"form": "cô"}),
        AIMessage("Dạ tiệm mở từ 8 giờ sáng ạ."),
    ])
    graph, ctx = await build("rounds", "Mấy giờ mở cửa?")
    child, = (g for n, g in graph.get_subgraphs() if n == "orchestrator")
    count = sum(1 for g in (graph, child) for n in g.nodes if n not in {"__start__", "__end__"})
    limit = agent.recursion_limit(graph)
    assert limit == count * 4
    events = [e async for e in graph.astream_events({}, {**CONFIG, "recursion_limit": limit}, context=ctx, version="v2")]
    state = (await graph.aget_state(CONFIG)).values
    assert len(model.calls) == 3
    assert "verify_retries" not in state and "verify_route" not in state
    assert "8 giờ" in state["messages"][-1].text
    for name in ("shop_info_task", "get_shop_hours"):
        assert [e["event"] for e in events if e["name"] == name and e["event"] in {
            "on_tool_start", "on_tool_end"}] == ["on_tool_start", "on_tool_end"]


async def test_runner_emits_one_complete_with_native_pause_and_resumes_it(test_db, monkeypatch):
    from app.agents.salon.turn.run import ButtonReply, run_turn
    from tests.salon.turn.test_run import a_proposal

    user = await a_user(test_db)
    await default_hours(test_db)
    model = recorder([AIMessage("Dạ em chào chị ạ.")])
    monkeypatch.setattr(agent, "build_chat_model", lambda **kwargs: model)
    monkeypatch.setattr(middleware, "build_chat_model", lambda **kwargs: scripted([]))
    row = await a_proposal(test_db, user)
    first = [e async for e in run_turn(test_db, user, "Chào em", client_message_id="hello")]
    assert [e.type for e in first] == ["turn_started", "complete"]
    interrupt = first[-1].data["interrupt"]
    assert interrupt["id"] and interrupt["value"]["proposal_id"] == first[-1].data["proposal"]["id"] == str(row.id)
    second = [e async for e in run_turn(test_db, user, ButtonReply(str(row.id), "yes"), client_message_id="accept")]
    assert [e.type for e in second] == ["turn_started", "complete"]
    assert second[-1].data["interrupt"] is second[-1].data["proposal"] is None
    assert await test_db.appointments.count_documents({"status": "booked"}) == 1
    assert len(model.calls) == 1


async def test_exact_button_retry_renders_committed_receipt_after_lost_checkpoint(test_db, harness):
    from app.agents.salon.orchestrator.decide import decide_and_advance

    user, model, build = harness
    row = await _pending(test_db, user)
    gate = await prepare(build)
    graph, ctx = await build("decision-retry", kind="button")
    ledger = TurnLedger(test_db)
    holder = SnapshotHolder(test_db, user, asked_at=ctx.asked_at, thread_id=THREAD_ID, turn_id=ctx.turn_id)
    await decide_and_advance(
        test_db,
        user,
        proposal_id=str(row.id),
        label="approve",
        change=None,
        thread_id=THREAD_ID,
        holder=holder,
        asked_at=ctx.asked_at,
        ledger=ledger,
        turn_id=ctx.turn_id,
    )
    state = await graph.ainvoke(resume(gate, "approve"), CONFIG, context=ctx)
    assert state["decision_status"] == "decided"
    assert "đặt xong" in state["messages"][-1].text
    assert await test_db.appointments.count_documents({}) == 1 and model.calls == []


async def test_fallback_preserves_pending_after_guard_exception(test_db, monkeypatch):
    from app.agents.salon.turn.run import run_turn
    from tests.salon.turn.test_run import thread_messages

    user = await a_user(test_db)
    await default_hours(test_db)
    slot_iso = tomorrow_at(17).isoformat()
    model = recorder([
        tool_call("appointment_task", {"request": "Validate 5pm tomorrow", "purpose": "book"}),
        tool_call("propose_book", {"start_at": slot_iso, "service_ids": []}),
        AIMessage("Dạ em đã đặt xong lịch lúc 5 giờ chiều mai rồi ạ."),
    ])
    monkeypatch.setattr(agent, "build_chat_model", lambda **kwargs: model)
    monkeypatch.setattr(middleware, "build_chat_model", lambda **kwargs: scripted([]))

    def _boom_finalize(*args, **kwargs):
        async def _fail(state, runtime):
            raise RuntimeError("finalize_reply unavailable")

        return _fail

    monkeypatch.setattr(graph_module, "build_finalize_reply_node", _boom_finalize)
    use_model(monkeypatch, scripted([
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 5, "part_of_day": "chieu", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": slot_iso}),
        result(status="ok"),
    ]))

    events = [e async for e in run_turn(test_db, user, "Đặt cho chị 5 giờ chiều mai nhé.", client_message_id="book")]
    assert [e.type for e in events].count("complete") == 1
    data = events[-1].data
    assert "đề xuất" in data["answer"] and data["interrupt"]["value"]["proposal_id"] == data["proposal"]["id"]
    messages = await thread_messages(test_db, user)
    assert messages[-1].text == data["answer"] and messages[-1].additional_kwargs["salon_source"] == "code"
    assert all(c["name"] != "TurnOutcomeDict" for m in messages for c in getattr(m, "tool_calls", []))
    assert await test_db.proposals.count_documents({"status": "pending"}) == 1


@pytest.mark.parametrize("action", ["expire", "approve", "reject"])
async def test_blocked_queue_expires_or_advances_at_the_gate(test_db, harness, action):
    from bson import ObjectId

    user, model, build = harness
    ids = await seed_services(test_db)
    _, seed_ctx = await build("seed-queue")
    await _seed_queued_proposal(
        test_db,
        user,
        _queued_req("first", 10, [ids["Sơn gel"]], asked_at=seed_ctx.asked_at),
        [_queued_req("second", 14, [ids["Sơn gel"]], asked_at=seed_ctx.asked_at)],
        asked_at=seed_ctx.asked_at,
    )
    gate = await prepare(build)
    original = gate.value["proposal_id"]
    if action == "expire":
        await test_db.proposals.update_one({"_id": ObjectId(original)}, {"$set": {"expires_at": now_utc()}})
    graph, ctx = await build("queue-action", kind="button")
    state = await graph.ainvoke(resume(gate, "approve" if action == "expire" else action), CONFIG, context=ctx)
    snapshot = await graph.aget_state(CONFIG)
    assert model.calls == []
    if action == "expire":
        assert state["decision_status"] == "stale"
        assert snapshot.next == ()
        assert await test_db.proposals.count_documents({}) == 1
    else:
        new, = snapshot.interrupts
        record = await TurnLedger(test_db).decision_for_turn(
            user_id=str(user.id), thread_id=THREAD_ID, turn_id=ctx.turn_id,
        )
        promoted = await ProposalService(test_db).get_live_pending(user, thread_id=THREAD_ID)
        assert new.id != gate.id and new.value["proposal_id"] != original
        assert promoted is not None and promoted.intent_id == "second"
        assert new.value["proposal_id"] == str(promoted.id)
        assert record is not None and record.decision.proposal_id == original
        assert await test_db.proposals.count_documents({"status": "pending"}) == 1


@pytest.mark.parametrize("activity", ["before_deadline", "at_deadline", "prepare_only"])
async def test_semantic_ttl_uses_trusted_customer_activity(test_db, harness, activity):
    ids = await seed_services(test_db)
    user, model, build = harness
    graph, ctx = await build("activity", "Chào em")
    day = to_local(tomorrow_at(15)).date()
    retime_prop = await _seed_retime_proposal(
        test_db,
        user,
        day=day.isoformat(),
        day_spoken=moment(tomorrow_at(15))["spoken"].split(", ", 1)[0],
        service_ids=[ids["Sơn gel"]],
        source_proposal_id="p-ttl",
        expires_at=ctx.asked_at + timedelta(seconds=int(activity == "before_deadline")),
    )
    model.replies.append(AIMessage("Dạ em chào chị ạ."))
    state = await graph.ainvoke({"prepare_only": activity == "prepare_only"}, CONFIG, context=ctx)
    active_rev = await ProposalService(test_db).active_retime_revision(user, thread_id=THREAD_ID, now=ctx.asked_at)
    if activity == "at_deadline":
        assert active_rev is None
        assert len(state["dropped_notices"]) == 1
        assert state["dropped_retime_proposal_ids"] == [str(retime_prop.id)]
        assert "Sơn gel" in state["dropped_notices"][0]
        assert "chưa làm" in state["messages"][-1].text
    elif activity == "before_deadline":
        assert active_rev is not None and active_rev.day == day.isoformat()
        assert state["dropped_notices"] == []
        assert state["dropped_retime_proposal_ids"] == []
    else:
        saved = await test_db.proposals.find_one({"_id": retime_prop.id})
        assert saved["retime_revision"]["dropped_reported"] is False
        assert not state.get("messages") and not state.get("last_customer_at") and model.calls == []


async def test_entry_resets_prior_turn(harness):
    _, model, build = harness
    graph, ctx = await build("fresh", "Chào em")
    stale = {
        "turn_id": "old",
        "turn_kind": "button",
        "decision_status": "stale",
        "decision_route": "__end__",
        "dropped_notices": ["old notice"],
        "dropped_proposal_ids": ["old-prop"],
        "dropped_retime_proposal_ids": ["old-retime"],
    }
    await graph.aupdate_state(CONFIG, stale, as_node="orchestrator")
    model.replies.append(AIMessage("Dạ em chào chị ạ."))
    value = await graph.ainvoke({}, CONFIG, context=ctx)
    removed = {
        "booking_intent",
        "booking_committed_turn_id",
        "booking_commit_result",
        "booking_control_result",
        "pending_outcome",
        "retime_revision",
        "pending_decided",
    }
    assert removed.isdisjoint(value)
    assert "verify_retries" not in value
    assert "verify_route" not in value
    assert value["decision_status"] is None
    assert value["decision_route"] == "prepare_approval"
    assert value["dropped_notices"] == []
    assert value["dropped_proposal_ids"] == []
    assert value["dropped_retime_proposal_ids"] == []
    assert value["turn_kind"] == "typed"
    assert value["turn_id"] == ctx.turn_id


async def test_plain_input_replaces_an_unprocessed_gate_response(test_db, harness):
    """A new input can arrive after the gate returned but before its entry ran."""
    user, model, build = harness
    row = await _pending(test_db, user)
    gate = await prepare(build)
    graph, ctx = await build("new-customer-turn", "Tin mới")
    await graph.aupdate_state(CONFIG, {"resume_request": {"action": "approve", "client_message_id": "old"},
                                       "resume_turn_id": "interrupted-older-turn"}, as_node="approval_gate")
    model.replies.append(AIMessage("Dạ em chào chị ạ."))
    state = await graph.ainvoke({}, CONFIG, context=ctx)
    assert model.calls and state["messages"][0].text == ctx.question
    assert state["proposal_interrupt_payload"] == gate.value
    assert (await test_db.proposals.find_one({"_id": row.id}))["status"] == "pending"
    assert await test_db.appointments.count_documents({}) == 0


async def test_production_ledger_contains_successful_service_evidence(test_db, monkeypatch):
    from app.agents.salon.turn.run import run_turn

    user = await a_user(test_db)
    await default_hours(test_db)
    ids = await seed_services(test_db)
    model = recorder([
        tool_call("service_task", {"request": "Find gel price", "purpose": "inquiry"}),
        AIMessage("Dạ sơn gel giá từ 120 đến 180 nghìn ạ."),
    ])
    monkeypatch.setattr(agent, "build_chat_model", lambda **kwargs: model)
    monkeypatch.setattr(middleware, "build_chat_model", lambda **kwargs: scripted([]))
    use_model(monkeypatch, scripted([tool_call("get_service", {"service_id": ids["Sơn gel"]}), result(status="ok")]))
    events = [e async for e in run_turn(test_db, user, "Sơn gel giá bao nhiêu?", client_message_id="price")]
    assert events[-1].type == "complete"
    row = await test_db.salon_turns.find_one({"user_id": str(user.id)})
    assert [f["service_id"] for f in row["facts"] if f["kind"] == "service"] == [ids["Sơn gel"]]


async def test_old_decision_receipt_cannot_decide_a_different_live_proposal(test_db, harness):
    from app.agents.salon.orchestrator.decide import decide_and_advance

    user, model, build = harness
    first = await _pending(test_db, user)
    graph, ctx = await build("existing-decision", kind="button")
    ledger = TurnLedger(test_db)
    holder = SnapshotHolder(test_db, user, asked_at=ctx.asked_at, thread_id=THREAD_ID, turn_id=ctx.turn_id)
    await decide_and_advance(
        test_db,
        user,
        proposal_id=str(first.id),
        label="reject",
        change=None,
        thread_id=THREAD_ID,
        holder=holder,
        asked_at=ctx.asked_at,
        ledger=ledger,
        turn_id=ctx.turn_id,
    )
    second = await _pending(test_db, user, hour=17)
    gate = await prepare(build)
    assert gate.value["proposal_id"] == str(second.id)
    state = await graph.ainvoke(resume(gate, "approve"), CONFIG, context=ctx)
    assert (await test_db.proposals.find_one({"_id": second.id}))["status"] == "pending"
    assert state["decision_status"] == "stale"
    assert state["proposal_interrupt_payload"] is None
    assert (await graph.aget_state(CONFIG)).next == ()
    assert await test_db.appointments.count_documents({}) == 0 and model.calls == []


async def test_invalid_resume_leaves_the_original_gate_and_history_intact(test_db, harness):
    from pydantic import ValidationError

    user, model, build = harness
    await _pending(test_db, user)
    gate = await prepare(build)
    graph, ctx = await build("invalid-text", "")
    with pytest.raises(ValidationError):
        await graph.ainvoke(resume(gate, "message", message="  "), CONFIG, context=ctx)
    snapshot = await graph.aget_state(CONFIG)
    assert [i.id for i in snapshot.interrupts] == [gate.id]
    assert not snapshot.values.get("messages") and model.calls == []


async def test_runner_rejects_empty_text_without_consuming_pending_gate(test_db, monkeypatch):
    from app.agents.salon.turn.run import run_turn
    from tests.salon.turn.test_run import a_proposal, latest_thread_id

    user = await a_user(test_db)
    await default_hours(test_db)
    model = recorder([AIMessage("Dạ em chào chị ạ.")])
    monkeypatch.setattr(agent, "build_chat_model", lambda **kwargs: model)
    monkeypatch.setattr(middleware, "build_chat_model", lambda **kwargs: scripted([]))
    await a_proposal(test_db, user)
    first = [e async for e in run_turn(test_db, user, "Chào em", client_message_id="open")]
    config = {"configurable": {"thread_id": await latest_thread_id(test_db, user)}}
    before = await checkpoint.get_checkpointer().aget_tuple(config)
    second = [e async for e in run_turn(test_db, user, "   ", client_message_id="empty")]
    assert second[-1].type == "error"
    after = await checkpoint.get_checkpointer().aget_tuple(config)
    assert before.checkpoint["id"] == after.checkpoint["id"]
    assert first[-1].data["interrupt"] and len(model.calls) == 1


async def test_reentered_server_turn_keeps_its_successful_commit_fence(test_db, harness, monkeypatch):
    _, model, build = harness
    graph, ctx = await build("same-operation", "Đặt lịch 3 giờ và 4 giờ chiều mai")
    slot_15 = tomorrow_at(15).isoformat()
    slot_16 = tomorrow_at(16).isoformat()
    use_model(monkeypatch, scripted([
        tool_call("parse_time", {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 3, "part_of_day": "chieu", "purpose": "booking_slot"}),
        tool_call("parse_time", {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 4, "part_of_day": "chieu", "purpose": "booking_slot"}),
        result(status="ok"),
    ]))
    model.replies.extend([
        tool_call("appointment_task", {"request": "Check 3pm and 4pm tomorrow", "purpose": "book"}),
        tool_call("propose_book", {"start_at": slot_15, "service_ids": []}),
        tool_call("propose_book", {"start_at": slot_16, "service_ids": []}),
        AIMessage("Dạ em đã tạo đề xuất đặt lịch lúc 3 giờ chiều mai và xếp tiếp lịch 4 giờ chiều mai ạ."),
        AIMessage("Dạ em đã tạo đề xuất đặt lịch lúc 3 giờ chiều mai để chị xác nhận ạ."),
    ])
    first = await graph.ainvoke({}, CONFIG, context=ctx)
    state = await graph.ainvoke({}, CONFIG, context=ctx)
    assert state["proposal_interrupt_payload"]["proposal_id"] == first["proposal_interrupt_payload"]["proposal_id"]
    assert await test_db.proposals.count_documents({}) == 1
    saved = await test_db.proposals.find_one({})
    assert saved["recovery"]["commit_turn_id"] == ctx.turn_id
    assert len(saved["recovery"]["request"]["next_requests"]) == 1
    assert [m.text for m in state["messages"] if isinstance(m, HumanMessage)] == [ctx.question]


async def test_direct_slot_conflict_without_alternatives_sets_retime_revision(test_db, harness, monkeypatch):
    from app.core.config import settings
    from app.services.appointment import AppointmentService
    from app.services.shop import ShopService

    user, model, build = harness
    await ShopService(test_db).set_hours("15:00", "16:00", [])
    await _pending(test_db, user)
    gate = await prepare(build)
    other = await a_user(test_db, phone="0987654321")
    await AppointmentService(test_db).create(other, tomorrow_at(15), None)
    monkeypatch.setattr(settings, "shop_phone", "0901111222")

    graph, ctx = await build("full-day", kind="button")
    state = await graph.ainvoke(resume(gate, "approve"), CONFIG, context=ctx)
    record = await TurnLedger(test_db).decision_for_turn(
        user_id=str(user.id), thread_id=THREAD_ID, turn_id=ctx.turn_id,
    )
    assert record is not None and record.decision.reason == "slot_taken" and record.decision.nearest == []
    rev = await ProposalService(test_db).active_retime_revision(user, thread_id=THREAD_ID, now=ctx.asked_at)
    assert rev is not None and rev.kind == "book"
    assert "retime_revision" not in state and "booking_intent" not in state
    assert (await graph.aget_state(CONFIG)).next == ()
    reply = state["messages"][-1].text
    assert "vừa có người đặt mất rồi" in reply and "giờ khác" in reply
    assert "Còn trống" not in reply and settings.shop_phone not in reply
    assert model.calls == [] and await test_db.appointments.count_documents({}) == 1


@pytest.mark.parametrize("closed", ["expired", "rejected"])
async def test_fresh_button_on_closed_proposal_ends_without_adopting_replacement(test_db, harness, closed):
    from bson import ObjectId

    user, model, build = harness
    ids = await seed_services(test_db)
    _, seed_ctx = await build("park-queue")
    await _seed_queued_proposal(
        test_db,
        user,
        _queued_req("first", 10, [ids["Sơn gel"]], asked_at=seed_ctx.asked_at),
        [_queued_req("queued", 14, [ids["Sơn gel"]], asked_at=seed_ctx.asked_at)],
        asked_at=seed_ctx.asked_at,
    )
    gate = await prepare(build)
    original = ObjectId(gate.value["proposal_id"])
    changes = {"expires_at": now_utc()} if closed == "expired" else {"status": "rejected"}
    await test_db.proposals.update_one({"_id": original}, {"$set": changes})
    replacement = await _pending(test_db, user, hour=17)
    before = await test_db.proposals.find_one({"_id": replacement.id})

    graph, ctx = await build("fresh-stale-button", kind="button")
    state = await graph.ainvoke(resume(gate, "approve"), CONFIG, context=ctx)
    assert state["decision_status"] == "stale"
    assert state["proposal_interrupt_payload"] is None
    assert (await graph.aget_state(CONFIG)).next == ()
    assert await test_db.proposals.count_documents({"status": "pending"}) == 1
    assert await test_db.proposals.find_one({"_id": replacement.id}) == before
    assert await test_db.appointments.count_documents({}) == 0 and model.calls == []


async def test_approval_payload_includes_service_names_and_move_target_services(test_db, harness):
    from app.agents.salon.orchestrator.graph import approval_payload
    from app.services.appointment import AppointmentService

    user, _, build = harness
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    start = now + timedelta(days=2)
    prop = await ProposalRepository(test_db).insert(
        {
            "intent_id": "p-rev",
            "assembly_key": "k-rev",
            "kind": "book",
            "start_at": start,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
            "recovery": {
                "request": {"intent_id": "p-rev", "kind": "book", "service_ids": [ids["Sơn gel"]], "next_requests": []},
                "commit_turn_id": "turn-42",
                "previous_digest": None,
                "dropped_reported": False,
            },
        },
        user_id=str(user.id),
        thread_id=THREAD_ID,
        now=now,
    )
    payload = approval_payload(prop, service_names=["Sơn gel"])
    assert "Sơn gel" in payload["summary"]
    assert [a["action"] for a in payload["actions"]] == ["approve", "change_time", "reject"]
    assert payload["actions"][0]["label"] == "Đồng ý"

    # Also verify prepare_approval resolves target appointment services when move has service_ids=[]
    await test_db.proposals.delete_one({"_id": prop.id})
    target = await AppointmentService(test_db).create(user, tomorrow_at(9), None, service_ids=[ids["Sơn gel"]])
    await ProposalRepository(test_db).insert(
        {
            "intent_id": "p-mv",
            "assembly_key": "k-mv",
            "kind": "move",
            "start_at": tomorrow_at(15),
            "duration_minutes": 45,
            "service_ids": None,
            "appointment_id": str(target.id),
            "target_snapshot": {"status": "booked", "start_at": target.start_at},
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
        },
        user_id=str(user.id),
        thread_id=THREAD_ID,
        now=now,
    )
    gate = await prepare(build)
    assert "Sơn gel" in gate.value["summary"]


async def test_prepare_approval_projects_live_proposal_purely_from_mongo(test_db, harness):
    user, _, build = harness
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    start = now + timedelta(days=2)
    prop = await ProposalRepository(test_db).insert(
        {
            "intent_id": "p-rev",
            "assembly_key": "k-rev",
            "kind": "book",
            "start_at": start,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
            "recovery": {
                "request": {
                    "intent_id": "p-rev",
                    "kind": "book",
                    "service_ids": [ids["Sơn gel"]],
                    "next_requests": [],
                },
                "commit_turn_id": "turn-42",
                "dropped_reported": False,
            },
        },
        user_id=str(user.id),
        thread_id=THREAD_ID,
        now=now,
    )
    graph, ctx = await build("turn-42")
    state = await graph.ainvoke({"prepare_only": True}, CONFIG, context=ctx)
    assert state["proposal_interrupt_payload"]["proposal_id"] == str(prop.id)
    assert "Sơn gel" in state["proposal_interrupt_payload"]["summary"]
    assert "booking_intent" not in state and "booking_commit_result" not in state and "retime_revision" not in state

    # Reopening on a later turn re-projects the same live MongoDB proposal payload cleanly.
    graph2, ctx2 = await build("open-later")
    state2 = await graph2.ainvoke({"prepare_only": True}, CONFIG, context=ctx2)
    assert state2["proposal_interrupt_payload"]["proposal_id"] == str(prop.id)


async def test_turn_entry_expires_retime_revision_and_queues_expired_drop_notice_on_typed_turn_only(test_db, harness):
    user, model, build = harness
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    start = now + timedelta(days=2)

    exp_prop = await ProposalRepository(test_db).insert(
        {
            "intent_id": "p-exp",
            "assembly_key": "k-exp",
            "kind": "book",
            "start_at": start,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "expired",
            "expires_at": now - timedelta(minutes=1),
            "recovery": {
                "request": {
                    "intent_id": "p-exp",
                    "kind": "book",
                    "service_ids": [ids["Sơn gel"]],
                    "held": {"iso": start.isoformat(), "spoken": "3 giờ chiều"},
                    "next_requests": [{
                        "intent_id": "q-exp",
                        "kind": "book",
                        "service_ids": [ids["Sơn gel"]],
                        "held": {"iso": (start + timedelta(hours=1)).isoformat(), "spoken": "4 giờ chiều"},
                    }],
                },
                "commit_turn_id": "old-turn",
                "dropped_reported": False,
            },
        },
        user_id=str(user.id),
        thread_id=THREAD_ID,
        now=now - timedelta(minutes=20),
    )
    retime_prop = await _seed_retime_proposal(
        test_db,
        user,
        kind="move",
        day=start.date().isoformat(),
        day_spoken="ngày kia",
        service_ids=[ids["Sơn gel"]],
        target_id="appt-1",
        previous_at={"iso": start.isoformat(), "spoken": "2 giờ chiều"},
        source_proposal_id="p-old-rev",
        expires_at=now - timedelta(seconds=10),
        created_at=now - timedelta(minutes=25),
    )

    graph, ctx_prep = await build("prep-only")
    prep_state = await graph.ainvoke({"prepare_only": True}, CONFIG, context=ctx_prep)
    assert prep_state.get("dropped_notices") in (None, [])
    assert (await test_db.proposals.find_one({"_id": retime_prop.id}))["retime_revision"]["dropped_reported"] is False

    graph, ctx_typed = await build("typed-drop", "Chào em")
    model.replies.append(AIMessage("Dạ em chào chị ạ."))
    typed_state = await graph.ainvoke({}, CONFIG, context=ctx_typed)
    assert "verify_retries" not in typed_state
    assert "verify_route" not in typed_state
    assert len(typed_state["dropped_notices"]) == 2
    assert typed_state["dropped_proposal_ids"] == [str(exp_prop.id)]
    assert typed_state["dropped_retime_proposal_ids"] == [str(retime_prop.id)]
    assert all("Sơn gel" in n and "chưa làm" in n for n in typed_state["dropped_notices"])
    assert "chưa làm" in typed_state["messages"][-1].text


async def test_turn_entry_sweeps_past_ttl_pending_proposal_and_emits_drop_notice_on_typed_turn_only(test_db, harness):
    user, model, build = harness
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    start = now + timedelta(days=2)

    def _req(intent_id: str, at) -> dict:
        return {
            "intent_id": intent_id,
            "kind": "book",
            "service_ids": [ids["Sơn gel"]],
            "service_wanted": True,
            "day": {"iso": at.date().isoformat(), "spoken": "ngày kia"},
            "held": {"iso": at.isoformat(), "spoken": "3 giờ chiều"},
            "target_id": None,
            "previous_at": None,
            "asks": [],
            "opened_turn_id": "old-turn",
            "progress_turn_id": "old-turn",
            "expires_at": (now + timedelta(minutes=30)).isoformat(),
        }

    def _queued_doc(intent_id: str, q_id: str, *, expires_at) -> dict:
        return {
            "intent_id": intent_id,
            "assembly_key": f"k-{intent_id}",
            "kind": "book",
            "start_at": start,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "pending",
            "expires_at": expires_at,
            "recovery": {
                "request": {
                    **_req(intent_id, start),
                    "next_requests": [_req(q_id, start + timedelta(hours=1))],
                },
                "commit_turn_id": "old-turn",
                "dropped_reported": False,
            },
        }

    # 1) Button turn on an expired pending proposal with queued requests must NOT emit drop notices
    p_btn = await ProposalRepository(test_db).insert(
        _queued_doc("p-btn-exp", "q-btn-exp", expires_at=now + timedelta(minutes=10)),
        user_id=str(user.id),
        thread_id=THREAD_ID,
        now=now - timedelta(minutes=2),
    )
    gate = await prepare(build)
    await test_db.proposals.update_one({"_id": p_btn.id}, {"$set": {"expires_at": now - timedelta(minutes=1)}})
    graph, ctx_btn = await build("btn-exp", kind="button")
    btn_state = await graph.ainvoke(resume(gate, "approve"), CONFIG, context=ctx_btn)
    assert btn_state["dropped_notices"] == []
    assert btn_state["dropped_proposal_ids"] == []
    saved_btn = await test_db.proposals.find_one({"_id": p_btn.id})
    assert saved_btn["status"] == "expired" and saved_btn["recovery"]["dropped_reported"] is False
    await test_db.proposals.delete_one({"_id": p_btn.id})

    # 2) Typed turn sweeps a still-pending past-TTL proposal and emits its drop-and-tell notice;
    #    prepare_only does not emit notices or mark drops reported.
    p_sweep = await ProposalRepository(test_db).insert(
        _queued_doc("p-sweep-exp", "q-sweep-exp", expires_at=now - timedelta(minutes=1)),
        user_id=str(user.id),
        thread_id=THREAD_ID,
        now=now - timedelta(minutes=20),
    )
    graph, ctx_prep = await build("prep-only-sweep")
    prep_state = await graph.ainvoke({"prepare_only": True}, CONFIG, context=ctx_prep)
    assert prep_state.get("dropped_notices") in (None, [])

    graph, ctx_typed = await build("typed-sweep", "Chào em")
    model.replies.append(AIMessage("Dạ em chào chị ạ."))
    typed_state = await graph.ainvoke({}, CONFIG, context=ctx_typed)
    saved_sweep = await test_db.proposals.find_one({"_id": p_sweep.id})
    assert saved_sweep["status"] == "expired"
    assert len(typed_state["dropped_notices"]) == 1
    assert typed_state["dropped_proposal_ids"] == [str(p_sweep.id)]
    assert "Sơn gel" in typed_state["dropped_notices"][0] and "chưa làm" in typed_state["messages"][-1].text


@pytest.mark.parametrize(
    "broken_reply",
    [
        AIMessage(""),
        AIMessage(
            "Dạ để em đặt cho chị...",
            invalid_tool_calls=[{"name": "propose_book", "args": '{"start_at": ', "id": "bad-1", "error": "json"}],
        ),
    ],
    ids=["empty_reply", "invalid_tool_calls"],
)
async def test_salon_graph_finalize_reply_fallback_on_empty_or_invalid_tool_calls(
    test_db, harness, monkeypatch, broken_reply,
):
    _, model, build = harness
    slot_iso = tomorrow_at(15).isoformat()
    use_model(monkeypatch, scripted([
        tool_call("parse_time", {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 3, "part_of_day": "chieu", "purpose": "booking_slot"}),
        tool_call("hold_slot", {"iso": slot_iso}),
        result(status="ok"),
    ]))
    model.replies.extend([
        tool_call("appointment_task", {"request": "Check 3pm tomorrow", "purpose": "book"}),
        tool_call("propose_book", {"start_at": slot_iso, "service_ids": []}),
        broken_reply,
    ])

    graph, ctx = await build("finalize-fallback", "Đặt lịch 3 giờ chiều mai")
    custom_events = [
        (raw["name"], dict(raw.get("data") or {}))
        async for raw in graph.astream_events({}, CONFIG, context=ctx, version="v2")
        if raw.get("event") == "on_custom_event"
    ]
    snapshot = await graph.aget_state(CONFIG)
    state = snapshot.values

    assert len(model.calls) == 3
    assert ("salon_stream_reset", {}) in custom_events
    assert len(snapshot.interrupts) == 1
    assert state["messages"][-1].additional_kwargs.get("salon_source") == "code"
    assert "đề xuất" in state["messages"][-1].text.lower()
    assert not any(getattr(m, "invalid_tool_calls", None) for m in state["messages"])
    assert "Dạ để em đặt cho chị..." not in state["messages"][-1].text


async def test_salon_graph_finalize_reply_streams_option_b_drop_notice(test_db, harness, monkeypatch):
    user, model, build = harness
    ids = await seed_services(test_db)
    now = to_local(now_utc())
    start = tomorrow_at(15)
    await _seed_retime_proposal(
        test_db,
        user,
        kind="move",
        day=start.date().isoformat(),
        day_spoken="ngày mai",
        service_ids=[ids["Sơn gel"]],
        target_id="appt-old",
        previous_at={"iso": tomorrow_at(14).isoformat(), "spoken": "2 giờ chiều mai"},
        source_proposal_id="p-optb-graph",
        expires_at=now + timedelta(minutes=30),
    )
    use_model(monkeypatch, scripted([
        tool_call("parse_time", {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 3, "part_of_day": "chieu", "purpose": "booking_slot"}),
        tool_call("hold_slot", {"iso": start.isoformat()}),
        result(status="ok"),
    ]))
    streamed_reply = "Dạ em đã tạo đề xuất đặt lịch lúc 3 giờ chiều mai để chị xác nhận ạ."
    model.replies.extend([
        tool_call("appointment_task", {"request": "Check 3pm tomorrow", "purpose": "book"}),
        tool_call("propose_book", {"start_at": start.isoformat(), "service_ids": []}),
        AIMessage(streamed_reply),
    ])

    graph, ctx = await build("finalize-optb", "Đặt lịch 3 giờ chiều mai")
    custom_events = [
        (raw["name"], dict(raw.get("data") or {}))
        async for raw in graph.astream_events({}, CONFIG, context=ctx, version="v2")
        if raw.get("event") == "on_custom_event"
    ]
    state = (await graph.aget_state(CONFIG)).values

    assert len(custom_events) == 1 and custom_events[0][0] == "salon_token"
    suffix = custom_events[0][1]["text"]
    assert "chưa làm" in suffix and "Sơn gel" in suffix
    assert state["messages"][-1].text == f"{streamed_reply}{suffix}"
    assert state["messages"][-1].additional_kwargs.get("salon_source") != "code"


async def test_decision_replay_with_persisted_promotion_failures(test_db, harness, monkeypatch):
    from app.agents.salon.orchestrator import graph as graph_module
    from app.agents.salon.orchestrator.decide import decide_and_advance
    from app.services.appointment import AppointmentService

    user, model, build = harness
    ids = await seed_services(test_db)
    appts = AppointmentService(test_db)
    a_block = await appts.create(user, tomorrow_at(10), None, service_ids=[ids["Sơn gel"]])
    a_move = await appts.create(user, tomorrow_at(14), None, service_ids=[ids["Sơn gel"]])

    _, seed_ctx = await build("seed-dep")
    await _seed_queued_proposal(
        test_db,
        user,
        _queued_req("can-1", None, kind="cancel", target=a_block, asked_at=seed_ctx.asked_at),
        [_queued_req("mv-dep", 10, kind="move", target=a_move, asked_at=seed_ctx.asked_at)],
        asked_at=seed_ctx.asked_at,
    )
    gate = await prepare(build)

    graph, ctx = await build("dec-replay", kind="button")
    ledger = TurnLedger(test_db)
    dec_holder = SnapshotHolder(test_db, user, asked_at=ctx.asked_at, thread_id=THREAD_ID, turn_id=ctx.turn_id)
    await decide_and_advance(
        test_db,
        user,
        proposal_id=gate.value["proposal_id"],
        label="reject",
        change=None,
        thread_id=THREAD_ID,
        holder=dec_holder,
        asked_at=ctx.asked_at,
        ledger=ledger,
        turn_id=ctx.turn_id,
    )

    async def _never_decide(*args, **kwargs):
        raise AssertionError("decide_and_advance should not rerun on replay")

    monkeypatch.setattr(graph_module, "decide_and_advance", _never_decide)
    state = await graph.ainvoke(resume(gate, "reject"), CONFIG, context=ctx)
    reply = state["messages"][-1].text
    record = await ledger.decision_for_turn(user_id=str(user.id), thread_id=THREAD_ID, turn_id=ctx.turn_id)
    assert "chưa làm được" in reply and "còn trống" in reply
    assert record is not None and len(record.decision.promotion_failures) == 1
    assert model.calls == []


async def test_checkpoint_wipe_preserves_retime_revision_and_pending_proposal(test_db, harness):
    user, model, build = harness
    with MongoClient(TEST_MONGO_URI) as client:
        checkpoint.set_checkpointer(MongoDBSaver(client, db_name=TEST_DB_NAME, serde=checkpoint.make_serde()))
        row = await _pending(test_db, user)
        gate = await prepare(build)
        graph, ctx = await build("wipe-retime", kind="button")
        await graph.ainvoke(resume(gate, "change_time"), CONFIG, context=ctx)

        # Wipe every LangGraph checkpoint collection; MongoDB proposals remain intact.
        await test_db.checkpoints.delete_many({})
        await test_db.checkpoint_writes.delete_many({})

        model.replies.append(AIMessage("Dạ chị muốn đặt mấy giờ ạ?"))
        graph2, ctx2 = await build("after-wipe", "Chiều nay thì sao?")
        await graph2.ainvoke({}, CONFIG, context=ctx2)
        assert "Re-time available: kind=book" in model.calls[0][1].content
        rev = await ProposalService(test_db).active_retime_revision(user, thread_id=THREAD_ID, now=ctx2.asked_at)
        assert rev is not None and rev.source_proposal_id == str(row.id)

        # Wipe again with a live pending proposal -> prepare_approval re-opens the exact card from MongoDB.
        fresh = await _pending(test_db, user, hour=16)
        await test_db.checkpoints.delete_many({})
        await test_db.checkpoint_writes.delete_many({})
        reopened = await prepare(build)
        assert reopened.value["proposal_id"] == str(fresh.id)


async def test_legacy_checkpoint_with_removed_booking_keys_runs_cleanly(test_db, harness):
    import copy

    _, model, build = harness
    with MongoClient(TEST_MONGO_URI) as client:
        saver = MongoDBSaver(client, db_name=TEST_DB_NAME, serde=checkpoint.make_serde())
        checkpoint.set_checkpointer(saver)
        model.replies.extend([AIMessage("Dạ chào chị ạ."), AIMessage("Dạ vâng ạ.")])
        graph, ctx1 = await build("legacy-1", "Chào em")
        await graph.ainvoke({}, CONFIG, context=ctx1)

        # Inject all 7 removed pre-Approach-2 booking keys into the stored MongoDB checkpoint.
        tup = await saver.aget_tuple(CONFIG)
        assert tup is not None
        legacy_cp = copy.deepcopy(tup.checkpoint)
        legacy_cp["channel_values"].update({
            "booking_intent": {"status": "collecting", "kind": "book"},
            "booking_committed_turn_id": "legacy-1",
            "booking_commit_result": {"status": "committed", "proposal_id": "old"},
            "booking_control_result": {"status": "approved"},
            "pending_outcome": {"outcome": "approved"},
            "retime_revision": {"kind": "book", "day": "2026-12-14"},
            "pending_decided": True,
        })
        parent_cfg = tup.parent_config or {"configurable": {"thread_id": THREAD_ID, "checkpoint_ns": ""}}
        await saver.aput(parent_cfg, legacy_cp, tup.metadata, {})

        graph2, ctx2 = await build("legacy-2", "Hỏi chút")
        state = await graph2.ainvoke({}, CONFIG, context=ctx2)
        assert state["messages"][-1].text == "Dạ vâng ạ."
        assert "booking_intent" not in state and "retime_revision" not in state


async def test_get_salon_graph_reuses_compiled_instance_and_isolates_customers(test_db, harness):
    from app.agents.salon.orchestrator.graph import get_salon_graph

    user_a, model, _ = harness
    user_b = await a_user(test_db, phone="0987654321", name="Chú Hùng")
    g1 = get_salon_graph(test_db)
    g2 = get_salon_graph(test_db)
    assert g1 is g2

    model.replies.extend([AIMessage("Dạ em chào chị Lan ạ."), AIMessage("Dạ em chào chú Hùng ạ.")])
    ledger = TurnLedger(test_db)
    at = now_utc() + timedelta(seconds=1)
    for idx, (cust, tid, thread) in enumerate([(user_a, "t-cache-a", "th-a"), (user_b, "t-cache-b", "th-b")]):
        await ledger.start(turn_id=tid, user_id=str(cust.id), thread_id=thread, asked_at=at, kind="typed")
        holder = SnapshotHolder(test_db, cust, asked_at=at, thread_id=thread, turn_id=tid)
        ctx = SalonContext(str(cust.id), tid, thread, at, "Chào em", None, user=cust, holder=holder)
        await g1.ainvoke({}, {"configurable": {"thread_id": thread}}, context=ctx)
        assert len(model.calls) == idx + 1

    assert "Address: chị Lan" in model.calls[0][1].content
    assert "Address: chú Hùng" in model.calls[1][1].content
    assert await test_db.rate_limits.count_documents({"key": f"llm:user:{user_a.id}"}) == 1
    assert await test_db.rate_limits.count_documents({"key": f"llm:user:{user_b.id}"}) == 1


async def test_get_salon_graph_rebuilds_when_wiring_or_settings_change(test_db, harness, monkeypatch):
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agents.salon.orchestrator.graph import get_salon_graph, reset_salon_graph
    from app.core.config import settings

    _, _, _ = harness
    g1 = get_salon_graph(test_db)
    assert get_salon_graph(test_db) is g1

    monkeypatch.setattr(settings, "salon_model_calls_per_turn", settings.salon_model_calls_per_turn + 1)
    g2 = get_salon_graph(test_db)
    assert g2 is not g1

    checkpoint.set_checkpointer(InMemorySaver())
    g3 = get_salon_graph(test_db)
    assert g3 is not g2

    monkeypatch.setattr(agent, "build_chat_model", lambda **kwargs: recorder([]))
    g4 = get_salon_graph(test_db)
    assert g4 is not g3

    reset_salon_graph()
    g5 = get_salon_graph(test_db)
    assert g5 is not g4
