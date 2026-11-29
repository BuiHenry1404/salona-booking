"""Exercise the production structured orchestrator with a scripted provider."""
from datetime import timedelta

import httpx
import openai
import pytest
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from structlog.testing import capture_logs

from app.agents.salon.orchestrator import agent, middleware
from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.turn.ledger import TurnLedger
from app.core.clock import now_utc
from app.core.config import settings
from tests.fakes import scripted, tool_call
from tests.salon.orchestrator.test_middleware import (
    THREAD_ID,
    _check_history,
    _pending,
    recorder,
)
from tests.salon.subagents import a_user, default_hours, result, tomorrow_at, use_model

FORMAT = "TurnOutcomeDict"
KEEP = {"action": "keep", "mutations": [], "clear_reason": None}


def outcome(text="Dạ vâng ạ.", booking=None):
    return tool_call(FORMAT, {"reply": text, "booking": KEEP if booking is None else booking})


def booking(
    *,
    transition="open",
    kind="book",
    service_action="clear",
    service_wanted=None,
    service_ids=(),
    time_action=None,
    day=None,
    start_at=None,
    target_id=None,
):
    if service_wanted is None:
        service_wanted = kind == "book" and service_action != "clear"
    if time_action is None:
        time_action = "set" if start_at is not None else ("clear" if kind == "cancel" else "keep")
    return {
        "action": "apply",
        "clear_reason": None,
        "mutations": [{
            "transition": transition,
            "kind": kind,
            "service_wanted": service_wanted,
            "service_action": service_action,
            "service_ids": list(service_ids),
            "time_action": time_action,
            "day": day,
            "start_at": start_at,
            "target_id": target_id,
        }],
    }


_APPT_BOOK = {
    "action": "validate_book",
    "operation_id": "op1",
    "request": "Validate 5pm tomorrow",
}


def _hold_script(when, *, hour=5, part_of_day="chieu"):
    return scripted([
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": hour, "part_of_day": part_of_day, "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": when.isoformat()}),
        result(status="ok"),
    ])


def model_filter():
    return openai.BadRequestError(
        "Filtered", response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
        body={"code": "content_filter", "message": "sensitive provider details"})


@pytest.fixture
async def run(test_db, monkeypatch):
    user = await a_user(test_db)
    await default_hours(test_db)
    async def invoke(replies, *, question="Chào em", state=None, history=(), summary=None):
        model = recorder(replies)
        monkeypatch.setattr(agent, "build_chat_model", lambda **kw: model)
        monkeypatch.setattr(middleware, "build_chat_model", lambda **kw: summary if summary is not None else scripted([]))
        context = SalonContext(str(user.id), "turn-seven", THREAD_ID,
                               now_utc() + timedelta(seconds=1), question, None)
        ledger = TurnLedger(test_db)
        await ledger.start(turn_id=context.turn_id, user_id=context.user_id, thread_id=THREAD_ID,
                           asked_at=context.asked_at, kind="typed")
        holder = SnapshotHolder(test_db, user, asked_at=context.asked_at, thread_id=THREAD_ID)
        graph = agent.build_orchestrator(test_db, user, holder)
        value = await graph.ainvoke({"guard_rewrites": 0, "turn_id": context.turn_id, **(state or {}),
                                     "messages": [*history, HumanMessage(question)]},
                                    {"configurable": {"thread_id": THREAD_ID},
                                     "recursion_limit": agent.recursion_limit(graph)}, context=context)
        _check_history(value["messages"])
        return value, model
    return user, invoke


@pytest.mark.parametrize("invalid", [False, True])
async def test_mixed_calls_defer_valid_and_invalid_outcomes(run, invalid, monkeypatch):
    _, invoke = run
    specialist = scripted([tool_call("get_shop_hours", {}), result(status="ok")])
    use_model(monkeypatch, specialist)
    domain = tool_call("shop_info_task", {"request": "Get opening hours"}, id="hours")
    if invalid:
        domain.invalid_tool_calls = [{"name": FORMAT, "id": "draft", "args": "{", "error": "invalid", "type": "invalid_tool_call"}]
    else:
        domain.tool_calls.extend(outcome("Bản nháp", booking()).tool_calls)

    def after_tool(messages):
        assert isinstance(messages[-1], ToolMessage) and messages[-1].tool_call_id == "hours"
        assert messages[-1].artifact["results"][0]["source_tool"] == "get_shop_hours"
        assert all("Bản nháp" not in str(m.content) for m in messages)
        return outcome("Tiệm mở từ 8 giờ sáng ạ.")
    value, model = await invoke([domain, after_tool])
    assert len(model.calls) == 2 and len(specialist.calls) == 2
    assert value["booking_commit_result"] == {"status": "noop_keep"}
    assert value["messages"][-1].text == "Tiệm mở từ 8 giờ sáng ạ."
    assert len(value["messages"]) == 4


