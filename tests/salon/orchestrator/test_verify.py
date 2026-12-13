from datetime import timedelta
from types import SimpleNamespace

import openai
import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph import END, START, StateGraph

from app.agents.salon.booking.queue import build_retime_revision
from app.agents.salon.orchestrator.middleware.budget import (
    BudgetMiddleware,
    LlmBudgetExceeded,
    consume_llm_budget,
    has_llm_budget,
)
from app.agents.salon.orchestrator.middleware.content_filter import (
    ContentFilterMiddleware,
)
from app.agents.salon.orchestrator.state import (
    SalonContext,
    SalonGraphState,
    SalonState,
)
from app.agents.salon.orchestrator.verify import (
    _fallback_hints_from_turn,
    build_finalize_reply_node,
    code_fallback_reply,
    emit_custom_event,
    has_machine_timestamp,
    unavailable_slots_for_turn,
)
from app.agents.salon.shared.context import SnapshotHolder
from app.core.clock import now_utc, to_local
from app.core.config import settings
from app.repositories.proposal import ProposalRepository
from app.services.proposal import ProposalService
from tests.fakes import scripted
from tests.salon.subagents import a_user, seed_mock_catalogue


def test_deterministic_timestamp_detection():
    assert has_machine_timestamp("2026-12-10T15:00:00+07:00") is True
    assert has_machine_timestamp("2026-12-10") is True
    assert has_machine_timestamp("15:00:00") is True
    assert has_machine_timestamp("3:15") is False
    assert has_machine_timestamp("15:30") is False


def test_unavailable_slots_for_turn_excludes_queued_dependent_slot():
    msgs = [
        ToolMessage(
            content="{}",
            name="appointment_task",
            tool_call_id="c1",
            status="success",
            artifact={
                "turn_id": "t1",
                "domain": "appointment",
                "results": [{
                    "source_tool": "find_free_slots",
                    "result": {
                        "asked": {"iso": "2026-12-10T15:00:00+07:00", "spoken": "3 giờ chiều"},
                        "asked_status": "yours",
                        "slots": [],
                    },
                }],
            },
        ),
        ToolMessage(
            content="{}",
            name="propose_move",
            tool_call_id="c2",
            status="success",
            artifact={
                "turn_id": "t1",
                "domain": "proposal",
                "status": "queued",
                "kind": "move",
                "at": {"iso": "2026-12-10T15:00:00+07:00", "spoken": "3 giờ chiều"},
                "service_ids": [],
            },
        ),
    ]
    assert unavailable_slots_for_turn(msgs, "t1") == []


@pytest.mark.asyncio
async def test_emit_custom_event_suppresses_runtime_error_outside_run():
    await emit_custom_event("salon_stream_reset", {})


@pytest.mark.asyncio
async def test_budget_helpers_and_middleware(test_db, monkeypatch):
    monkeypatch.setattr(settings, "orch_llm_calls_per_user_per_hour", 2)
    uid = "u-budget-1"
    assert await has_llm_budget(test_db, uid) is True
    await consume_llm_budget(test_db, uid)
    assert await has_llm_budget(test_db, uid) is True

    mw = BudgetMiddleware(test_db, uid)
    ctx = SalonContext(user_id=uid, turn_id="tb-1", thread_id="th-b1", asked_at=now_utc(), question="hi", preset=None)
    req = ModelRequest(model=None, messages=[], runtime=SimpleNamespace(context=ctx))

    async def _handler(_req):
        return "ok"

    assert await mw.awrap_model_call(req, _handler) == "ok"
    assert await has_llm_budget(test_db, uid) is False
    with pytest.raises(LlmBudgetExceeded):
        await consume_llm_budget(test_db, uid)
    with pytest.raises(LlmBudgetExceeded):
        await mw.awrap_model_call(req, _handler)


