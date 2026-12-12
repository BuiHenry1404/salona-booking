"""TDD for Orchestrator tools and ToolRulesMiddleware (Spec v1.14 §3.1, §3.2, §3.3)."""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import timedelta

import pytest
from langchain.agents import create_agent
from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.prebuilt.tool_node import ToolCallRequest

from app.agents.salon.orchestrator.middleware.tool_rules import ToolRulesMiddleware
from app.agents.salon.orchestrator.state import SalonContext, SalonState
from app.agents.salon.orchestrator.tools import (
    CONTROL_TOOLS,
    make_orchestrator_tools,
    resolve_known_day,
)
from app.agents.salon.shared.artifacts import VERIFY_HINT_MARK
from app.agents.salon.shared.context import SnapshotHolder
from app.core.clock import now_utc
from app.repositories.user import UserRepository
from app.services.appointment import AppointmentService
from tests.fakes import scripted, tool_call, tool_calls
from tests.proposal_fixtures import prepare_proposal
from tests.salon.subagents import (
    a_user,
    default_hours,
    result,
    seed_mock_catalogue,
    seed_services,
    tomorrow_at,
    use_model,
)

THREAD_ID = "thread-1"


def _context(user, *, asked_at, turn_id="turn-1", question="", mark_protected=None) -> SalonContext:
    return SalonContext(
        user_id=str(user.id),
        turn_id=turn_id,
        thread_id=THREAD_ID,
        asked_at=asked_at,
        question=question,
        preset=None,
        mark_protected=mark_protected,
    )


async def _pending(db, user, *, hour=15, service_ids=None):
    return await prepare_proposal(db, user, "book", tomorrow_at(hour), thread_id=THREAD_ID, service_ids=service_ids)


def _tool_messages(state) -> list[ToolMessage]:
    return [m for m in state["messages"] if isinstance(m, ToolMessage)]


def _error_code(message: ToolMessage) -> str | None:
    if message.status != "error":
        return None
    return json.loads(message.content)["error_code"]


# ---------------------------------------------------------------------------
# Fixed strict-safe schemas
# ---------------------------------------------------------------------------


def _schemas(tools) -> list[dict]:
    return [convert_to_openai_tool(tool, strict=True) for tool in tools]


async def test_orchestrator_tool_schemas_do_not_change_between_turns(test_db):
    await default_hours(test_db)
    ids = await seed_services(test_db)
    busy = await a_user(test_db)
    await AppointmentService(test_db).create(busy, tomorrow_at(10), None, service_ids=[ids["Gội hấp"]])
    await _pending(test_db, busy, service_ids=[ids["Nhuộm"]])
    holder_a = SnapshotHolder(test_db, busy, asked_at=now_utc(), thread_id=THREAD_ID)
    quiet = await a_user(test_db, phone="0987654321", name="Chú Ba")
    holder_b = SnapshotHolder(test_db, quiet, asked_at=now_utc(), thread_id=THREAD_ID)
    snap_a, snap_b = await holder_a.current(), await holder_b.current()
    assert snap_a.pending is not None and snap_b.pending is None
    assert snap_a.upcoming and not snap_b.upcoming

    tools_a = make_orchestrator_tools(test_db, busy, holder_a)
    tools_b = make_orchestrator_tools(test_db, quiet, holder_b)

    assert json.dumps(_schemas(tools_a), sort_keys=True) == json.dumps(_schemas(tools_b), sort_keys=True)
    names = {tool.name for tool in tools_a}
    assert names == {
        "appointment_task",
        "shop_info_task",
        "service_task",
        "propose_book",
        "propose_move",
        "propose_cancel",
        "remember_address",
    }
    assert names == CONTROL_TOOLS
    for schema in _schemas(tools_a):
        params = schema["function"]["parameters"]
        assert set(params["required"]) == set(params["properties"])
        assert "default" not in json.dumps(params)
        assert ids["Nhuộm"] not in json.dumps(params)


# ---------------------------------------------------------------------------
# ToolRulesMiddleware rule table
# ---------------------------------------------------------------------------