async def test_rejected_outcome_can_commit_after_rewrite(run):
    _, invoke = run
    value, model = await invoke([
        outcome(booking=booking(time_action="set", start_at=tomorrow_at(17).isoformat())),
        outcome(booking=booking()),
    ])
    assert value["booking_commit_result"]["status"] == "committed"
    assert value["booking_committed_turn_id"] == "turn-seven"
    assert value["booking_intent"]["asks"] == ["day"]
    assert model.offered[1] == [FORMAT]
    assert len(value["messages"]) == 2


async def test_noop_keep_keeps_decision_result(run, test_db):
    user, invoke = run
    await _pending(test_db, user)
    decision = tool_call("decide_pending", {"label": "approve", "reason": "Customer agreed.",
                                           "aside": None, "change": None})
    value, _ = await invoke([decision, outcome("Em đã đặt lịch rồi ạ.")], question="Đồng ý")
    assert value["booking_control_result"]["status"] == "approved"
    assert value["messages"][-1].text == "Em đã đặt lịch rồi ạ."
    assert await test_db.appointments.count_documents({"status": "booked"}) == 1


async def test_validation_retry_ignores_format_in_tool_budget(run, test_db, monkeypatch):
    user, invoke = run
    monkeypatch.setattr(settings, "salon_tool_calls_per_turn", 1)
    when = tomorrow_at(17)
    specialist = _hold_script(when)
    use_model(monkeypatch, specialist)
    value, model = await invoke([
        tool_call("appointment_task", _APPT_BOOK),
        tool_call(FORMAT, {"reply": "missing booking"}), from_hold,
    ], question="Đặt cho chị 5 giờ chiều mai.")
    assert len(model.calls) == 3 and len(specialist.calls) == 3
    assert await test_db.rate_limits.count_documents({"key": f"llm:user:{user.id}"}) == 6
    assert value.get("guard_rewrites") == 0
    assert value["booking_commit_result"]["proposal_id"]
    assert await test_db.proposals.count_documents({}) == 1
    assert len(value["messages"]) == 4


async def test_second_real_call_exceeds_shared_budget(run, monkeypatch):
    user, invoke = run
    monkeypatch.setattr(settings, "salon_tool_calls_per_turn", 1)
    with pytest.raises(ToolCallLimitExceededError):
        await invoke([tool_call("remember_address", {"form": "cô"}), tool_call("remember_address", {"form": "chị"})])
    assert user.self_address == "cô"


async def test_plain_text_retries_without_committing_draft(run):
    _, invoke = run
    value, model = await invoke([AIMessage("Em đã giữ chỗ."), outcome(booking=booking())])
    assert len(model.calls) == 2
    assert value["booking_commit_result"]["status"] == "committed"
    assert len(value["messages"]) == 2


async def test_guard_rewrite_after_commit_changes_only_reply(run):
    _, invoke = run
    value, model = await invoke([outcome("Em đã giữ chỗ.", booking()), outcome("Chị cho em giờ cụ thể để em đặt lịch nhé.",
        {"action": "clear", "mutations": [], "clear_reason": "customer_cancelled"})])
    assert len(model.calls) == 2 and model.offered[-1] == [FORMAT]
    assert value["booking_intent"]["asks"] == ["day"]
    assert value["messages"][-1].text == "Chị cho em giờ cụ thể để em đặt lịch nhé."
    assert len(value["messages"]) == 2


