"""Runner với lượt chat GIẢ — không gọi model. Lượt giả ghi thẳng vào Mongo
những gì `run_turn` thật sẽ để lại (đề xuất, lịch, ledger)."""
from datetime import datetime, timedelta

import pytest
from bson import ObjectId

from app.agents.salon.shared.ledger import LEDGER_COLLECTION
from app.agents.salon.turn.events import AgentEvent
from app.agents.salon.turn.run import ResumeAction
from app.core.clock import TZ, now_utc, to_local
from evals.runner import reset_db, run_scenario
from evals.scenarios import Scenario

# Ngày THẬT: lịch chặn được tạo qua AppointmentService, giờ quá khứ bị từ chối.
TODAY = to_local(now_utc()).date()
TOMORROW_4PM = datetime.combine(TODAY + timedelta(days=1), datetime.min.time(), tzinfo=TZ).replace(hour=16)


def _scenario(turns, blocked=None):
    return Scenario.model_validate({
        "id": "fake", "title": "t", "source": "s",
        "customer": {"full_name": "Nguyễn Thị Lan"},
        "blocked": blocked or [], "turns": turns})


async def fake_turn(db, user, question, **scope):
    user_id = str(user.id)
    yield AgentEvent("turn_started")
    payload = None
    if isinstance(question, ResumeAction):
        proposal = await db["proposals"].find_one(
            {"_id": ObjectId(scope["interrupt_id"]), "user_id": user_id, "thread_id": "eval"})
        if question.action == "approve":
            await db["appointments"].insert_one({
                "user_id": user_id, "start_at": proposal["start_at"], "duration_minutes": 45,
                "status": "booked", "slot_keys": [], "created_at": now_utc()})
        answer, source = "Dạ em ghi nhận rồi ạ.", "code"
    else:
        yield AgentEvent("tool_started", {"name": "appointment_task"})
        service = await db["services"].find_one({"name": "Sơn gel"})
        inserted = await db["proposals"].insert_one({
            "user_id": user_id, "thread_id": "eval", "kind": "book", "start_at": TOMORROW_4PM,
            "service_ids": [str(service["_id"])], "status": "pending",   # mã danh mục, như thật
            "created_at": now_utc(), "expires_at": now_utc() + timedelta(minutes=10)})
        payload = {"id": str(inserted.inserted_id)}
        answer, source = "Dạ em đề xuất sơn gel 4 giờ chiều mai, anh chị đồng ý không ạ?", "llm"
    await db[LEDGER_COLLECTION].insert_one(
        {"user_id": user_id, "thread_id": "eval", "turn_id": scope["client_message_id"], "asked_at": now_utc(), "answer_source": source})
    yield AgentEvent("complete", {"answer": answer, "proposal": payload, "interrupt": payload,
                                  "thread_id": "eval", "turn_id": scope["client_message_id"]})


async def test_run_scenario_records_turns_and_passes(test_db):
    scenario = _scenario(
        turns=[
            {"say": "đặt sơn gel 4 giờ chiều mai", "expect": {
                "proposal": {"day": {"offset": 1}, "time": "16:00", "services": ["Sơn gel"]},
                "asks": True}},
            {"press": "yes", "expect": {"booked": {"day": {"offset": 1}, "time": "16:00"}}},
        ],
        blocked=[{"day": {"offset": 1}, "time": "10:00"}],
    )
    run = await run_scenario(test_db, scenario, turn_fn=fake_turn, today=TODAY)
    failed = [(t.record.action, c) for t in run.turns for c in t.checks if not c.passed]
    assert run.passed, failed
    first, second = run.turns
    assert first.record.tools == ["appointment_task"] and first.record.source == "llm"
    assert second.record.action == "[nút yes]" and second.record.source == "code"
    output = run.to_output()
    assert output["passed"] and output["today"] == TODAY.isoformat()
    # Lịch chặn thuộc khách khác: không lẫn vào lịch của khách kịch bản.
    assert await test_db["appointments"].count_documents({}) == 2


async def test_unmet_expectation_fails_and_db_is_reset_between_runs(test_db):
    scenario = _scenario(turns=[{"say": "x", "expect": {"no_proposal": True}}])
    first = await run_scenario(test_db, scenario, turn_fn=fake_turn, today=TODAY)
    assert not first.passed
    again = await run_scenario(test_db, scenario, turn_fn=fake_turn, today=TODAY)
    assert await test_db["proposals"].count_documents({}) == 1   # DB dọn trước mỗi lần
    assert len(again.turns[0].record.proposals_created) == 1


async def test_button_without_pending_proposal_is_an_error_not_a_crash(test_db):
    scenario = _scenario(turns=[{"press": "yes"}])
    run = await run_scenario(test_db, scenario, turn_fn=fake_turn, today=TODAY)
    assert not run.passed
    assert "không có đề xuất chờ" in run.turns[0].record.error


async def test_turn_exception_is_recorded(test_db):
    async def broken(db, user, question, **scope):
        raise RuntimeError("azure down")
        yield  # pragma: no cover

    run = await run_scenario(test_db, _scenario(turns=[{"say": "x"}]), turn_fn=broken, today=TODAY)
    assert "azure down" in run.turns[0].record.error
    assert not run.passed


