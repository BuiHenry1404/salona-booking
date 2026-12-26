"""Release checks at the same native turn boundary used by the chat transport.

Spec v1.14: the Orchestrator ends a turn with a plain-text `AIMessage` (never
a structured outcome tool) and creates/queues a confirmation card only through
the direct `propose_book` / `propose_move` / `propose_cancel` tools. A typed
message is always refused while a card is pending (Composer Lock, §3.4) — only
a button (`ButtonReply` / `ResumeAction`) may decide it.
"""
import pytest
from bson import ObjectId
from langchain_core.messages import AIMessage, ToolMessage

from app.agents.salon import ResumeAction
from app.agents.salon.memory import store
from app.core.clock import to_local
from app.services.appointment import AppointmentService
from app.services.service_catalog import ServiceCatalogService
from scripts.smoke_native_booking import flow as smoke_flow
from scripts.smoke_native_booking import validate_database_name
from tests.fakes import tool_call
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


async def native(db, user, request, key, previous=None):
    """Drive one native turn, scoped to the previous turn's live card (if any)."""
    if previous is None:
        scope = {}
    elif previous["interrupt"] is None:
        scope = {"thread_id": previous["thread_id"]}
    else:
        scope = {"thread_id": previous["thread_id"], "interrupt_id": previous["interrupt"]["id"]}
    events = await turns.keyed(db, user, request, key, **scope)
    return turns.completed(events), {e.data["name"] for e in events if e.type == "tool_finished"}


async def book(salon, monkeypatch):
    """Đặt sơn gel 3 giờ chiều mai: creates a pending `propose_book` card."""
    db, user = salon
    before = await db.appointments.count_documents({})
    model = turns.orchestrator(monkeypatch, [
        tool_call("appointment_task", turns.BOOK_15),
        tool_call("propose_book", {"start_at": turns.ISO15, "service_ids": []}),
        AIMessage(f"Dạ em đã tạo đề xuất đặt lịch {turns.S15} để chị Lan xác nhận ạ."),
    ])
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
    assert {"hold_slot", "appointment_task", "propose_book"} <= names
    assert await db.appointments.count_documents({}) == before
    return done, model, sub


async def test_book_creates_a_pending_card_then_button_approves_it(salon, monkeypatch):
    db, user = salon
    first, model, sub = await book(salon, monkeypatch)

    done, names = await native(db, user, ResumeAction("approve"), "approve", first)

    assert done["interrupt"] is None and not names
    assert await db.appointments.count_documents({"status": "booked"}) == 1
    row = await db.salon_turns.find_one({"turn_id": done["turn_id"]})
    assert (row["kind"], row["ended_by"], row["answer_source"]) == ("button", "button", "code")
    assert row["decision"]["outcome"] == "approved"
    assert row["decision"]["proposal_id"] == first["proposal"]["id"]


async def test_button_reject_cancels_the_pending_card(salon, monkeypatch):
    db, user = salon
    first, model, sub = await book(salon, monkeypatch)

    done, names = await native(db, user, ResumeAction("reject"), "reject", first)

    assert done["interrupt"] is None and not names
    assert await db.appointments.count_documents({}) == 0
    proposal = await db.proposals.find_one({"_id": ObjectId(first["proposal"]["id"])})
    assert proposal["status"] == "rejected"