async def test_plain_text_after_guard_rewrite_falls_back_without_reusing_stale_outcome(run):
    _, invoke = run
    value, model = await invoke([outcome("Em đã giữ chỗ.", booking()), AIMessage("Em đã giữ chỗ.")])
    assert len(model.calls) == 2
    assert value["booking_intent"]["asks"] == ["day"]
    assert "ngày" in value["messages"][-1].text
    assert value["messages"][-1].additional_kwargs["salon_source"] == "code"
    assert len(value["messages"]) == 2


@pytest.mark.parametrize("filtered", [model_filter(), outcome("Em đã giữ chỗ.", booking()).model_copy(
    update={"response_metadata": {"finish_reason": "content_filter"}})])
async def test_content_filter_ends_without_draft_or_retry(run, test_db, filtered):
    user, invoke = run
    proposal = await _pending(test_db, user)
    value, model = await invoke([filtered])
    assert len(model.calls) == 1
    assert not value.get("booking_committed_turn_id")
    assert not value.get("booking_intent")
    assert "đề xuất" in value["messages"][-1].text
    assert value["messages"][-1].additional_kwargs["salon_source"] == "code"
    assert await test_db.proposals.count_documents({"_id": proposal.id, "status": "pending"}) == 1


@pytest.mark.parametrize("filtered", [
    model_filter(),
    AIMessage("Sensitive summary draft", response_metadata={"finish_reason": "content_filter"}),
], ids=["provider-error", "finish-reason"])
async def test_filtered_history_summary_falls_back_without_retry(run, test_db, monkeypatch, filtered):
    user, invoke = run
    proposal = await _pending(test_db, user)
    monkeypatch.setattr(settings, "salon_summary_trigger_tokens", 50)
    old = []
    for i in range(settings.salon_summary_keep_messages):
        old.extend([HumanMessage(f"Câu cũ {i}"), AIMessage(f"Dạ trả lời {i} ạ.")])
    summary = scripted([filtered, AIMessage("Unexpected summary retry")], tags=("summary",))
    question = "Chị có cần xác nhận không?"

    with capture_logs() as logs:
        value, model = await invoke([outcome("Unexpected receptionist call")], question=question, history=old,
                                    summary=summary)

    assert len(summary.calls) == 1
    assert model.calls == []
    assert value["messages"][-2].text == question
    assert "đề xuất" in value["messages"][-1].text
    assert value["messages"][-1].additional_kwargs["salon_source"] == "code"
    assert not value.get("booking_committed_turn_id")
    assert await test_db.proposals.count_documents({"_id": proposal.id, "status": "pending"}) == 1
    assert [event["extra"] for event in logs if event["event"] == "model_filtered"] == [
        {"category": "content_filter", "model": None},
    ]
    assert "sensitive provider details" not in str(logs)
    assert "Sensitive summary draft" not in str(logs)


async def test_pending_appointment_inquiry_remains_readable(run, test_db, monkeypatch):
    user, invoke = run
    await _pending(test_db, user)
    from app.services.appointment import AppointmentService
    await AppointmentService(test_db).create(user, tomorrow_at(11), None)
    use_model(monkeypatch, scripted([tool_call("list_my_appointments", {}), result(status="ok")]))
    text = "Chị có lịch lúc 11 giờ sáng mai ạ."
    value, model = await invoke([
        tool_call("appointment_task", {
            "action": "list_appointments", "operation_id": "op1", "request": "List my appointments",
        }),
        outcome(text),
    ], question="Chị có lịch nào?")
    assert "appointment_task" in model.offered[0]
    artifact = value["messages"][-2].artifact
    assert artifact["results"][0]["result"]["appointments"]
    assert value["messages"][-1].text == text and value["guard_rewrites"] == 0
    assert await test_db.proposals.count_documents({"status": "pending"}) == 1


def from_hold(messages):
    tool = next(m for m in messages if isinstance(m, ToolMessage) and m.name == "appointment_task")
    held = next(
        entry["result"]["held"]
        for entry in tool.artifact["results"]
        if entry["source_tool"] == "hold_slot"
    )
    return outcome(
        "Em đã tạo đề xuất đặt lịch lúc 5 giờ chiều mai để chị xác nhận ạ.",
        booking(time_action="set", start_at=held["iso"]),
    )


