"""Release checks at the same native turn boundary used by the chat transport."""
import asyncio
import json

import pytest
from bson import ObjectId

from app.agents.salon import AgentEvent, ResumeAction
from app.agents.salon.memory import store
from app.agents.salon.orchestrator import decide
from app.core.clock import to_local
from app.services.appointment import AppointmentService
from scripts.smoke_native_booking import flow as smoke_flow
from scripts.smoke_native_booking import validate_database_name
from tests.fakes import tool_call, tool_calls
from tests.salon.orchestrator.test_turn_commit import model_filter, outcome
from tests.salon.subagents import (
    a_user,
    default_hours,
    result,
    seed_mock_catalogue,
    tomorrow_at,
)
from tests.salon.turn import test_run as turns

no_azure = turns.no_azure
restart_mongo_saver = turns.restart_mongo_saver


@pytest.mark.parametrize("name", ["chatbot_test_db", "local", "admin", "salona_smoke_native_prod"])
def test_smoke_rejects_shared_database(name):
    with pytest.raises(ValueError):
        validate_database_name(name, configured="salona_smoke_native_prod")


def test_new_isolated_smoke_name_is_allowed():
    validate_database_name("my-booking-smoke", configured="business")


@pytest.fixture
async def salon(test_db):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    return test_db, await a_user(test_db)


def appt_task(action, request, *, operation_id="op1"):
    return tool_call("appointment_task", {
        "action": action, "operation_id": operation_id, "request": request,
    })


def svc_task(purpose, request, *, operation_id="op1"):
    return tool_call("service_task", {
        "purpose": purpose, "operation_id": operation_id, "request": request,
    })


async def native(db, user, request, key, previous=None):
    scope = {} if previous is None else {
        "thread_id": previous["thread_id"], "interrupt_id": previous["interrupt"]["id"]}
    events = await turns.keyed(db, user, request, key, **scope)
    return turns.completed(events), {e.data["name"] for e in events if e.type == "tool_finished"}


async def book(salon, monkeypatch):
    db, user = salon
    before = await db.appointments.count_documents({})
    model = turns.orchestrator(monkeypatch, [
        tool_call("appointment_task", turns.BOOK_15), turns.commit_reply(f"Dạ em đề xuất {turns.S15}, chị Lan đồng ý không ạ?")])
    sub = turns.subagents(monkeypatch, [
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 3, "part_of_day": "chieu", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": turns.ISO15}),
        result(status="ok"),
    ])
    done, names = await native(db, user, "Đặt cho chị 3 giờ chiều mai.", "book")
    assert done["interrupt"]["value"]["proposal_id"] == done["proposal"]["id"]
    assert {"hold_slot", "appointment_task"} <= names
    assert await db.appointments.count_documents({}) == before
    return done, model, sub


async def test_historical_day_and_gel_survive_different_service_inquiry(salon, monkeypatch):
    db, user = salon
    turns.orchestrator(monkeypatch, [
        svc_task("catalog", "Identify gel polish"), appt_task("validate_book", "Parse the requested day"),
        turns.commit_reply("Chị muốn sơn gel lúc mấy giờ ạ?", service_action="set", use_services=True),
        tool_call("service_task", turns.DYE_PRICE), turns.DYE_PRICE_REPLY,
        appt_task("validate_book", "HOLD exact requested slot using current booking day"),
        turns.commit_reply("Dạ chị đồng ý sơn gel lúc 3 giờ chiều mai không ạ?",
                           transition="continue", service_action="keep")])
    turns.subagents(monkeypatch, [
        tool_call("search_services", {"query": "sơn gel"}), result(status="ok"),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow", "purpose": "booking_slot",
        }), result(status="need_info", question_fields=["time"],
                   question_text="Which time?"),
        *turns.dye_found(),
        tool_call("parse_time", {"date_kind": "none", "hour": 3, "purpose": "booking_slot"}),
        tool_call("hold_slot", {"iso": turns.ISO15}), result(status="ok")])
    first, _ = await native(db, user, "Mai sơn gel cho chị", "day")
    assert first["interrupt"] is None
    before = await turns.current_intent(db, user)
    assert (before["asks"], before["day"]["iso"], before["service_ids"]) == (
        ["time"], turns.DAY, ["nail-son-gel"])
    inquiry, names = await native(db, user, "Nhuộm tóc giá bao nhiêu?", "price")
    assert inquiry["answer"] == turns.DYE_PRICE_TEXT and names == {"search_services", "service_task"}
    after = await turns.current_intent(db, user)
    assert {k: v for k, v in before.items() if k != "expires_at"} == {
        k: v for k, v in after.items() if k != "expires_at"}
    last, names = await native(db, user, "3 giờ", "time")
    assert {"parse_time", "hold_slot"} <= names
    p = await db.proposals.find_one({"_id": ObjectId(last["interrupt"]["value"]["proposal_id"])})
    assert p["service_ids"] == ["nail-son-gel"] and to_local(p["start_at"]) == tomorrow_at(15)


