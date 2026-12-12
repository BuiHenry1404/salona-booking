import json
from datetime import timedelta
from types import SimpleNamespace

import httpx
import openai
import pytest
import structlog.testing
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.salon.orchestrator.middleware.budget import (
    BudgetMiddleware,
    LlmBudgetExceeded,
    consume_llm_budget,
    has_llm_budget,
)
from app.agents.salon.orchestrator.middleware.content_filter import (
    ContentFilterMiddleware,
)
from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.orchestrator.verify import (
    REWRITE_DIRECTLY_HINT,
    VERIFY_CODES,
    VERIFY_HINTS,
    TruthVerdict,
    build_verifier_state,
    build_verify_reply_node,
    has_machine_timestamp,
    should_run_verifier,
)
from app.agents.salon.shared.artifacts import VERIFY_HINT_MARK
from app.agents.salon.shared.context import SnapshotHolder
from app.core.clock import now_utc, to_local
from app.core.config import settings
from app.repositories.proposal import ProposalRepository
from tests.salon.subagents import a_user, seed_mock_catalogue


class _FakeVerifierModel:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def with_structured_output(self, schema):
        parent = self

        class _Runner:
            async def ainvoke(self, messages):
                parent.calls += 1
                if isinstance(parent.result, Exception):
                    raise parent.result
                return parent.result

        return _Runner()


def test_deterministic_timestamp_and_hints_coverage():
    assert has_machine_timestamp("2026-12-10T15:00:00+07:00") is True
    assert has_machine_timestamp("2026-12-10") is True
    assert has_machine_timestamp("15:00:00") is True
    assert has_machine_timestamp("3:15") is False
    assert has_machine_timestamp("15:30") is False
    assert set(VERIFY_CODES) <= set(VERIFY_HINTS)


def test_should_run_verifier_skips_pure_greeting_price_and_hours():
    msgs = [
        HumanMessage("Sơn gel bao nhiêu tiền?"),
        ToolMessage(content="{}", name="service_task", tool_call_id="c1", status="success",
                    artifact={"turn_id": "t1", "domain": "service", "results": []}),
    ]
    assert should_run_verifier(messages=msgs, turn_id="t1", pending=None, pending_outcome=None) is False

    appt_msgs = [
        *msgs,
        ToolMessage(content="{}", name="appointment_task", tool_call_id="c2", status="success",
                    artifact={"turn_id": "t1", "domain": "appointment", "results": []}),
    ]
    assert should_run_verifier(messages=appt_msgs, turn_id="t1", pending=None, pending_outcome=None) is True


def test_build_verifier_state_excludes_queued_dependent_slot_from_unavailable():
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
    state = build_verifier_state(pending=None, approved=None, messages=msgs, turn_id="t1", catalog_names={})
    assert state["unavailable_slots"] == []