async def test_must_decide_rewrite_reuses_same_turn_refs(run, test_db, monkeypatch):
    user, invoke = run
    first = await _pending(test_db, user)
    when = tomorrow_at(17)
    use_model(monkeypatch, _hold_script(when))
    decline = tool_call("decide_pending", {"label": "reject", "reason": "Customer declined.",
                                          "aside": None, "change": None})
    text = "Bỏ đề xuất cũ. Đặt cho chị 5 giờ chiều mai."
    value, model = await invoke([tool_call("appointment_task", _APPT_BOOK),
                                 from_hold, decline, from_hold], question=text)
    assert model.offered[2] == [FORMAT, "decide_pending"]
    assert model.offered[3] == [FORMAT]
    assert value["booking_control_result"]["status"] == "rejected"
    assert value["booking_commit_result"]["proposal_id"] != str(first.id)
    assert await test_db.proposals.count_documents({"status": "pending"}) == 1
    assert await test_db.proposals.count_documents({"status": "rejected"}) == 1
    assert value["messages"][-1].text.startswith("Em đã tạo đề xuất")
    assert len(value["messages"]) == 6


async def test_proposal_validator_rejection_rewrites_even_a_neutral_reply(run, test_db, monkeypatch):
    _, invoke = run
    other = await a_user(test_db, phone="0909999999")
    when = tomorrow_at(17)
    use_model(monkeypatch, _hold_script(when))
    from app.agents.salon.orchestrator.middleware import turn_commit
    from app.services.appointment import AppointmentService
    original = turn_commit.prepare_proposal
    async def competing_customer(*args, **kwargs):
        await AppointmentService(test_db).create(other, when, None)
        return await original(*args, **kwargs)
    monkeypatch.setattr(turn_commit, "prepare_proposal", competing_customer)
    def neutral(messages):
        final = from_hold(messages)
        final.tool_calls[0]["args"]["reply"] = "Dạ vâng ạ."
        return final
    value, model = await invoke([tool_call("appointment_task", _APPT_BOOK),
                                 neutral, outcome("Chị nhắn em giờ khác nhé.")], question="Đặt cho chị 5 giờ chiều mai.")
    assert len(model.calls) == 3 and model.offered[-1] == [FORMAT]
    assert value["booking_commit_result"]["validation"]["status"] == "invalid"
    assert value["booking_intent"]["asks"] == ["time"]
    assert await test_db.proposals.count_documents({}) == 0


async def test_parallel_domain_tools_share_the_one_call_budget(run, test_db, monkeypatch):
    from tests.fakes import tool_calls
    _, invoke = run
    monkeypatch.setattr(settings, "salon_tool_calls_per_turn", 1)
    submodel = scripted([])
    use_model(monkeypatch, submodel)
    with pytest.raises(ToolCallLimitExceededError):
        await invoke([tool_calls(
            ("appointment_task", {"action": "list_appointments", "operation_id": "op1", "request": "List appointments"}),
            ("shop_info_task", {"request": "Get hours"}),
        )])
    assert not submodel.calls


async def test_filtered_rewrite_uses_committed_proposal(run, test_db, monkeypatch):
    _, invoke = run
    when = tomorrow_at(17)
    use_model(monkeypatch, _hold_script(when))
    def unsupported(messages):
        call = from_hold(messages)
        call.tool_calls[0]["args"]["reply"] = "Em đã giữ chỗ."
        return call
    value, model = await invoke([tool_call("appointment_task", _APPT_BOOK),
                                 unsupported, model_filter()], question="Đặt cho chị 5 giờ chiều mai.")
    assert len(model.calls) == 3
    assert await test_db.proposals.count_documents({"status": "pending"}) == 1
    assert value["booking_commit_result"]["proposal_id"]
    assert "đã tạo đề xuất đặt lịch" in value["messages"][-1].text
    assert "5 giờ chiều" in value["messages"][-1].text


async def test_price_reply_uses_unreferenced_service_artifact(run, test_db, monkeypatch):
    from tests.salon.subagents import seed_services
    _, invoke = run
    await seed_services(test_db)
    use_model(monkeypatch, scripted([tool_call("get_service", {"service_id": "blk-45"}), result(status="ok")]))
    text = "Dạ sơn gel giá từ 120 đến 180 nghìn ạ."
    value, model = await invoke([
        tool_call("service_task", {
            "purpose": "catalog", "operation_id": "op1", "request": "Look up gel polish prices",
        }),
        outcome(text),
    ])
    assert len(model.calls) == 2 and value["messages"][-1].text == text
    assert value["booking_commit_result"] == {"status": "noop_keep"}