_APPT = {"request": "Book tomorrow at 4pm"}
_SHOP = {"request": "Is the shop open tomorrow at 9?"}
_SVC = {"request": "Gel polish prices", "purpose": "book"}
_BOOK = {"start_at": "2026-11-30T15:00:00+07:00", "service_ids": ["65f1a0000000000000000001"]}
_MOVE = {"target_id": "appt-1", "start_at": "2026-11-30T15:00:00+07:00", "service_ids": []}
_CANCEL = {"target_id": "appt-1"}


def _hint(codes: list[str]) -> HumanMessage:
    return HumanMessage("fix", additional_kwargs={VERIFY_HINT_MARK: codes})


def _prop_tm(name: str = "propose_book", status: str = "refused", turn_id: str = "turn-1") -> ToolMessage:
    return ToolMessage(
        content="{}",
        name=name,
        tool_call_id=uuid.uuid4().hex,
        status="success",
        artifact={"turn_id": turn_id, "domain": "proposal", "status": status},
    )


# (id, tool, args, setup, expected error_code or None = allowed)
_RULES = [
    # 1 — schema validation & request content rules
    ("bad_args_extra_key_appt", "appointment_task", {**_APPT, "action": "validate_book"}, {}, "bad_args"),
    ("bad_args_missing_key_shop", "shop_info_task", {}, {}, "bad_args"),
    ("bad_args_invalid_purpose_svc", "service_task", {**_SVC, "purpose": "catalog"}, {}, "bad_args"),
    ("bad_args_missing_purpose_svc", "service_task", {"request": "Gel polish prices"}, {}, "bad_args"),
    ("bad_args_extra_key_svc", "service_task", {**_SVC, "extra": 1}, {}, "bad_args"),
    ("bad_args_extra_key_book", "propose_book", {**_BOOK, "extra": 1}, {}, "bad_args"),
    ("bad_args_missing_service_ids", "propose_book", {"start_at": "2026-11-30T15:00:00+07:00"}, {}, "bad_args"),
    ("bad_args_wrong_type_sids", "propose_book", {"start_at": "2026-11-30T15:00:00+07:00", "service_ids": "gel"}, {}, "bad_args"),
    ("bad_args_missing_target_move", "propose_move", {"start_at": "2026-11-30T15:00:00+07:00", "service_ids": []}, {}, "bad_args"),
    ("bad_args_missing_target_cancel", "propose_cancel", {}, {}, "bad_args"),
    ("blank_request_appt", "appointment_task", {"request": "   "}, {}, "bad_args"),
    ("blank_request_svc", "service_task", {"request": "", "purpose": "inquiry"}, {}, "bad_args"),
    ("iso_datetime_in_appt_request", "appointment_task", {"request": "Check 2026-11-30T15:00:00+07:00"}, {}, "bad_args"),
    ("iso_date_in_shop_request", "shop_info_task", {"request": "Open on 2026-11-30?"}, {}, "bad_args"),
    ("hhmmss_in_svc_request", "service_task", {"request": "Price at 15:00:00", "purpose": "inquiry"}, {}, "bad_args"),
    # 2 — valid calls
    ("valid_appt", "appointment_task", _APPT, {}, None),
    ("valid_service", "service_task", _SVC, {}, None),
    ("valid_service_change", "service_task", {"request": "Switch to gel", "purpose": "change_service"}, {}, None),
    ("valid_service_inquiry", "service_task", {"request": "Hair price list", "purpose": "inquiry"}, {}, None),
    ("valid_shop", "shop_info_task", _SHOP, {}, None),
    ("valid_propose_book", "propose_book", _BOOK, {}, None),
    ("valid_propose_move", "propose_move", _MOVE, {}, None),
    ("valid_propose_cancel", "propose_cancel", _CANCEL, {}, None),
    # 3 — parallel calls to the SAME agent in the same AIMessage are ALLOWED
    ("parallel_same_appt_allowed", "appointment_task", _APPT, {"round": (["appointment_task", "appointment_task"], 1)}, None),
    ("parallel_same_shop_allowed", "shop_info_task", _SHOP, {"round": (["shop_info_task", "shop_info_task"], 1)}, None),
    ("parallel_same_cancel_allowed", "propose_cancel", _CANCEL, {"round": (["propose_cancel", "propose_cancel"], 1)}, None),
    # 4 — per-turn failure retry budget
    ("retry_once_allowed", "shop_info_task", _SHOP, {"failures": ["shop_info"]}, None),
    ("retry_exhausted", "shop_info_task", _SHOP, {"failures": ["shop_info", "shop_info"]}, "retry_exhausted"),
    ("other_agent_failed_twice", "appointment_task", _APPT, {"failures": ["shop_info", "shop_info"]}, None),
    # 5 — verify_retries >= 1 rules
    (
        "retry_blocks_specialist",
        "appointment_task",
        _APPT,
        {"state": {"verify_retries": 1}, "extra_messages": [_hint(["claims_card_missing"])]},
        "rewrite_tool_forbidden",
    ),
    (
        "retry_blocks_propose_on_unrelated_hint",
        "propose_book",
        _BOOK,
        {"state": {"verify_retries": 1}, "extra_messages": [_hint(["unknown_price"])]},
        "rewrite_tool_forbidden",
    ),
    (
        "retry_allows_propose_book_on_card_missing",
        "propose_book",
        _BOOK,
        {"state": {"verify_retries": 1}, "extra_messages": [_hint(["claims_card_missing"])]},
        None,
    ),
    (
        "retry_allows_propose_cancel_on_claims_completed",
        "propose_cancel",
        _CANCEL,
        {"state": {"verify_retries": 1}, "extra_messages": [_hint(["claims_completed"])]},
        None,
    ),
    (
        "retry_allows_second_propose_in_same_round",
        "propose_move",
        _MOVE,
        {
            "state": {"verify_retries": 1},
            "extra_messages": [_hint(["claims_card_missing"])],
            "round": (["propose_cancel", "propose_move"], 1),
        },
        None,
    ),
    (
        "retry_blocks_second_round_propose_after_post_hint_tool_message",
        "propose_book",
        _BOOK,
        {
            "state": {"verify_retries": 1},
            "extra_messages": [_hint(["claims_card_missing"]), _prop_tm("propose_book", "refused")],
        },
        "rewrite_tool_forbidden",
    ),
    (
        "retry_blocks_propose_when_turn_already_has_proposed_card",
        "propose_book",
        _BOOK,
        {
            "state": {"verify_retries": 1},
            "extra_messages": [_prop_tm("propose_book", "proposed"), _hint(["claims_completed"])],
        },
        "rewrite_tool_forbidden",
    ),
]