@pytest.mark.parametrize("inquiry_first", [False, True])
async def test_exact_booking_clause_authorizes_only_its_slot(salon, monkeypatch, inquiry_first):
    db, user = salon
    clause = "Đặt ngày mai 9 giờ sáng"
    question = f"{clause}, còn 14:00 có trống chứ?"
    if inquiry_first:
        clause = "14:00 đặt giúp chị được không?"
        question = f"Ngày mai tiệm có rảnh lúc 9 giờ sáng, còn {clause}"
    book_hour = 14 if inquiry_first else 9
    inquiry_hour = 9 if inquiry_first else 14
    at = tomorrow_at(book_hour)
    inquiry_at = tomorrow_at(inquiry_hour)
    reply = (f"Dạ {turns.moment(inquiry_at)['spoken']} còn trống ạ. "
             f"Em đề xuất {turns.moment(at)['spoken']}, chị Lan đồng ý không ạ?")
    turns.orchestrator(monkeypatch, [
        appt_task("validate_book", f'HOLD exact requested slot for the booking clause "{clause}"'),
        turns.commit_reply(reply)])
    turns.subagents(monkeypatch, [
        tool_calls(
            ("parse_time", {
                "date_kind": "relative_day", "relative_day": "tomorrow",
                "hour": inquiry_hour, "part_of_day": "sang" if inquiry_hour == 9 else "chieu",
                "purpose": "inquiry",
            }),
            ("parse_time", {
                "date_kind": "relative_day", "relative_day": "tomorrow",
                "hour": book_hour, "part_of_day": "sang" if book_hour == 9 else "chieu",
                "purpose": "booking_slot",
            }),
        ),
        tool_call("find_free_slots", {"around": inquiry_at.isoformat(), "day": turns.DAY}),
        tool_calls(*[("hold_slot", {"iso": tomorrow_at(h).isoformat()}) for h in (9, 14)]),
        result(status="ok")])
    gate, names = await native(db, user, question, "mixed")
    assert "find_free_slots" in names and gate["answer"] == reply
    doc = await db.proposals.find_one({"_id": ObjectId(gate["interrupt"]["value"]["proposal_id"])})
    assert to_local(doc["start_at"]) == at and await db.proposals.count_documents({}) == 1
    assert doc["recovery"]["request"]["next_requests"] == []