async def test_specialist_content_filter_finishes_without_a_second_provider_call(run, test_db, monkeypatch):
    user, invoke = run
    await _pending(test_db, user)
    specialist = scripted([model_filter()])
    use_model(monkeypatch, specialist)
    value, model = await invoke([
        tool_call("service_task", {
            "purpose": "catalog", "operation_id": "op1", "request": "Find gel polish prices",
        }),
        outcome(booking=booking()),
    ])
    assert len(model.calls) == len(specialist.calls) == 1
    assert not value.get("booking_committed_turn_id")
    assert "đề xuất" in value["messages"][-1].text
    assert value["messages"][-1].additional_kwargs.get("salon_source") == "code"


async def test_creation_receipt_recovers_from_exact_precommit_intent(run, test_db, monkeypatch):
    from app.agents.salon.booking.lifecycle import reconcile
    from tests.salon.booking.test_lifecycle import active, request
    from tests.salon.subagents import seed_services
    user, invoke = run
    await seed_services(test_db)
    previous = active(request("collecting", None))
    when = tomorrow_at(17)
    use_model(monkeypatch, _hold_script(when))
    def continue_booking(messages):
        call = from_hold(messages)
        call.tool_calls[0]["args"]["booking"]["mutations"][0].update(
            transition="continue", service_action="keep", service_wanted=True)
        return call
    state = {"booking_intent": previous}
    value, _ = await invoke([tool_call("appointment_task", _APPT_BOOK),
                             continue_booking], question="5 giờ chiều mai nhé.", state=state)
    ledger = TurnLedger(test_db)
    asked_at = (await ledger.record("turn-seven")).asked_at
    holder = SnapshotHolder(test_db, user, asked_at=asked_at, thread_id=THREAD_ID)
    replayed = await reconcile(state, db=test_db, user=user, thread_id=THREAD_ID, holder=holder,
                               asked_at=asked_at, recovery_turn_id="turn-seven")
    assert replayed["booking_committed_turn_id"] == "turn-seven"
    assert replayed["booking_commit_result"] == value["booking_commit_result"]
    assert await test_db.proposals.count_documents({}) == 1


@pytest.mark.parametrize("occupied", [False, True])
async def test_keep_preserves_successor_creation_or_validation(run, test_db, occupied):
    from app.agents.salon.booking.lifecycle import prepare_proposal
    from app.services.appointment import AppointmentService
    from tests.salon.booking.test_lifecycle import active, request
    from tests.salon.subagents import seed_services
    user, invoke = run
    await seed_services(test_db)
    asked_at = now_utc()
    holder = SnapshotHolder(test_db, user, asked_at=asked_at, thread_id=THREAD_ID)
    parked = await prepare_proposal(active(request("one", 10), request("two", 14)), db=test_db, user=user,
                                    thread_id=THREAD_ID, holder=holder, asked_at=asked_at)
    if occupied:
        other = await a_user(test_db, phone="0909999999")
        await AppointmentService(test_db).create(other, tomorrow_at(14), None)
    approve = tool_call("decide_pending", {"label": "approve", "reason": "Customer agreed.",
                                          "aside": None, "change": None})
    value, _ = await invoke([approve, outcome(), outcome()], question="Đồng ý", state=parked)
    assert value["booking_control_result"]["status"] == "approved"
    assert value["booking_commit_result"]["status"] == "committed"
    if occupied:
        assert value["booking_commit_result"]["validation"]["status"] == "invalid"
        assert value["booking_intent"]["asks"] == ["time"]
    else:
        assert value["booking_commit_result"]["proposal_id"] == value["booking_control_result"]["next_proposal_id"]


async def test_plain_text_at_model_limit_ends_grounded_without_a_commit(run, monkeypatch):
    _, invoke = run
    monkeypatch.setattr(settings, "salon_model_calls_per_turn", 1)
    value, model = await invoke([AIMessage("Em đã giữ chỗ.")])
    assert len(model.calls) == 1
    assert not value.get("booking_committed_turn_id")
    assert value["messages"][-1].additional_kwargs.get("salon_source") == "code"
    assert len(value["messages"]) == 2