async def _request(db, user, tool_name, args, setup) -> tuple[ToolCallRequest, SnapshotHolder]:
    await default_hours(db)
    await seed_services(db)
    if setup.get("pending"):
        await _pending(db, user, service_ids=setup.get("pending_services"))
    asked_at = now_utc() + timedelta(seconds=5)
    holder = SnapshotHolder(db, user, asked_at=asked_at, thread_id=THREAD_ID)
    tools = {tool.name: tool for tool in make_orchestrator_tools(db, user, holder)}

    call_id = uuid.uuid4().hex
    names, index = setup.get("round", ([tool_name], 0))
    calls = []
    for position, name in enumerate(names):
        calls.append({
            "name": name,
            "args": args if position == index else {},
            "id": call_id if position == index else uuid.uuid4().hex,
            "type": "tool_call",
        })
    messages = [HumanMessage("x"), *setup.get("extra_messages", ()), AIMessage(content="", tool_calls=calls)]
    state = {"messages": messages, **setup.get("state", {})}
    for name in setup.get("failures", []):
        state["messages"].insert(
            0,
            ToolMessage(
                "failed",
                name=f"{name}_task",
                status="error",
                tool_call_id=uuid.uuid4().hex,
                artifact={"turn_id": "turn-1"},
            ),
        )
    runtime = ToolRuntime(
        state=state,
        context=_context(user, asked_at=asked_at),
        config={},
        stream_writer=lambda _: None,
        tool_call_id=call_id,
        store=None,
    )
    request = ToolCallRequest(tool_call=calls[index], tool=tools[tool_name], state=state, runtime=runtime)
    return request, holder