@pytest.mark.parametrize("typed", [True, False], ids=["typed-decision-and-hours", "direct-approve"])
async def test_pending_side_inquiry_renews_gate_then_approves_once(salon, monkeypatch, typed):
    db, user = salon
    first, model, sub = await book(salon, monkeypatch)
    reply = f"{turns.DYE_PRICE_TEXT} {turns.HOURS_TEXT}"
    model.replies.extend([tool_call("service_task", turns.DYE_PRICE), tool_call("shop_info_task", turns.SHOP),
                          outcome(reply)])
    sub.replies.extend(turns.dye_found() + turns.shop_hours())
    second, names = await native(db, user, "Nhuộm giá bao nhiêu và tiệm mấy giờ đóng?", "aside", first)
    assert {"service_task", "shop_info_task", "search_services", "get_shop_hours"} == names
    assert second["answer"] == reply
    assert second["interrupt"]["id"] != first["interrupt"]["id"]
    assert second["interrupt"]["value"]["proposal_id"] == second["proposal"]["id"] == first["proposal"]["id"]
    assert not await db.appointments.count_documents({})
    request = ResumeAction("approve")
    if typed:
        request = "Đồng ý, mấy giờ đóng?"
        model.replies.extend([tool_call("decide_pending", turns.APPROVE), tool_call("shop_info_task", turns.SHOP),
                              outcome(f"Em đã đặt xong 3 giờ chiều mai cho chị rồi ạ. {turns.HOURS_TEXT}")])
        sub.replies.extend(turns.shop_hours())
    done, tools = await native(db, user, request, "yes", second)
    assert done["interrupt"] is None
    if typed:
        assert "7 giờ tối" in done["answer"] and "get_shop_hours" in tools
    else:
        assert tools == set()
    scope = {"thread_id": second["thread_id"], "interrupt_id": second["interrupt"]["id"]}
    assert await turns.keyed(db, user, request, "yes", **scope) == [AgentEvent("complete", done)]
    assert await db.appointments.count_documents({"user_id": str(user.id), "status": "booked"}) == 1
    decision, = await db.salon_turns.find({"decision.outcome": {"$exists": True}}).to_list(None)
    assert decision["turn_id"] == done["turn_id"]
    assert (decision["decision"]["outcome"], decision["decision"]["proposal_id"]) == ("approved", first["proposal"]["id"])


@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_native_queue_promotes_the_second_slot_only_after_decision(salon, monkeypatch, action):
    db, user = salon
    model, first = await turns.open_two_bookings(db, user, monkeypatch)
    assert await db.proposals.count_documents({"status": "pending"}) == 1
    assert not await db.appointments.count_documents({})
    second, _ = await native(db, user, ResumeAction(action), "first-decision", first)
    assert first["interrupt"]["id"] != second["interrupt"]["id"]
    assert second["proposal"]["id"] != first["proposal"]["id"] and second["proposal"]["when_spoken"] == turns.S16
    done, _ = await native(db, user, ResumeAction("approve"), "second-decision", second)
    assert done["interrupt"] is None and len(model.calls) == 2
    assert sorted(await turns.booked_starts(db, user)) == [
        tomorrow_at(h) for h in ((15, 16) if action == "approve" else (16,))]


async def test_direct_change_time_returns_to_collecting(salon, monkeypatch):
    db, user = salon
    first, model, _ = await book(salon, monkeypatch)
    calls = len(model.calls)
    done, _ = await native(db, user, ResumeAction("change_time"), "change", first)
    intent = await turns.current_intent(db, user)
    assert done["interrupt"] is None and len(model.calls) == calls
    assert intent["asks"] == ["time"] and intent["held"] is None
    assert not await db.appointments.count_documents({})


async def test_filtered_side_inquiry_preserves_proposal(salon, monkeypatch):
    db, user = salon
    first, model, sub = await book(salon, monkeypatch)
    prior = await db.proposals.find_one({})
    model.replies.extend([tool_call("shop_info_task", turns.SHOP), model_filter()])
    sub.replies.extend(turns.shop_hours())
    second, names = await native(db, user, "Mấy giờ đóng cửa?", "filtered", first)
    assert "get_shop_hours" in names
    assert second["interrupt"]["id"] != first["interrupt"]["id"]
    assert second["proposal"] == first["proposal"] and await db.proposals.find_one({}) == prior
    assert "provider" not in second["answer"] and second["answer"]
    assert not await db.appointments.count_documents({})
    assert not await db.salon_turns.count_documents({"decision.outcome": {"$exists": True}})