def test_stale_failed_and_previous_turn_artifacts_do_not_supply_inquiry_facts():
    from app.agents.salon.guard.results import artifact_facts, current_artifacts
    from tests.salon.subagents import moment
    def hours(**overrides):
        return {"domain": "shop_info", "turn_id": "current", "results": [{
            "source_tool": "get_shop_hours", "result": {"open": moment(tomorrow_at(8)),
                                                       "close": moment(tomorrow_at(17))}}], **overrides}
    def message(artifact, status="success", name="shop_info_task"):
        return ToolMessage("untrusted summary", artifact=artifact, status=status, name=name, tool_call_id="x")
    messages = [message(hours(stale=True)), message(hours(turn_id="old")), message(hours(), status="error"),
                message(hours(), name="appointment_task"), message(hours(status="error"))]
    assert artifact_facts(current_artifacts(messages, "current")) == []
    facts = artifact_facts(current_artifacts([message(hours())], "current"))
    assert [f.role for f in facts] == ["shop_open", "shop_close"]


@pytest.mark.parametrize(
    "mode",
    ["timeout_blocks_unique", "retry_get_service_commits", "no_service_cancel_commits"],
)
async def test_timeout_on_cancel_target_service_blocks_unique_fallback_while_controls_commit(
    run, test_db, monkeypatch, mode,
):
    from bson import ObjectId

    from app.services.appointment import AppointmentService
    from tests.fakes import Hang
    from tests.salon.subagents import moment, seed_services

    user, invoke = run
    await seed_services(test_db)
    appt = await AppointmentService(test_db).create(user, tomorrow_at(10), None, service_ids=["blk-60"])
    spoken = moment(tomorrow_at(10))["spoken"]
    cancel_mutation = booking(
        kind="cancel",
        service_action="clear",
        time_action="clear",
        target_id=str(appt.id),
    )
    monkeypatch.setattr(settings, "orch_task_timeout_seconds", 0.2)

    if mode == "timeout_blocks_unique":
        use_model(monkeypatch, scripted([
            Hang(5),
            tool_call("resolve_target", {}),
            result(status="ok"),
        ]))
        value, model = await invoke([
            tool_call("service_task", {
                "purpose": "cancel_target", "operation_id": "op1", "request": "Find shampoo service",
            }),
            tool_call("appointment_task", {
                "action": "resolve_cancel", "operation_id": "op1", "request": "Resolve cancellation target",
            }),
            outcome(f"Em đề xuất huỷ lịch {spoken} để chị xác nhận ạ.", cancel_mutation),
            outcome(f"Chị có lịch {spoken}, chị nói rõ dịch vụ muốn hủy giúp em nhé."),
        ], question="Hủy lịch gội hấp giúp chị")
        assert len(model.calls) == 4
        assert value["guard_rewrites"] == 1
        assert await test_db.proposals.count_documents({}) == 0
    elif mode == "retry_get_service_commits":
        use_model(monkeypatch, scripted([
            Hang(5),
            tool_call("get_service", {"service_id": "blk-60"}),
            result(status="ok"),
            tool_call("resolve_target", {"selected_service_id": "blk-60"}),
            result(status="ok"),
        ]))
        value, _ = await invoke([
            tool_call("service_task", {
                "purpose": "cancel_target", "operation_id": "op1", "request": "Find shampoo service",
            }),
            tool_call("service_task", {
                "purpose": "cancel_target", "operation_id": "op1", "request": "Find shampoo service",
            }),
            tool_call("appointment_task", {
                "action": "resolve_cancel", "operation_id": "op1", "request": "Resolve shampoo booking to cancel",
            }),
            outcome(f"Em đề xuất huỷ lịch {spoken} để chị xác nhận ạ.", cancel_mutation),
        ], question="Hủy lịch gội hấp giúp chị")
        assert value["booking_commit_result"]["status"] == "committed"
        prop = await test_db.proposals.find_one({"_id": ObjectId(value["booking_commit_result"]["proposal_id"])})
        assert prop is not None and prop["kind"] == "cancel" and prop["appointment_id"] == str(appt.id)
    else:
        use_model(monkeypatch, scripted([
            tool_call("resolve_target", {}),
            result(status="ok"),
        ]))
        value, _ = await invoke([
            tool_call("appointment_task", {
                "action": "resolve_cancel", "operation_id": "op1", "request": "Resolve cancellation target",
            }),
            outcome(f"Em đề xuất huỷ lịch {spoken} để chị xác nhận ạ.", cancel_mutation),
        ], question="Hủy lịch giúp chị")
        assert value["booking_commit_result"]["status"] == "committed"
        prop = await test_db.proposals.find_one({"_id": ObjectId(value["booking_commit_result"]["proposal_id"])})
        assert prop is not None and prop["kind"] == "cancel" and prop["appointment_id"] == str(appt.id)