class Handler:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, request):
        self.calls += 1
        return ToolMessage(
            content="ran",
            tool_call_id=request.tool_call["id"],
            name=request.tool_call["name"],
        )


@pytest.mark.parametrize(
    "tool_name, args, setup, expected",
    [row[1:] for row in _RULES],
    ids=[row[0] for row in _RULES],
)
async def test_tool_rules_table(test_db, tool_name, args, setup, expected):
    user = await a_user(test_db)
    request, holder = await _request(test_db, user, tool_name, args, setup)
    handler = Handler()

    out = await ToolRulesMiddleware(holder).awrap_tool_call(request, handler)

    if expected is None:
        assert handler.calls == 1
        assert out.content == "ran"
        return
    assert handler.calls == 0
    assert isinstance(out, ToolMessage)
    assert out.status == "error"
    assert out.tool_call_id == request.tool_call["id"]
    assert out.name == tool_name
    payload = json.loads(out.content)
    assert payload["error_code"] == expected
    assert payload["hint"]
    if "iso" in request.tool_call.get("args", {}).get("request", "") or "2026-" in request.tool_call.get("args", {}).get("request", "") or "15:00:00" in request.tool_call.get("args", {}).get("request", ""):
        assert "customer's own date and time words" in payload["hint"]


async def test_unknown_tool_name_is_left_to_the_tool_node(test_db):
    user = await a_user(test_db)
    holder = SnapshotHolder(test_db, user, asked_at=now_utc(), thread_id=THREAD_ID)
    call = {"name": "create_appointment", "args": {"x": 1}, "id": "c1", "type": "tool_call"}
    state = {"messages": [AIMessage(content="", tool_calls=[call])]}
    runtime = ToolRuntime(
        state=state,
        context=_context(user, asked_at=now_utc()),
        config={},
        stream_writer=lambda _: None,
        tool_call_id="c1",
        store=None,
    )
    handler = Handler()

    out = await ToolRulesMiddleware(holder).awrap_tool_call(
        ToolCallRequest(tool_call=call, tool=None, state=state, runtime=runtime),
        handler,
    )

    assert handler.calls == 1
    assert out.content == "ran"