async def test_change_time_button_reopens_collecting_then_new_time_proposes_again(salon, monkeypatch):
    db, user = salon
    first, model, sub = await book(salon, monkeypatch)

    changed, names = await native(db, user, ResumeAction("change_time"), "change", first)

    assert changed["interrupt"] is None and not names
    assert await db.appointments.count_documents({}) == 0
    assert (await db.proposals.find_one({"_id": ObjectId(first["proposal"]["id"])}))["status"] == "superseded"

    model.replies.extend([
        tool_call("appointment_task", {"request": "Hold 4pm tomorrow.", "purpose": "book"}),
        tool_call("propose_book", {"start_at": turns.ISO16, "service_ids": []}),
        AIMessage(f"Dạ vâng, em tạo đề xuất đặt chỗ {turns.S16} để chị Lan bấm nút xác nhận ạ."),
    ])
    sub.replies.extend([
        tool_call("parse_time", {
            "date_kind": "none", "hour": 4, "part_of_day": "chieu", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": turns.ISO16}),
        result(status="ok"),
    ])

    retimed, names = await native(db, user, "4 giờ chiều đi em", "retime", changed)

    assert "propose_book" in names
    assert retimed["proposal"]["when_spoken"] == turns.S16 and retimed["interrupt"]


async def test_composer_lock_refuses_typed_message_then_button_confirms_card_one(salon, monkeypatch):
    db, user = salon
    first, _, _ = await book(salon, monkeypatch)
    model = turns.orchestrator(monkeypatch, [RuntimeError("orchestrator must not run while locked")])
    before_quota = await db.rate_limits.count_documents({"key": f"chat:user:{user.id}"})

    locked, names = await native(db, user, "em ơi mấy giờ đóng cửa", "locked", first)

    assert not names and model.calls == []
    assert "bấm một nút trên thẻ" in locked["answer"]
    assert locked["interrupt"] == first["interrupt"]
    assert locked["proposal"]["id"] == first["proposal"]["id"]
    row = await db.salon_turns.find_one({"turn_id": locked["turn_id"]})
    assert row["answer_source"] == "code"
    # Composer Lock refunds the quota hit: the locked typed message must not
    # cost the customer a chat-rate-limit slot.
    assert await db.rate_limits.count_documents({"key": f"chat:user:{user.id}"}) == before_quota

    done, _ = await native(db, user, ResumeAction("approve"), "approve-after-lock", locked)

    assert done["interrupt"] is None
    assert await db.appointments.count_documents({"status": "booked"}) == 1


@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_multi_card_queue_promotes_the_second_slot_only_after_decision(salon, monkeypatch, action):
    db, user = salon
    model, first = await turns.open_two_bookings(db, user, monkeypatch)
    assert await db.proposals.count_documents({"status": "pending"}) == 1

    second, _ = await native(db, user, ResumeAction(action), "first-decision", first)
    assert first["interrupt"]["id"] != second["interrupt"]["id"]
    assert second["proposal"]["id"] != first["proposal"]["id"] and second["proposal"]["when_spoken"] == turns.S16

    done, _ = await native(db, user, ResumeAction("approve"), "second-decision", second)

    assert done["interrupt"] is None
    assert sorted(await turns.booked_starts(db, user)) == [
        tomorrow_at(h) for h in ((15, 16) if action == "approve" else (16,))]


async def test_move_creates_a_pending_card_then_button_approves_it(salon, monkeypatch):
    db, user = salon
    appt = await turns.gel_at_10(db, user)
    move_text = f"Dạ vâng, em đã tạo đề xuất dời lịch sang {turns.S9} để chị Lan xác nhận ạ."
    turns.orchestrator(monkeypatch, [
        tool_call("appointment_task", {"request": "Move the 10am appointment to 9am tomorrow.", "purpose": "move"}),
        tool_call("propose_move", {"target_id": str(appt.id), "start_at": turns.ISO9, "service_ids": []}),
        AIMessage(move_text),
    ])
    turns.subagents(monkeypatch, [
        tool_call("resolve_target", {}),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 9, "part_of_day": "sang", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": turns.ISO9, "replaces_appointment_id": str(appt.id)}),
        result(status="ok"),
    ])

    gate, names = await native(db, user, "Dời lịch 10 giờ sáng mai sang 9 giờ sáng giúp chị", "move")
    assert gate["answer"] == move_text and gate["proposal"]["kind"] == "move"
    assert "propose_move" in names

    done, _ = await native(db, user, ResumeAction("approve"), "approve-move", gate)

    assert done["interrupt"] is None
    [moved] = await AppointmentService(db).upcoming_for(user)
    assert to_local(moved.start_at) == tomorrow_at(9)
    svc = await ServiceCatalogService(db).get_by_name("Sơn gel")
    assert svc is not None
    assert moved.service_ids == [str(svc.id)]


async def test_cancel_creates_a_pending_card_then_button_approves_it(salon, monkeypatch):
    db, user = salon
    appt = await turns.gel_at_10(db, user)
    turns.orchestrator(monkeypatch, [
        tool_call("appointment_task", {"request": "Cancel the 10am appointment tomorrow.", "purpose": "cancel"}),
        tool_call("propose_cancel", {"target_id": str(appt.id)}),
        AIMessage(turns.CANCEL_10_TEXT),
    ])
    turns.subagents(monkeypatch, [tool_call("resolve_target", {}), result(status="ok")])

    gate, names = await native(db, user, "Huỷ lịch sơn gel 10 giờ sáng mai giúp chị", "cancel")
    assert gate["answer"] == turns.CANCEL_10_TEXT and gate["proposal"]["kind"] == "cancel"
    assert "propose_cancel" in names

    done, _ = await native(db, user, ResumeAction("approve"), "approve-cancel", gate)

    assert done["interrupt"] is None
    assert await turns.booked_starts(db, user) == []


def _last_service_id(messages) -> str:
    for msg in reversed(messages):
        if isinstance(msg, ToolMessage) and msg.name == "service_task" and msg.artifact:
            for entry in msg.artifact.get("results", []):
                services = entry.get("result", {}).get("services") or []
                if services:
                    return services[0]["id"]
    raise AssertionError("service_task ToolMessage with service id not found")


async def test_smoke_rejects_customer_visible_booking_confirmation_before_approval_card(test_db, monkeypatch):
    """`has_proposed_booking`/text heuristics still catch a premature "already booked"
    reply even when the production checkpoint shows a correctly pending card."""
    from scripts import smoke_native_booking as smoke

    await default_hours(test_db)
    answer = "Dạ em đã đặt sơn gel cho chị lúc 3 giờ chiều mai ạ."
    turns.orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "Identify gel polish.", "purpose": "book"}),
        tool_call("appointment_task", turns.BOOK_15),
        lambda msgs: tool_call("propose_book", {"start_at": turns.ISO15, "service_ids": [_last_service_id(msgs)]}),
        AIMessage(f"Em đề xuất sơn gel {turns.S15}, chị đồng ý không ạ?"),
    ])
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
    with pytest.raises(RuntimeError, match="reported as booked"):
        await smoke_flow(test_db)