def _active_held_15():
    from tests.salon.booking.test_lifecycle import active, request
    from tests.salon.subagents import moment

    day_iso = tomorrow_at(15).date().isoformat()
    held_15 = moment(tomorrow_at(15))
    return active({
        **request("book-15", 15),
        "service_ids": ["toc-goi-say"],
        "service_wanted": True,
        "day": {"iso": day_iso, "spoken": "ngày mai"},
        "held": held_15,
    }), day_iso, held_15


async def test_active_intent_add_service_keeps_held(run, test_db, monkeypatch):
    from bson import ObjectId

    from app.core.clock import to_local
    from tests.salon.subagents import seed_mock_catalogue

    _, invoke = run
    await seed_mock_catalogue(test_db)
    initial_intent, _, held_15 = _active_held_15()

    use_model(monkeypatch, scripted([
        tool_call("search_services", {"query": "sơn gel"}),
        result(status="ok"),
    ]))
    added, _ = await invoke([
        tool_call("service_task", {
            "purpose": "catalog", "operation_id": "op1", "request": "Look up gel polish",
        }),
        outcome(
            "Dạ em đã tạo đề xuất gội sấy và sơn gel lúc 3 giờ chiều mai để chị xác nhận ạ.",
            booking(
                transition="continue",
                kind="book",
                service_action="add",
                service_wanted=True,
                service_ids=["nail-son-gel"],
                time_action="keep",
            ),
        ),
    ], question="thêm sơn gel", state={"booking_intent": initial_intent})
    assert added["booking_commit_result"]["status"] == "committed"
    assert added["guard_rewrites"] == 0
    prop = await test_db.proposals.find_one({"_id": ObjectId(added["booking_commit_result"]["proposal_id"])})
    assert prop["service_ids"] == ["toc-goi-say", "nail-son-gel"]
    assert to_local(prop["start_at"]) == tomorrow_at(15)
    assert prop["recovery"]["request"]["held"] == held_15


async def test_active_intent_approx_change_clears_held_and_asks_time(run, test_db, monkeypatch):
    from tests.salon.subagents import seed_mock_catalogue

    _, invoke = run
    await seed_mock_catalogue(test_db)
    initial_intent, day_iso, _ = _active_held_15()

    use_model(monkeypatch, scripted([
        tool_call("parse_time", {
            "date_kind": "none", "hour": 4, "part_of_day": "chieu",
            "approximate": True, "purpose": "booking_slot",
        }),
        tool_call("find_free_slots", {"day": day_iso, "around": "16:00"}),
        result(status="need_info", question_fields=["time"],
               question_text="Customer gave approximate 4pm; ask for an exact free time."),
    ]))
    cleared, _ = await invoke([
        tool_call("appointment_task", {
            "action": "validate_book", "operation_id": "op1",
            "request": "Check around 4pm on the active booking day",
        }),
        outcome(
            "Dạ chị muốn đặt mấy giờ cụ thể quanh 4 giờ chiều mai ạ?",
            booking(
                transition="continue",
                kind="book",
                service_action="keep",
                service_wanted=True,
                time_action="clear",
                day=day_iso,
            ),
        ),
    ], question="đổi sang tầm 4 giờ", state={"booking_intent": initial_intent})
    assert cleared["booking_commit_result"]["status"] == "committed"
    assert cleared["guard_rewrites"] == 0
    assert cleared["booking_intent"]["held"] is None
    assert cleared["booking_intent"]["day"]["iso"] == day_iso
    assert cleared["booking_intent"]["asks"] == ["time"]
    assert cleared["booking_intent"]["service_ids"] == ["toc-goi-say"]