async def test_cancel_first_gate_orders_cancel_before_move_and_releases_on_refusal(test_db):
    user = await a_user(test_db)
    holder = SnapshotHolder(test_db, user, asked_at=now_utc(), thread_id=THREAD_ID)
    tools = {tool.name: tool for tool in make_orchestrator_tools(test_db, user, holder)}
    mw = ToolRulesMiddleware(holder)

    # 1. Valid [propose_move, propose_cancel] in same AIMessage -> propose_cancel finishes BEFORE propose_move starts
    move_id, cancel_id = "c-move", "c-cancel"
    ai_calls = [
        {"name": "propose_move", "args": _MOVE, "id": move_id, "type": "tool_call"},
        {"name": "propose_cancel", "args": _CANCEL, "id": cancel_id, "type": "tool_call"},
    ]
    state = {"messages": [HumanMessage("Hủy A rồi dời B"), AIMessage(content="", tool_calls=ai_calls)]}
    asked_at = now_utc()
    ctx_1 = _context(user, asked_at=asked_at)
    req_move = ToolCallRequest(
        tool_call=ai_calls[0],
        tool=tools["propose_move"],
        state=state,
        runtime=ToolRuntime(state=state, context=ctx_1, config={}, stream_writer=lambda _: None, tool_call_id=move_id, store=None),
    )
    req_cancel = ToolCallRequest(
        tool_call=ai_calls[1],
        tool=tools["propose_cancel"],
        state=state,
        runtime=ToolRuntime(state=state, context=ctx_1, config={}, stream_writer=lambda _: None, tool_call_id=cancel_id, store=None),
    )

    order: list[str] = []

    async def recording_handler(req: ToolCallRequest) -> ToolMessage:
        order.append(f"start:{req.tool_call['name']}")
        if req.tool_call["name"] == "propose_cancel":
            await asyncio.sleep(0.03)
        order.append(f"end:{req.tool_call['name']}")
        return ToolMessage(content="ran", name=req.tool_call["name"], tool_call_id=req.tool_call["id"])

    await asyncio.wait_for(
        asyncio.gather(
            mw.awrap_tool_call(req_move, recording_handler),
            mw.awrap_tool_call(req_cancel, recording_handler),
        ),
        timeout=1.0,
    )
    assert order == [
        "start:propose_cancel",
        "end:propose_cancel",
        "start:propose_move",
        "end:propose_move",
    ]

    # 2. Refused propose_cancel (bad_args) still releases gate via try/finally without hanging 5s timeout
    bad_move_id, bad_cancel_id = "c-move-2", "c-cancel-2"
    ai_calls_2 = [
        {"name": "propose_move", "args": _MOVE, "id": bad_move_id, "type": "tool_call"},
        {"name": "propose_cancel", "args": {}, "id": bad_cancel_id, "type": "tool_call"},
    ]
    state_2 = {"messages": [HumanMessage("Hủy A rồi dời B"), AIMessage(content="", tool_calls=ai_calls_2)]}
    ctx_2 = _context(user, asked_at=asked_at)
    req_move_2 = ToolCallRequest(
        tool_call=ai_calls_2[0],
        tool=tools["propose_move"],
        state=state_2,
        runtime=ToolRuntime(state=state_2, context=ctx_2, config={}, stream_writer=lambda _: None, tool_call_id=bad_move_id, store=None),
    )
    req_cancel_2 = ToolCallRequest(
        tool_call=ai_calls_2[1],
        tool=tools["propose_cancel"],
        state=state_2,
        runtime=ToolRuntime(state=state_2, context=ctx_2, config={}, stream_writer=lambda _: None, tool_call_id=bad_cancel_id, store=None),
    )
    res_move, res_cancel = await asyncio.wait_for(
        asyncio.gather(
            mw.awrap_tool_call(req_move_2, recording_handler),
            mw.awrap_tool_call(req_cancel_2, recording_handler),
        ),
        timeout=1.0,
    )
    assert res_move.content == "ran"
    assert _error_code(res_cancel) == "bad_args"


async def _orchestrator_turn(db, user, model, *, question, initial_state=None, holder=None, mark_protected=None):
    asked_at = now_utc() + timedelta(seconds=5)
    turn_id = uuid.uuid4().hex
    holder = holder or SnapshotHolder(db, user, asked_at=asked_at, thread_id=THREAD_ID)
    agent = create_agent(
        model=model,
        tools=make_orchestrator_tools(db, user, holder),
        middleware=[ToolRulesMiddleware(holder)],
        state_schema=SalonState,
        context_schema=SalonContext,
    )
    state = await agent.ainvoke(
        {**(initial_state or {}), "messages": [HumanMessage(question)]},
        context=_context(user, asked_at=asked_at, turn_id=turn_id, question=question, mark_protected=mark_protected),
    )
    return state, holder, turn_id


async def test_parallel_appointment_tasks_are_allowed_through_create_agent(test_db, monkeypatch):
    user = await a_user(test_db)
    use_model(monkeypatch, scripted([tool_call("list_my_appointments", {}), result(status="ok")] * 2))
    model = scripted([
        tool_calls(
            ("appointment_task", {"request": "List upcoming appointments"}),
            ("appointment_task", {"request": "Check tomorrow morning"}),
        ),
        AIMessage(content="Dạ em đã xem ạ."),
    ])
    state, *_ = await _orchestrator_turn(test_db, user, model, question="Xem lịch giúp chị")
    msgs = _tool_messages(state)
    assert len(msgs) == 2
    assert all(m.status == "success" for m in msgs)