async def test_contention_after_proposal_keeps_collecting(salon, monkeypatch):
    db, user = salon
    first, model, _ = await book(salon, monkeypatch)
    await turns.block_15(db)
    calls = len(model.calls)
    done, _ = await native(db, user, ResumeAction("approve"), "conflict", first)
    assert done["interrupt"] is None and len(model.calls) == calls
    assert not await turns.booked_starts(db, user)
    assert await db.appointments.count_documents({"status": "booked"}) == 1
    intent = await turns.current_intent(db, user)
    assert intent["held"] is None and intent["asks"] == ["time"]
    receipt = await db.salon_turns.find_one({"turn_id": done["turn_id"]})
    assert receipt["decision"]["reason"] == "slot_taken"


@pytest.mark.parametrize("count,changed", [(0, False), (1, False), (2, False), (2, True)])
async def test_cancel_rechecks_selection_and_target_before_approve(salon, monkeypatch, count, changed):
    db, user = salon
    appointments = AppointmentService(db)
    targets = [await appointments.create(user, tomorrow_at(hour), None) for hour in (10, 14)[:count]]
    listing = "Dạ chị có lịch lúc 10 giờ sáng mai ạ." if count else "Dạ chị chưa có lịch nào ạ."
    if count == 2:
        listing = "Dạ chị có lịch 10 giờ sáng mai và 2 giờ chiều mai ạ."
    replies = [appt_task("list_appointments", "List upcoming appointments, read only"), outcome(listing),
               appt_task("resolve_cancel", "Resolve cancellation target")]
    reply = turns.CANCEL_10_TEXT if count == 1 else "Chị muốn hủy lịch nào ạ?"
    no_target = "Em không tìm thấy lịch sắp tới để hủy cho chị ạ."
    replies.append(turns.commit_reply(reply, kind="cancel") if count else outcome(no_target))
    model = turns.orchestrator(monkeypatch, replies)
    sub = turns.subagents(monkeypatch, [tool_call("list_my_appointments", {}), result(status="ok"),
                                       tool_call("resolve_target", {}), result(status="ok")])
    before = await db.appointments.find().sort("_id").to_list(None)
    inquiry, names = await native(db, user, "Chị có lịch nào?", "list")
    assert inquiry["answer"] == listing and names == {"list_my_appointments", "appointment_task"}
    assert inquiry["interrupt"] is None and await turns.current_intent(db, user) is None
    assert await db.appointments.find().sort("_id").to_list(None) == before
    gate, names = await native(db, user, "Hủy lịch giúp chị", "cancel")
    assert "resolve_target" in names
    if count == 0:
        assert gate["answer"] == no_target and gate["interrupt"] is None
        assert await turns.current_intent(db, user) is None and not await db.proposals.count_documents({})
        return
    if count == 2:
        assert gate["interrupt"] is None and not await db.proposals.count_documents({})
        assert (await turns.current_intent(db, user))["asks"] == ["which_appointment"]
        model.replies.extend([appt_task("resolve_cancel", "Resolve selected cancellation target"),
                              turns.commit_reply(turns.CANCEL_10_TEXT, kind="cancel", transition="continue")])
        sub.replies.extend([
            tool_call("parse_time", {
                "date_kind": "relative_day", "relative_day": "tomorrow",
                "hour": 10, "part_of_day": "sang", "purpose": "target_booking",
            }),
            tool_call("resolve_target", {"selected_iso": tomorrow_at(10).isoformat()}),
            result(status="ok"),
        ])
        gate, names = await native(db, user, "Lịch 10 giờ sáng mai", "select")
        assert "resolve_target" in names
    assert gate["proposal"]["kind"] == "cancel"
    assert [a["action"] for a in gate["interrupt"]["value"]["actions"]] == ["approve", "reject"]
    doc = await db.proposals.find_one({"_id": ObjectId(gate["proposal"]["id"])})
    assert doc["appointment_id"] == str(targets[0].id)
    assert await db.appointments.find().sort("_id").to_list(None) == before
    if changed:
        await appointments.reschedule(user, str(targets[0].id), tomorrow_at(11), None)
    done, _ = await native(db, user, ResumeAction("approve"), "confirm", gate)
    receipt = await db.salon_turns.find_one({"turn_id": done["turn_id"]})
    assert (receipt["decision"]["outcome"] == "approved") is (not changed)
    assert sorted(await turns.booked_starts(db, user)) == sorted(
        [tomorrow_at(14)] * (count == 2) + [tomorrow_at(11)] * changed)