# Ngày nghỉ của test: không trùng ngày mai (lịch sẵn đặt ngày mai).
CLOSED = (TODAY.weekday() + 3) % 7


async def test_prepare_builds_own_appointments_closed_days_and_reads_state(test_db):
    async def quiet(db, user, question, **scope):
        yield AgentEvent("complete", {"answer": "Dạ chào anh chị ạ.", "proposal": None,
                                     "thread_id": "eval", "turn_id": scope["client_message_id"]})

    scenario = Scenario.model_validate({
        "id": "own", "title": "t", "source": "s", "customer": {"full_name": "Trần Văn Hùng"},
        "own": [{"day": {"offset": 1}, "time": "10:00", "service": "Cắt tóc nam"}],
        "closed_weekdays": [CLOSED],
        "turns": [{"say": "chào em", "expect": {
            "booked": {"day": {"offset": 1}, "time": "10:00"}, "no_pending": True}}]})
    run = await run_scenario(test_db, scenario, turn_fn=quiet, today=TODAY)
    assert run.passed, [c for t in run.turns for c in t.checks if not c.passed]
    hours = await test_db["shop_hours"].find_one({})
    assert hours["closed_days"] == [(CLOSED + 1) % 7]       # tiệm: 0 = Chủ nhật
    appt = await test_db["appointments"].find_one({})
    service = await test_db["services"].find_one({"name": "Cắt tóc nam"})
    assert appt["service_ids"] == [str(service["_id"])]
    assert run.turns[0].record.self_address is None


async def test_unknown_own_service_is_a_scenario_error(test_db):
    scenario = Scenario.model_validate({
        "id": "bad", "title": "t", "source": "s", "customer": {"full_name": "A"},
        "own": [{"day": {"offset": 1}, "time": "10:00", "service": "Không có"}],
        "turns": [{"say": "x"}]})
    with pytest.raises(ValueError, match="không có trong danh mục"):
        await run_scenario(test_db, scenario, turn_fn=fake_turn, today=TODAY)


async def test_eval_uses_the_proposal_from_the_active_thread(test_db):
    async def with_other_thread(db, user, question, **scope):
        async for event in fake_turn(db, user, question, **scope):
            if event.type == "complete" and isinstance(question, str):
                doc = await db.proposals.find_one({"user_id": str(user.id)})
                doc.pop("_id")
                doc.update(thread_id="another-thread", created_at=now_utc(),
                           start_at=TOMORROW_4PM + timedelta(hours=1))
                await db.proposals.insert_one(doc)
            yield event

    run = await run_scenario(test_db, _scenario(turns=[
        {"say": "đặt lịch", "expect": {}},
        {"press": "yes", "expect": {"booked": {"day": {"offset": 1}, "time": "16:00"}}},
    ]), turn_fn=with_other_thread, today=TODAY)
    assert run.turns[0].record.pending == 1
    assert len(run.turns[0].record.proposals_created) == 1
    assert run.passed


@pytest.mark.parametrize("new_gate,target,thread,passed", [
    ("i2", "p", "eval", True), ("i1", "p", "eval", False), ("i2", "other", "eval", False),
    ("i2", "p", "foreign", False), (None, None, "eval", False)])
async def test_side_inquiry_golden_requires_new_interrupt_on_same_thread_and_proposal(
        test_db, new_gate, target, thread, passed):
    scenario = _scenario(turns=[
        {"say": "Đặt lịch"}, {"say": "Tiệm mấy giờ đóng?", "expect": {"renewed_interrupt": True}}])

    async def simulate(db, user, question, **scope):
        first = scope["interrupt_id"] is None
        gate, proposal = ("i1", "p") if first else (new_gate, target)
        yield AgentEvent("complete", {
            "answer": "Dạ vâng ạ.", "turn_id": scope["client_message_id"],
            "thread_id": "eval" if first else thread,
            "interrupt": {"id": gate, "value": {"proposal_id": proposal}} if gate else None})

    run = await run_scenario(test_db, scenario, turn_fn=simulate)
    assert run.passed is passed


async def test_reset_db_drops_legacy_service_id_index_and_seeds_services(test_db):
    await test_db["services"].create_index("id", unique=True)
    await test_db["services"].create_index(
        "slug",
        unique=True,
        name="uniq_service_slug",
        partialFilterExpression={"slug": {"$type": "string"}},
    )
    await test_db["services"].insert_one({"id": "legacy-slug", "slug": "legacy-slug", "name": "Legacy"})
    assert "id_1" in await test_db["services"].index_information()
    assert "uniq_service_slug" in await test_db["services"].index_information()

    await reset_db(test_db)

    indexes = await test_db["services"].index_information()
    assert "id_1" not in indexes
    assert "uniq_service_slug" not in indexes
    assert "active_1" in indexes
    assert await test_db["services"].count_documents({}) == 11
    assert await test_db["services"].find_one({"id": {"$exists": True}}) is None
    assert await test_db["services"].find_one({"slug": {"$exists": True}}) is None