async def test_remember_address_rejects_unknown_form(test_db):
    await default_hours(test_db)
    user = await a_user(test_db)
    model = scripted([tool_call("remember_address", {"form": "em"}), AIMessage(content="Dạ")])

    state, *_ = await _orchestrator_turn(test_db, user, model, question="gọi em cũng được")

    [message] = _tool_messages(state)
    assert _error_code(message) == "bad_args"
    assert (await UserRepository(test_db).get_by_id(str(user.id))).self_address is None


async def test_retry_budget_reads_stateless_specialist_failures(test_db):
    user = await a_user(test_db)
    request, holder = await _request(test_db, user, "appointment_task", _APPT, {})
    turn_id = request.runtime.context.turn_id

    def failure(turn):
        return ToolMessage(
            content="failed",
            name="appointment_task",
            tool_call_id=uuid.uuid4().hex,
            status="error",
            artifact={"turn_id": turn, "domain": "appointment"},
        )

    request.state["messages"] += [failure("old"), failure(turn_id)]
    middleware = ToolRulesMiddleware(holder)
    assert middleware._violation(request) is None
    request.state["messages"].append(failure(turn_id))
    assert middleware._violation(request) == ("retry_exhausted", None)


async def test_propose_book_marks_protected_synchronously_and_persists_proposal(test_db, monkeypatch):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(15)
    use_model(monkeypatch, scripted([
        tool_call("parse_time", {
            "date_kind": "relative_day",
            "relative_day": "tomorrow",
            "hour": 3,
            "part_of_day": "chieu",
            "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": at.isoformat()}),
        result(status="ok"),
    ]))
    protected_calls = 0

    def mark_protected() -> None:
        nonlocal protected_calls
        protected_calls += 1

    model = scripted([
        tool_call("appointment_task", {"request": "Book tomorrow at 3pm"}),
        tool_call("propose_book", {"start_at": at.isoformat(), "service_ids": []}),
        AIMessage(content="Dạ em đã tạo đề xuất đặt lịch 3 giờ chiều mai để chị xác nhận ạ."),
    ])
    state, *_ = await _orchestrator_turn(
        test_db, user, model, question="Đặt 3 giờ chiều mai", mark_protected=mark_protected,
    )
    assert protected_calls == 1
    prop_tm = [m for m in _tool_messages(state) if m.name == "propose_book"][0]
    payload = json.loads(prop_tm.content)
    assert payload["status"] == "proposed"
    assert prop_tm.artifact["status"] == "proposed"
    assert await test_db.proposals.count_documents({"status": "pending"}) == 1


def test_resolve_known_day_prefers_active_revision_and_single_recent_day():
    asked = now_utc()
    d1 = tomorrow_at(15).date()
    d2 = (tomorrow_at(15) + timedelta(days=1)).date()
    rev = {"day": d1.isoformat(), "expires_at": (asked + timedelta(minutes=10)).isoformat()}
    expired_rev = {"day": d1.isoformat(), "expires_at": (asked - timedelta(minutes=1)).isoformat()}

    assert resolve_known_day(rev, [], turn_id="t1", asked_at=asked) == d1
    msgs_one = [
        HumanMessage("mai"),
        ToolMessage(
            content="{}",
            name="appointment_task",
            tool_call_id="c1",
            status="success",
            artifact={
                "turn_id": "t1",
                "domain": "appointment",
                "results": [{"source_tool": "parse_time", "result": {"purpose": "booking_slot", "date": d2.isoformat()}}],
            },
        ),
    ]
    assert resolve_known_day(expired_rev, msgs_one, turn_id="t1", asked_at=asked) == d2
    msgs_two = [
        *msgs_one,
        ToolMessage(
            content="{}",
            name="appointment_task",
            tool_call_id="c2",
            status="success",
            artifact={
                "turn_id": "t1",
                "domain": "appointment",
                "results": [{"source_tool": "parse_time", "result": {"purpose": "inquiry", "date": d1.isoformat()}}],
            },
        ),
    ]
    assert resolve_known_day(None, msgs_two, turn_id="t1", asked_at=asked) is None