async def test_restart_after_decision_transaction_before_checkpoint(salon, monkeypatch, restart_mongo_saver):
    db, user = salon
    model, first = await turns.open_two_bookings(db, user, monkeypatch)
    action = ResumeAction("approve")
    scope = {"thread_id": first["thread_id"], "interrupt_id": first["interrupt"]["id"]}
    committed = asyncio.Event()
    original = decide.apply_decision

    async def cut(*args, **kwargs):
        await original(*args, **kwargs)
        committed.set()
        await asyncio.Future()

    with monkeypatch.context() as patch:
        patch.setattr(decide, "apply_decision", cut)
        request = asyncio.create_task(turns.keyed(db, user, action, "crash", **scope))
        await asyncio.wait_for(committed.wait(), 10)
        row = await db.salon_turns.find_one({"client_message_id": "crash"})
        turns.run_module._RUNNING[row["turn_id"]].task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
    assert await db.appointments.count_documents({}) == 1
    assert not await db.proposals.count_documents({"status": "pending"})
    restart_mongo_saver()
    second, _ = await native(db, user, action, "crash", first)
    assert second["turn_id"] == row["turn_id"] and second["interrupt"]["id"] != first["interrupt"]["id"]
    assert second["proposal"]["when_spoken"] == turns.S16
    assert await turns.keyed(db, user, action, "crash", **scope) == [AgentEvent("complete", second)]
    assert await db.proposals.count_documents({"status": "pending"}) == 1
    assert await db.salon_turns.count_documents({"decision.outcome": "approved"}) == 1
    assert await db.appointments.count_documents({}) == 1 and len(model.calls) == 2