@pytest.mark.parametrize("missing_commit", [False, True])
async def test_smoke_flow_runs_the_production_turn_boundary_end_to_end(
    test_db, monkeypatch, restart_mongo_saver, missing_commit, capsys,
):
    """`scripts/smoke_native_booking.flow` drives real production turns (real
    graph, real `verify_reply`, real ledger) through book -> locked typed
    message (Composer Lock refusal, §3.4) -> button approve, then replays the
    approval. `missing_commit` exercises `has_proposed_booking`'s own guard
    when a `propose_book` commit checkpoint is unexpectedly absent.

    Note: the old parametrization also covered a model that falsely claimed
    the booking was already confirmed ("rewrite"/"fallback" variants exercising
    the `claims_completed` verifier retry and `card_fallback_reply`), and a
    side-inquiry turn that "renewed the gate" while a card was pending. Both
    are obsolete: Composer Lock (Task 7) now refuses EVERY typed message while
    a card is pending, so no typed turn ever reaches the model (or the
    verifier/fallback machinery) in that state. The `claims_completed` retry
    is covered directly and more precisely at the graph level by
    `tests/salon/orchestrator/test_verify.py` and
    `tests/salon/orchestrator/test_graph.py` (Task 6), so it is not duplicated
    here — this file only drives the smoke script's own happy path, its
    Composer Lock refusal, and its `has_proposed_booking` guard.
    """
    from langgraph.store.mongodb import MongoDBStore

    store.set_store(MongoDBStore(test_db[store.MEMORY_COLLECTION].delegate))
    proposed = f"Em đề xuất sơn gel {turns.S15}, chị đồng ý không ạ?"
    model = turns.orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "Identify gel polish.", "purpose": "book"}),
        tool_call("appointment_task", turns.BOOK_15),
        lambda msgs: tool_call("propose_book", {"start_at": turns.ISO15, "service_ids": [_last_service_id(msgs)]}),
        AIMessage(proposed),
    ])
    turns.subagents(monkeypatch, [
        tool_call("search_services", {"query": "sơn gel"}), result(status="ok"),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 3, "part_of_day": "chieu", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": turns.ISO15}), result(status="ok"),
    ])

    if missing_commit:
        # Keep the actual turn, but hide the checkpoint that recorded the
        # committed `propose_book` receipt for the original booking turn.
        saver = turns.checkpoint.get_checkpointer()
        history = saver.alist

        async def without_commit(*args, **kwargs):
            async for item in history(*args, **kwargs):
                state = item.checkpoint["channel_values"]
                if not state.get("proposal_interrupt_payload"):
                    yield item

        monkeypatch.setattr(saver, "alist", without_commit)
        with pytest.raises(RuntimeError, match="propose_book receipt"):
            await smoke_flow(test_db)
        return

    await smoke_flow(test_db)

    assert await test_db.checkpoints.count_documents({}) > 0
    booking = await test_db.salon_turns.find_one({"client_message_id": "book"})
    assert booking["complete"]["answer"] == proposed
    assert "book=llm/answer inquiry=code/answer approve=code/button" in capsys.readouterr().out
    assert len(model.calls) == 4


async def test_long_service_golden_preserves_adjacent_hour(test_db, monkeypatch):
    from evals.runner import run_scenario
    from evals.scenarios import load_scenarios

    db = test_db
    scenario = next(item for item in load_scenarios() if item.id == "long-service-overlaps-taken")
    at = tomorrow_at(13)
    turns.orchestrator(monkeypatch, [
        tool_call("service_task", turns.DYE), tool_call("appointment_task", {"request": "HOLD exact requested slot", "purpose": "book"}),
        lambda msgs: tool_call("propose_book", {"start_at": at.isoformat(), "service_ids": [_last_service_id(msgs)]}),
        AIMessage(f"Em đề xuất nhuộm tóc {turns.moment(at)['spoken']}, chị đồng ý không ạ?"),
    ])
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