@pytest.mark.asyncio
async def test_content_filter_middleware_handles_tool_model_and_after_model(test_db):
    user = await a_user(test_db)
    now = to_local(now_utc())
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-cf")
    ctx = SalonContext(user_id=str(user.id), turn_id="t-cf", thread_id="th-cf", asked_at=now, question="hi", preset=None)
    runtime = SimpleNamespace(context=ctx)
    mw = ContentFilterMiddleware(test_db, holder)

    # 1. abefore_model catches content_filter ToolMessage
    tool_err = ToolMessage(
        content="{}",
        name="appointment_task",
        tool_call_id="c1",
        status="error",
        artifact={"turn_id": "t-cf", "error": "content_filter"},
    )
    res_before = await mw.abefore_model({"messages": [HumanMessage("hi"), tool_err]}, runtime)
    assert res_before is not None
    assert res_before["jump_to"] == "end"
    assert res_before["messages"][-1].additional_kwargs["salon_source"] == "code"

    # 2. awrap_model_call normalizes Azure content_filter exception
    req = ModelRequest(model=None, messages=[], runtime=runtime)

    async def _raise_filter(_req):
        raise openai.ContentFilterFinishReasonError()

    wrapped = await mw.awrap_model_call(req, _raise_filter)
    assert wrapped.result[0].response_metadata["finish_reason"] == "content_filter"

    # 3. aafter_model replaces filtered AIMessage preserving its id
    filtered_ai = AIMessage(content="", id="ai-cf-1", response_metadata={"finish_reason": "content_filter"})
    res_after = await mw.aafter_model({"messages": [HumanMessage("hi"), filtered_ai]}, runtime)
    assert res_after is not None
    assert res_after["jump_to"] == "end"
    assert res_after["messages"][-1].id == "ai-cf-1"
    assert res_after["messages"][-1].additional_kwargs["salon_source"] == "code"


def test_fallback_hints_maps_service_needs_clarification_to_service():
    msgs = [
        HumanMessage("mai 10h làm móng"),
        ToolMessage(
            content='{"error":"service_needs_clarification"}',
            name="propose_book",
            tool_call_id="c-ref",
            status="success",
            artifact={
                "turn_id": "t-clarify",
                "domain": "proposal",
                "status": "refused",
                "kind": "book",
                "reason": "service_needs_clarification",
                "question_fields": ["service"],
                "nearest": [],
            },
        ),
    ]
    nearest, qfields = _fallback_hints_from_turn(msgs, "t-clarify")
    assert nearest == []
    assert qfields == ["service"]