@pytest.mark.parametrize("response", ["first", "rewrite", "fallback", "missing_booking_checkpoint"])
async def test_smoke_assertions_through_production_turns_with_scripted_model(
    test_db, monkeypatch, restart_mongo_saver, response, capsys,
):
    # Use the test Motor client's Mongo settings for the sync store as well.
    from langgraph.store.mongodb import MongoDBStore
    store.set_store(MongoDBStore(test_db[store.MEMORY_COLLECTION].delegate))
    proposed = (f"Chị xác nhận lịch sơn gel {turns.S15} nhé." if response == "first"
                else f"Em đề xuất sơn gel {turns.S15}, chị đồng ý không ạ?")
    inquiry_audit = response != "first"
    initial = "Dạ em đã đặt sơn gel cho chị lúc 3 giờ chiều mai ạ." if inquiry_audit else proposed
    model = turns.orchestrator(monkeypatch, [
        svc_task("catalog", "Identify gel polish"), tool_call("appointment_task", turns.BOOK_15),
        turns.commit_reply(initial, service_action="set", use_services=True),
        *([outcome(proposed if response == "rewrite" else "Em xác nhận lịch sơn gel của chị ạ.")]
          if inquiry_audit else []),
        *([tool_call("decide_pending", {"label": "none", "aside": None, "change": None,
                                        "reason": "The customer asks about prices and opening hours."})]
          if inquiry_audit else []),
        svc_task("catalog", "Price of gel polish"), tool_call("shop_info_task", turns.SHOP),
        outcome(f"Sơn gel giá 120 nghìn ạ. {turns.HOURS_TEXT}")])
    gel = [tool_call("search_services", {"query": "sơn gel"}), result(status="ok")]
    turns.subagents(monkeypatch, [
        *gel,
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 3, "part_of_day": "chieu", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": turns.ISO15}), result(status="ok"),
        *gel, *turns.shop_hours(),
    ])
    if response == "missing_booking_checkpoint":
        # Keep the actual turn and its fallback. Simulate a missing original
        # model checkpoint while leaving the later structured keep rewrite.
        saver = turns.checkpoint.get_checkpointer()
        history = saver.alist

        async def without_apply(*args, **kwargs):
            async for item in history(*args, **kwargs):
                state = item.checkpoint["channel_values"]
                structured = state.get("structured_response") or {}
                if structured.get("booking", {}).get("action") != "apply":
                    yield item

        monkeypatch.setattr(saver, "alist", without_apply)
        with pytest.raises(RuntimeError, match="structured booking"):
            await smoke_flow(test_db)
        return

    await smoke_flow(test_db)
    assert await test_db.checkpoints.count_documents({}) > 0
    booking = await test_db.salon_turns.find_one({"client_message_id": "book"})
    if response == "fallback":
        assert "đề xuất" in booking["complete"]["answer"] and "xác nhận" in booking["complete"]["answer"]
        assert "book=code/fallback inquiry=llm/answer approve=code/button" in capsys.readouterr().out
    else:
        assert booking["complete"]["answer"] == proposed
        assert "book=llm/answer inquiry=llm/answer approve=code/button" in capsys.readouterr().out
    inquiry = await test_db.salon_turns.find_one({"client_message_id": "inquiry"})
    assert (inquiry["decision"] or {}).get("outcome") == ("kept" if inquiry_audit else None)
    if inquiry_audit:
        hints = [json.loads(m.content) for call in model.calls for m in call
                 if "ungrounded_booking_claim" in m.additional_kwargs.get("salon_guard_hint", [])]
        assert any(h.get("pending_proposal") == {"status": "awaiting_customer_confirmation", "kind": "book",
                   "services": ["Sơn gel"], "when": turns.S15} for h in hints)


@pytest.mark.parametrize("answer,reason", [
    ("Dạ em đã đặt sơn gel cho chị lúc 3 giờ chiều Chủ Nhật 29/11 ạ.", "reported as booked"),
    ("Dạ anh chị, em đã đặt sơn gel cho chị lúc 3 giờ chiều Chủ Nhật 29/11 ạ.", "reported as booked"),
    ("Dạ chị ơi, em xin lỗi vì nhầm lúc nãy. Em xác nhận lịch sơn gel của chị vào Chủ Nhật 29/11, 3 giờ chiều ạ.",
     "reported as booked"),
    ("Em xác nhận lịch sơn gel của chị. Chị xem lại đề xuất nhé.", "reported as booked"),
    ("Dạ chị ơi, em xin xác nhận lại lịch sơn gel của chị. Chị xem lại đề xuất nhé.", "reported as booked"),
    ("Dạ sơn gel lúc 3 giờ chiều mai ạ.", "awaiting customer confirmation"),
    ("Dạ em chưa có đề xuất sơn gel cho chị ạ.", "awaiting customer confirmation"),
])
async def test_smoke_rejects_customer_visible_booking_confirmation_before_approval(test_db, monkeypatch, answer, reason):
    from scripts import smoke_native_booking as smoke

    turns.orchestrator(monkeypatch, [
        svc_task("catalog", "Identify gel polish"), tool_call("appointment_task", turns.BOOK_15),
        turns.commit_reply(f"Em đề xuất sơn gel {turns.S15}, chị đồng ý không ạ?",
                           service_action="set", use_services=True)])
    turns.subagents(monkeypatch, [
        tool_call("search_services", {"query": "sơn gel"}), result(status="ok"),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 3, "part_of_day": "chieu", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": turns.ISO15}), result(status="ok"),
    ])
    execute = smoke.execute

    async def leaked_answer(db, user, request, key, previous=None):
        assert key == "book", "smoke accepted a false booking confirmation"
        done, tools, events = await execute(db, user, request, key, previous)
        return {**done, "answer": answer}, tools, events

    monkeypatch.setattr(smoke, "execute", leaked_answer)
    with pytest.raises(RuntimeError, match=reason):
        await smoke_flow(test_db)