@pytest.mark.asyncio
async def test_verify_reply_node_retry_strips_draft_and_fallback_on_second_failure(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-v1")
    ctx = SalonContext(user_id=str(user.id), turn_id="t-v1", thread_id="th-v1", asked_at=now, question="đặt mai 3h", preset=None)
    runtime = SimpleNamespace(context=ctx)

    # 1. Pure greeting: verifier NOT called -> verify_route == "done"
    fake = _FakeVerifierModel(TruthVerdict(ok=True))
    node = build_verify_reply_node(test_db, user, holder, verifier_model=fake)
    out = await node({"messages": [HumanMessage("Chào tiệm"), AIMessage("Dạ em chào chị ạ.")], "verify_retries": 0}, runtime)
    assert out["verify_route"] == "done"
    assert fake.calls == 0

    # 2. Invented VND price triggers retry -> strips bad draft & adds VERIFY_HINT_MARK
    out_price = await node({
        "messages": [HumanMessage("Giá sao em"), AIMessage("Dạ sơn gel giá 999 nghìn ạ.")],
        "verify_retries": 0,
    }, runtime)
    assert out_price["verify_route"] == "retry"
    assert out_price["verify_retries"] == 1
    assert not any(isinstance(m, AIMessage) for m in out_price["messages"])
    assert VERIFY_HINT_MARK in out_price["messages"][-1].additional_kwargs
    assert "unknown_price" in out_price["messages"][-1].additional_kwargs[VERIFY_HINT_MARK]

    # 3. Verifier catches claims_completed on attempt 1 -> retry; on attempt 2 -> fail-closed card_fallback_reply
    await ProposalRepository(test_db).insert(
        {
            "intent_id": "iv-1",
            "assembly_key": "ak-v1",
            "kind": "book",
            "start_at": now + timedelta(days=1),
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
            "recovery": {"request": {"intent_id": "iv-1", "kind": "book", "service_ids": [ids["Sơn gel"]], "next_requests": []},
                         "commit_turn_id": "t-v1", "previous_digest": None, "dropped_reported": False},
        },
        user_id=str(user.id), thread_id="th-v1", now=now,
    )
    bad_verifier = _FakeVerifierModel(TruthVerdict(ok=False, violation="claims_completed", offending_phrase="em đã đặt xong"))
    node_bad = build_verify_reply_node(test_db, user, holder, verifier_model=bad_verifier)
    state1 = {
        "messages": [HumanMessage("đặt mai 3h"), AIMessage("Dạ em đã đặt xong lịch rồi ạ.")],
        "verify_retries": 0,
    }
    res1 = await node_bad(state1, runtime)
    assert res1["verify_route"] == "retry"
    assert res1["verify_retries"] == 1
    assert res1["messages"][-1].additional_kwargs[VERIFY_HINT_MARK] == ["claims_completed"]

    state2 = {
        "messages": [*res1["messages"], AIMessage("Dạ em đã đặt xong lịch cho chị rồi ạ.")],
        "verify_retries": 1,
    }
    res2 = await node_bad(state2, runtime)
    assert res2["verify_route"] == "done"
    assert res2["messages"][-1].additional_kwargs.get("salon_source") == "code"
    assert "đề xuất" in res2["messages"][-1].text.lower()
    assert not any(VERIFY_HINT_MARK in m.additional_kwargs for m in res2["messages"])

    # 4. Code-sourced message short-circuits cleanly (0 verifier calls)
    boom = _FakeVerifierModel(RuntimeError("should not run"))
    node_boom = build_verify_reply_node(test_db, user, holder, verifier_model=boom)
    res_code = await node_boom({
        "messages": [HumanMessage("hi"), AIMessage("Dạ em chào chị.", additional_kwargs={"salon_source": "code"})],
        "verify_retries": 0,
    }, runtime)
    assert res_code["verify_route"] == "done"
    assert boom.calls == 0

    # 5. Verifier timeout / error fails closed immediately (no retry loop on infra error)
    res_err = await node_boom({
        "messages": [HumanMessage("đặt mai 3h"), AIMessage("Dạ em đã tạo đề xuất.")],
        "verify_retries": 0,
    }, runtime)
    assert res_err["verify_route"] == "done"
    assert res_err["messages"][-1].additional_kwargs.get("salon_source") == "code"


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


@pytest.mark.asyncio
async def test_verify_reply_retry_hint_includes_no_apology_instruction(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-no-apology")
    ctx = SalonContext(
        user_id=str(user.id),
        turn_id="t-na-1",
        thread_id="th-no-apology",
        asked_at=now,
        question="đặt mai 3h",
        preset=None,
    )
    runtime = SimpleNamespace(context=ctx)

    node = build_verify_reply_node(test_db, user, holder, verifier_model=_FakeVerifierModel(TruthVerdict(ok=True)))
    out_det = await node({
        "messages": [HumanMessage("Giá sao em"), AIMessage("Dạ sơn gel giá 999 nghìn ạ.")],
        "verify_retries": 0,
    }, runtime)
    assert out_det["verify_route"] == "retry"
    assert isinstance(out_det["messages"][-1], HumanMessage)
    assert out_det["messages"][-1].id == "verify-hint-t-na-1"
    det_payload = json.loads(out_det["messages"][-1].content)
    assert det_payload["violations"] == ["unknown_price"]
    assert VERIFY_HINTS["unknown_price"] in det_payload["hint"]
    assert det_payload["hint"].endswith(REWRITE_DIRECTLY_HINT)
    assert det_payload["hint"].count(REWRITE_DIRECTLY_HINT) == 1

    await ProposalRepository(test_db).insert(
        {
            "intent_id": "iv-na",
            "assembly_key": "ak-na",
            "kind": "book",
            "start_at": now + timedelta(days=1),
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
            "recovery": {
                "request": {"intent_id": "iv-na", "kind": "book", "service_ids": [ids["Sơn gel"]], "next_requests": []},
                "commit_turn_id": "t-na-1",
                "previous_digest": None,
                "dropped_reported": False,
            },
        },
        user_id=str(user.id),
        thread_id="th-no-apology",
        now=now,
    )
    bad_verifier = _FakeVerifierModel(TruthVerdict(ok=False, violation="claims_completed", offending_phrase="đã đặt xong"))
    node_bad = build_verify_reply_node(test_db, user, holder, verifier_model=bad_verifier)
    out_ver = await node_bad({
        "messages": [HumanMessage("đặt mai 3h"), AIMessage("Dạ em đã đặt xong rồi ạ.")],
        "verify_retries": 0,
    }, runtime)
    assert out_ver["verify_route"] == "retry"
    assert isinstance(out_ver["messages"][-1], HumanMessage)
    assert out_ver["messages"][-1].id == "verify-hint-t-na-1"
    ver_payload = json.loads(out_ver["messages"][-1].content)
    assert ver_payload["violations"] == ["claims_completed"]
    assert VERIFY_HINTS["claims_completed"] in ver_payload["hint"]
    assert ver_payload["hint"].endswith(REWRITE_DIRECTLY_HINT)
    assert ver_payload["hint"].count(REWRITE_DIRECTLY_HINT) == 1


@pytest.mark.asyncio
async def test_truth_verifier_logs_privacy_safe_model_filtered_on_content_filter(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-ver-cf")
    ctx = SalonContext(
        user_id=str(user.id),
        turn_id="t-ver-cf",
        thread_id="th-ver-cf",
        asked_at=now,
        question="đặt mai 3h",
        preset=None,
    )
    runtime = SimpleNamespace(context=ctx)
    await ProposalRepository(test_db).insert(
        {
            "intent_id": "iv-vcf",
            "assembly_key": "ak-vcf",
            "kind": "book",
            "start_at": now + timedelta(days=1),
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
            "recovery": {
                "request": {"intent_id": "iv-vcf", "kind": "book", "service_ids": [ids["Sơn gel"]], "next_requests": []},
                "commit_turn_id": "t-ver-cf",
                "previous_digest": None,
                "dropped_reported": False,
            },
        },
        user_id=str(user.id),
        thread_id="th-ver-cf",
        now=now,
    )
    cf_exc = openai.BadRequestError(
        "sensitive verifier prompt leak",
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
        body={
            "code": "content_filter",
            "message": "sensitive verifier prompt leak",
            "innererror": {"content_filter_result": {"jailbreak": {"filtered": True, "detected": True}}},
        },
    )
    node = build_verify_reply_node(test_db, user, holder, verifier_model=_FakeVerifierModel(cf_exc))

    with structlog.testing.capture_logs() as logs:
        res = await node(
            {"messages": [HumanMessage("đặt mai 3h"), AIMessage("Dạ em đã tạo đề xuất.")], "verify_retries": 0},
            runtime,
        )

    assert res["verify_route"] == "done"
    assert res["messages"][-1].additional_kwargs.get("salon_source") == "code"
    assert [e["extra"] for e in logs if e["event"] == "model_filtered"] == [{
        "category": "content_filter",
        "model": "verifier",
        "stage": "prompt",
        "triggers": ["jailbreak"],
        "retried": False,
    }]
    assert "sensitive verifier prompt leak" not in json.dumps(logs, default=str)


@pytest.mark.asyncio
async def test_truth_verifier_extracts_completion_content_filter_from_httpx_response(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-ver-cf-comp")
    ctx = SalonContext(
        user_id=str(user.id),
        turn_id="t-ver-cf-comp",
        thread_id="th-ver-cf-comp",
        asked_at=now,
        question="đặt mai 3h",
        preset=None,
    )
    runtime = SimpleNamespace(context=ctx)
    await ProposalRepository(test_db).insert(
        {
            "intent_id": "iv-vcf-comp",
            "assembly_key": "ak-vcf-comp",
            "kind": "book",
            "start_at": now + timedelta(days=1),
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
            "recovery": {
                "request": {
                    "intent_id": "iv-vcf-comp",
                    "kind": "book",
                    "service_ids": [ids["Sơn gel"]],
                    "next_requests": [],
                },
                "commit_turn_id": "t-ver-cf-comp",
                "previous_digest": None,
                "dropped_reported": False,
            },
        },
        user_id=str(user.id),
        thread_id="th-ver-cf-comp",
        now=now,
    )
    cf_exc = openai.ContentFilterFinishReasonError()
    cf_exc.response = httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": "content_filter",
                    "content_filter_results": {
                        "hate": {"filtered": False, "severity": "safe"},
                        "protected_material_text": {"filtered": True, "detected": True},
                    },
                }
            ]
        },
    )
    node = build_verify_reply_node(test_db, user, holder, verifier_model=_FakeVerifierModel(cf_exc))

    with structlog.testing.capture_logs() as logs:
        res = await node(
            {"messages": [HumanMessage("đặt mai 3h"), AIMessage("Dạ em đã tạo đề xuất.")], "verify_retries": 0},
            runtime,
        )

    assert res["verify_route"] == "done"
    assert res["messages"][-1].additional_kwargs.get("salon_source") == "code"
    assert [e["extra"] for e in logs if e["event"] == "model_filtered"] == [{
        "category": "content_filter",
        "model": "verifier",
        "stage": "completion",
        "triggers": ["protected_material_text"],
        "retried": False,
    }]


def test_fallback_hints_maps_service_needs_clarification_to_service():
    from app.agents.salon.orchestrator.verify import _fallback_hints_from_turn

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
    from app.agents.salon.booking.queue import build_retime_revision
    from app.agents.salon.orchestrator.verify import code_fallback_reply
    from app.services.proposal import ProposalService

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