@pytest.mark.asyncio
async def test_code_fallback_reply_reads_same_turn_consumed_retime_revision_from_mongo(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    start = now + timedelta(days=1)
    queued = {
        "intent_id": "q-optb",
        "kind": "book",
        "service_ids": [ids["Sơn gel"]],
        "held": {"iso": (start + timedelta(hours=1)).isoformat(), "spoken": "4 giờ chiều mai"},
    }
    src = await ProposalRepository(test_db).insert(
        {
            "intent_id": "p-src-optb",
            "assembly_key": "k-src-optb",
            "kind": "move",
            "start_at": start,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "appointment_id": "appt-old",
            "target_snapshot": {"status": "booked", "start_at": start - timedelta(hours=1)},
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
        },
        user_id=str(user.id),
        thread_id="th-optb",
        now=now - timedelta(minutes=2),
    )
    rev = build_retime_revision(src, [queued], expires_at=now + timedelta(minutes=30))
    await ProposalService(test_db).supersede(user, str(src.id), thread_id="th-optb", retime_revision=rev)
    # Mark consumed in turn "t-optb" and create an unrelated kind="book" proposal in "t-optb"
    await test_db.proposals.update_one(
        {"_id": src.id},
        {"$set": {"retime_revision.consumed_at": now, "retime_revision.consumed_by_turn_id": "t-optb"}},
    )
    other_day = now + timedelta(days=3)
    await ProposalRepository(test_db).insert(
        {
            "intent_id": "p-new-optb",
            "assembly_key": "k-new-optb",
            "kind": "book",
            "start_at": other_day,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
            "recovery": {
                "request": {"intent_id": "p-new-optb", "kind": "book", "service_ids": [ids["Sơn gel"]], "next_requests": []},
                "commit_turn_id": "t-optb",
                "dropped_reported": False,
            },
        },
        user_id=str(user.id),
        thread_id="th-optb",
        now=now,
    )
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-optb", turn_id="t-optb")
    ctx = SalonContext(user_id=str(user.id), turn_id="t-optb", thread_id="th-optb", asked_at=now, question="đặt ngày kia", preset=None)
    prop_msg = ToolMessage(
        content="{}",
        name="propose_book",
        tool_call_id="c-optb",
        status="success",
        artifact={
            "turn_id": "t-optb",
            "domain": "proposal",
            "status": "proposed",
            "kind": "book",
            "target_id": None,
        },
    )
    reply = await code_fallback_reply(
        test_db,
        holder,
        {"messages": [HumanMessage("đặt ngày kia"), prop_msg], "dropped_notices": []},
        ctx,
    )
    assert "đề xuất" in reply.lower()
    assert "chưa làm" in reply and "Sơn gel" in reply


async def _run_finalize_node_with_events(node, state, ctx):
    graph = StateGraph(SalonGraphState, context_schema=SalonContext)
    graph.add_node("finalize_reply", node)
    graph.add_edge(START, "finalize_reply")
    graph.add_edge("finalize_reply", END)
    compiled = graph.compile()
    custom_events: list[tuple[str, dict]] = []
    final_output = None
    async for raw in compiled.astream_events(state, context=ctx, version="v2"):
        if raw.get("event") == "on_custom_event":
            custom_events.append((raw["name"], dict(raw.get("data") or {})))
        elif raw.get("event") == "on_chain_end" and raw.get("name") == "finalize_reply":
            final_output = (raw.get("data") or {}).get("output")
    return final_output, custom_events


@pytest.mark.asyncio
async def test_finalize_reply_passes_through_valid_streamed_reply_unchanged(test_db):
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    now = to_local(now_utc())
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-fin-pass", turn_id="t-fin-pass")
    ctx = SalonContext(
        user_id=str(user.id),
        turn_id="t-fin-pass",
        thread_id="th-fin-pass",
        asked_at=now,
        question="Chào em",
        preset=None,
        holder=holder,
    )
    node = build_finalize_reply_node(test_db, user, holder)
    msgs = [HumanMessage("Chào em", id="h1"), AIMessage("Dạ em chào chị ạ.", id="a1")]
    out, events = await _run_finalize_node_with_events(
        node, {"messages": msgs, "dropped_notices": []}, ctx,
    )
    assert out == {}
    assert events == []

    # Code-sourced reply short-circuits without duplicating dropped_notices or emitting tokens.
    code_msgs = [
        HumanMessage("Chào em", id="h1"),
        AIMessage("Dạ em chào chị ạ. Đề xuất cũ hết hạn.", id="reply-t-fin-pass", additional_kwargs={"salon_source": "code"}),
    ]
    out_code, events_code = await _run_finalize_node_with_events(
        node, {"messages": code_msgs, "dropped_notices": ["Đề xuất cũ hết hạn."]}, ctx,
    )
    assert out_code == {}
    assert events_code == []


@pytest.mark.asyncio
async def test_finalize_reply_appends_drop_notice_with_full_history_and_custom_event(test_db):
    ids = await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    now = to_local(now_utc())
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-fin-drop", turn_id="t-fin-drop")
    ctx = SalonContext(
        user_id=str(user.id),
        turn_id="t-fin-drop",
        thread_id="th-fin-drop",
        asked_at=now,
        question="Tiệm mở mấy giờ?",
        preset=None,
        holder=holder,
    )
    node = build_finalize_reply_node(test_db, user, holder)
    msgs = [
        HumanMessage("Hôm qua hỏi gì?", id="h0"),
        AIMessage("Dạ hôm qua chị hỏi bảng giá ạ.", id="a0"),
        HumanMessage("Tiệm mở mấy giờ?", id="h1"),
        AIMessage("Dạ tiệm mở từ 8 giờ sáng đến 7 giờ tối ạ.", id="a1"),
    ]
    out, events = await _run_finalize_node_with_events(
        node, {"messages": msgs, "dropped_notices": ["Đề xuất cũ hết hạn."]}, ctx,
    )
    assert events == [("salon_token", {"text": "\n\nĐề xuất cũ hết hạn."})]
    assert len(out["messages"]) == len(msgs)
    assert [m.id for m in out["messages"][:-1]] == ["h0", "a0", "h1"]
    assert out["messages"][-1].text == "Dạ tiệm mở từ 8 giờ sáng đến 7 giờ tối ạ.\n\nĐề xuất cũ hết hạn."
    assert out["messages"][-1].additional_kwargs.get("salon_source") != "code"

    # Also verify Option B drop notice when active retime_revision is present.
    start = now + timedelta(days=1)
    src = await ProposalRepository(test_db).insert(
        {
            "intent_id": "p-fin-optb",
            "assembly_key": "k-fin-optb",
            "kind": "move",
            "start_at": start,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "appointment_id": "appt-old",
            "target_snapshot": {"status": "booked", "start_at": start - timedelta(hours=1)},
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
        },
        user_id=str(user.id),
        thread_id="th-fin-optb",
        now=now - timedelta(minutes=2),
    )
    rev = build_retime_revision(src, [], expires_at=now + timedelta(minutes=30))
    await ProposalService(test_db).supersede(user, str(src.id), thread_id="th-fin-optb", retime_revision=rev)
    holder_b = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-fin-optb", turn_id="t-fin-optb")
    ctx_b = SalonContext(
        user_id=str(user.id),
        turn_id="t-fin-optb",
        thread_id="th-fin-optb",
        asked_at=now,
        question="Đặt lịch khác",
        preset=None,
        holder=holder_b,
    )
    node_b = build_finalize_reply_node(test_db, user, holder_b)
    prop_tm = ToolMessage(
        content="{}",
        name="propose_book",
        tool_call_id="c-optb",
        status="success",
        artifact={"turn_id": "t-fin-optb", "domain": "proposal", "status": "proposed", "kind": "book", "target_id": None},
    )
    msgs_b = [
        HumanMessage("Đặt lịch khác", id="hb1"),
        AIMessage("", tool_calls=[{"name": "propose_book", "args": {}, "id": "c-optb", "type": "tool_call"}], id="ab0"),
        prop_tm,
        AIMessage("Dạ em đã tạo đề xuất đặt lịch ạ.", id="ab1"),
    ]
    out_b, events_b = await _run_finalize_node_with_events(
        node_b, {"messages": msgs_b, "dropped_notices": []}, ctx_b,
    )
    assert len(events_b) == 1 and events_b[0][0] == "salon_token"
    assert "chưa làm" in events_b[0][1]["text"] and "Sơn gel" in events_b[0][1]["text"]
    assert len(out_b["messages"]) == len(msgs_b)
    assert out_b["messages"][-1].text.endswith(events_b[0][1]["text"])


@pytest.mark.parametrize(
    "broken_msg",
    [
        AIMessage(
            content="Dạ để em...",
            id="bad-draft",
            invalid_tool_calls=[{"name": "propose_book", "args": "not-json", "id": "c1", "error": "json"}],
        ),
        AIMessage(content="   ", id="empty-draft"),
    ],
    ids=["invalid_tool_calls", "empty"],
)
@pytest.mark.asyncio
async def test_finalize_reply_resets_stream_and_falls_back_on_invalid_tool_calls_or_empty(test_db, broken_msg):
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    now = to_local(now_utc())
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-fin-bad", turn_id="t-fin-bad")
    ctx = SalonContext(
        user_id=str(user.id),
        turn_id="t-fin-bad",
        thread_id="th-fin-bad",
        asked_at=now,
        question="Đặt lịch",
        preset=None,
        holder=holder,
    )
    node = build_finalize_reply_node(test_db, user, holder)
    msgs = [
        HumanMessage("Lượt cũ", id="h0"),
        AIMessage("Dạ vâng ạ.", id="a0"),
        HumanMessage("Đặt lịch", id="h1"),
        broken_msg,
    ]
    out, events = await _run_finalize_node_with_events(
        node, {"messages": msgs, "dropped_notices": []}, ctx,
    )
    assert events == [("salon_stream_reset", {})]
    assert [m.id for m in out["messages"][:-1]] == ["h0", "a0", "h1"]
    last = out["messages"][-1]
    assert last.id == "reply-t-fin-bad"
    assert last.additional_kwargs.get("salon_source") == "code"
    assert last.text.strip()
    assert "Dạ để em..." not in last.text


@pytest.mark.asyncio
async def test_content_filter_fallback_emits_salon_stream_reset(test_db):
    user = await a_user(test_db)
    now = to_local(now_utc())
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-cf-evt", turn_id="t-cf-evt")
    ctx = SalonContext(
        user_id=str(user.id),
        turn_id="t-cf-evt",
        thread_id="th-cf-evt",
        asked_at=now,
        question="hi",
        preset=None,
        holder=holder,
    )
    mw = ContentFilterMiddleware(test_db, holder)
    filtered_ai = AIMessage(content="Dạ một chút...", response_metadata={"finish_reason": "content_filter"})
    agent = create_agent(
        model=scripted([filtered_ai]),
        tools=[],
        middleware=[mw],
        state_schema=SalonState,
        context_schema=SalonContext,
    )
    custom_events: list[tuple[str, dict]] = []
    async for raw in agent.astream_events({"messages": [HumanMessage("hi")]}, context=ctx, version="v2"):
        if raw.get("event") == "on_custom_event":
            custom_events.append((raw["name"], dict(raw.get("data") or {})))

    assert ("salon_stream_reset", {}) in custom_events