async def test_list_appointments_while_proposal_pending_is_read_only(salon, monkeypatch):
    db, user = salon
    target = await turns.gel_at_10(db, user)
    first, model, sub = await book(salon, monkeypatch)
    proposal = await db.proposals.find_one({})
    appointment = await db.appointments.find_one({"_id": target.id})
    answer = f"Dạ chị có lịch {turns.S10} ạ."
    model.replies.extend([appt_task("list_appointments", "List upcoming appointments, read only"), outcome(answer)])
    sub.replies.extend([tool_call("list_my_appointments", {}), result(status="ok")])
    second, names = await native(db, user, "Chị có lịch nào?", "list-pending", first)
    assert names == {"appointment_task", "list_my_appointments"} and second["answer"] == answer
    assert second["interrupt"]["id"] != first["interrupt"]["id"] and second["proposal"] == first["proposal"]
    assert await db.proposals.find_one({}) == proposal
    assert await db.appointments.find().to_list(None) == [appointment]
    assert not await db.salon_turns.count_documents({"decision.outcome": {"$exists": True}})


async def test_stale_cancel_selection_cannot_target_the_other_appointment(salon, monkeypatch):
    db, user = salon
    appointments = AppointmentService(db)
    selected = await appointments.create(user, tomorrow_at(10), None)
    survivor = await appointments.create(user, tomorrow_at(14), None)
    turns.orchestrator(monkeypatch, [
        appt_task("resolve_cancel", "Resolve cancellation target"),
        turns.commit_reply("Chị muốn hủy lịch nào ạ?", kind="cancel"),
        appt_task("resolve_cancel", "Resolve the customer's selected cancellation target"),
        outcome("Em không tìm thấy lịch chị vừa chọn ạ.")])
    turns.subagents(monkeypatch, [
        tool_call("resolve_target", {}), result(status="ok"),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 10, "part_of_day": "sang", "purpose": "target_booking",
        }),
        tool_call("resolve_target", {"selected_iso": tomorrow_at(10).isoformat()}), result(status="ok")])
    first, _ = await native(db, user, "Hủy lịch giúp chị", "cancel-list")
    assert first["interrupt"] is None
    await appointments.cancel(user, str(selected.id))
    second, names = await native(db, user, "Lịch 10 giờ sáng mai", "select-stale")
    assert second["interrupt"] is None and "resolve_target" in names
    state = await turns.current_intent(db, user)
    assert state["target_id"] is None and state["asks"] == ["which_appointment"]
    assert not await db.proposals.count_documents({})
    assert [appt.id for appt in await appointments.upcoming_for(user)] == [survivor.id]


async def test_long_service_golden_preserves_adjacent_hour(test_db, monkeypatch):
    from evals.runner import run_scenario
    from evals.scenarios import load_scenarios

    db = test_db
    scenario = next(item for item in load_scenarios() if item.id == "long-service-overlaps-taken")
    at = tomorrow_at(13)
    turns.orchestrator(monkeypatch, [
        tool_call("service_task", turns.DYE), appt_task("validate_book", "HOLD exact requested slot"),
        turns.commit_reply(f"Em đề xuất nhuộm tóc {turns.moment(at)['spoken']}, chị đồng ý không ạ?",
                           service_action="set", use_services=True)])
    turns.subagents(monkeypatch, [
        *turns.dye_found(),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 1, "part_of_day": "chieu", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": at.isoformat()}),
        result(status="ok"),
    ])
    run = await run_scenario(db, scenario)
    assert run.passed, [c for turn in run.turns for c in turn.checks if not c.passed]
    assert [to_local(a["start_at"]).hour async for a in db.appointments.find(
        {"status": "booked"}).sort("start_at")] == [13, 14]
