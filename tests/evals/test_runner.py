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


async def test_prepare_sets_shop_busy_and_reset_db_clears_busy_cache(test_db):
    from app.services.shop import ShopService

    busy_sc = Scenario.model_validate({
        "id": "busy", "title": "t", "source": "s", "customer": {"full_name": "A"},
        "shop_busy": True, "busy_until_minutes": 45, "turns": [{"say": "hi"}],
    })

    async def quiet(db, user, question, **scope):
        yield AgentEvent("complete", {"answer": "Chào chị ạ.", "thread_id": "eval", "turn_id": scope["client_message_id"]})

    run = await run_scenario(test_db, busy_sc, turn_fn=quiet, today=TODAY)
    assert (await ShopService(test_db).get_status()).is_busy is True
    assert run.to_output()["judge_packet"]["shop_facts"]["is_busy"] is True
    await reset_db(test_db)
    assert (await ShopService(test_db).get_status()).is_busy is False


async def test_prepare_and_reset_db_write_through_shop_status_cache(test_db, monkeypatch):
    from app.infrastructure import redis as redis_module
    from app.services.shop import ShopService, shop_status_key
    from tests.fake_redis import FakeAsyncRedis

    fake_redis = FakeAsyncRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: fake_redis)
    key = shop_status_key(test_db.name)

    busy_sc = Scenario.model_validate({
        "id": "busy-cache", "title": "t", "source": "s", "customer": {"full_name": "A"},
        "shop_busy": True, "turns": [{"say": "hi"}],
    })

    async def quiet(db, user, question, **scope):
        yield AgentEvent("complete", {"answer": "Chào chị ạ.", "thread_id": "eval", "turn_id": scope["client_message_id"]})

    await run_scenario(test_db, busy_sc, turn_fn=quiet, today=TODAY)
    assert '"is_busy": true' in fake_redis.store[key]

    await reset_db(test_db)
    assert '"is_busy": false' in fake_redis.store[key]
    assert (await ShopService(test_db).get_status()).is_busy is False


async def test_expire_pending_backdates_pending_and_unconsumed_retime_revision(test_db):
    seen_expired = {}

    async def inspect_turn(db, user, question, **scope):
        if scope["thread_id"] is None:
            await db["proposals"].insert_one({
                "user_id": str(user.id), "thread_id": "eval", "kind": "book",
                "start_at": TOMORROW_4PM, "status": "superseded",
                "created_at": now_utc(), "expires_at": now_utc() + timedelta(minutes=10),
                "retime_revision": {
                    "kind": "book", "day": TODAY.isoformat(), "day_spoken": "hôm nay",
                    "source_proposal_id": "p1", "expires_at": now_utc() + timedelta(minutes=30),
                    "consumed_at": None,
                },
            })
            await db["proposals"].insert_one({
                "user_id": str(user.id), "thread_id": "eval", "kind": "book",
                "start_at": TOMORROW_4PM, "status": "superseded",
                "created_at": now_utc(), "expires_at": now_utc() + timedelta(minutes=10),
                "retime_revision": {
                    "kind": "book", "day": TODAY.isoformat(), "day_spoken": "hôm nay",
                    "source_proposal_id": "p0", "expires_at": now_utc() + timedelta(minutes=30),
                    "consumed_at": now_utc(),
                },
            })
            await db["proposals"].insert_one({
                "user_id": str(user.id), "thread_id": "eval", "kind": "book",
                "start_at": TOMORROW_4PM, "status": "pending",
                "created_at": now_utc(), "expires_at": now_utc() + timedelta(minutes=10),
            })
        else:
            p = await db["proposals"].find_one({"thread_id": "eval", "status": "pending"})
            unconsumed = await db["proposals"].find_one(
                {"thread_id": "eval", "status": "superseded", "retime_revision.source_proposal_id": "p1"}
            )
            consumed = await db["proposals"].find_one(
                {"thread_id": "eval", "status": "superseded", "retime_revision.source_proposal_id": "p0"}
            )
            seen_expired["pending"] = p["expires_at"] < now_utc()
            seen_expired["pending_no_retime"] = "retime_revision" not in p
            seen_expired["retime"] = unconsumed["retime_revision"]["expires_at"] < now_utc()
            seen_expired["consumed_untouched"] = consumed["retime_revision"]["expires_at"] > now_utc()
        yield AgentEvent("complete", {"answer": "Dạ vâng ạ.", "thread_id": "eval", "turn_id": scope["client_message_id"]})

    sc = _scenario(turns=[{"say": "đặt lịch"}, {"say": "giờ đóng cửa?", "expire_pending": True}])
    run = await run_scenario(test_db, sc, turn_fn=inspect_turn, today=TODAY)
    assert seen_expired == {
        "pending": True,
        "pending_no_retime": True,
        "retime": True,
        "consumed_untouched": True,
    }
    assert run.to_output()["judge_packet"]["turns"][0]["expired_before_turn"] is False
    assert run.to_output()["judge_packet"]["turns"][1]["expired_before_turn"] is True


async def test_stream_reset_clears_prior_chunks_before_parity_check(test_db):
    async def resetting_stream(db, user, question, **scope):
        yield AgentEvent("token", {"text": "draft sai"})
        yield AgentEvent("stream_reset", {})
        yield AgentEvent("token", {"text": "Dạ vâng "})
        yield AgentEvent("token", {"text": "ạ."})
        yield AgentEvent("complete", {"answer": "Dạ vâng ạ.", "thread_id": "eval", "turn_id": scope["client_message_id"]})

    run = await run_scenario(
        test_db, _scenario(turns=[{"say": "chào"}]),
        turn_fn=resetting_stream, today=TODAY, enforce_stream=True,
    )
    assert run.passed, [c for t in run.turns for c in t.checks if not c.passed]
    rec = run.turns[0].record
    assert rec.stream_resets == 1 and rec.stream_chunks == 3 and rec.stream_text == "Dạ vâng ạ."
    assert run.total_stream_chunks == 3


async def test_enforce_stream_fails_missing_or_mismatched_stream(test_db):
    async def silent_stream(db, user, question, **scope):
        yield AgentEvent("complete", {"answer": "Dạ vâng ạ.", "thread_id": "eval", "turn_id": scope["client_message_id"]})

    run = await run_scenario(
        test_db, _scenario(turns=[{"say": "chào"}]),
        turn_fn=silent_stream, today=TODAY, enforce_stream=True,
    )
    assert not run.passed
    assert not run.code_passed
    assert run.trajectory_ok
    assert any(c.name == "stream_parity" and not c.passed for c in run.turns[0].checks)


def test_usage_callback_handles_unknown_model_and_missing_usage_gracefully():
    from types import SimpleNamespace

    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, LLMResult

    from evals.runner import _EvalUsageCallback, estimate_bot_cost_usd

    cb = _EvalUsageCallback()
    cb.on_llm_end(SimpleNamespace(generations=[[SimpleNamespace(message=SimpleNamespace(usage_metadata=None, response_metadata={}))]]))
    cb.on_llm_end(SimpleNamespace(generations=[[SimpleNamespace(message=SimpleNamespace(
        usage_metadata={"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500},
        response_metadata={"model_name": "totally-unknown-model"},
    ))]]))
    cb.on_llm_end(LLMResult(generations=[[ChatGeneration(message=AIMessage(
        content="hi",
        usage_metadata={"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500},
        response_metadata={"model_name": "totally-unknown-model"},
    ))]]))
    cb.on_llm_end(LLMResult(generations=[[ChatGeneration(message=AIMessage(
        content="no-usage",
        usage_metadata=None,
        response_metadata={"model_name": "gpt-5.4-mini"},
    ))]]))
    assert cb.llm_calls == 4
    assert estimate_bot_cost_usd(cb.usage_metadata) == 0.0


def test_estimate_bot_cost_usd_calculates_known_models_with_prefix_and_cache():
    from evals.runner import MODEL_PRICING_PER_1M, estimate_bot_cost_usd

    assert {"gpt-5.4-mini", "gpt-4.1-mini", "gpt-4o-mini"} <= set(MODEL_PRICING_PER_1M)
    cost = estimate_bot_cost_usd({
        "gpt-5.4-mini-2026-03-17": {
            "input_tokens": 1_000_000,
            "output_tokens": 500_000,
            "total_tokens": 1_500_000,
            "input_token_details": {"cache_read": 400_000},
        },
        "unknown-judge": {"input_tokens": 1000, "output_tokens": 1000},
    })
    # uncached = 600k * 0.75 / 1M = 0.45; cached = 400k * 0.075 / 1M = 0.03; output = 500k * 4.50 / 1M = 2.25
    assert cost == round(0.45 + 0.03 + 2.25, 6)


async def test_runner_captures_usage_via_contextvar_hook_and_splits_code_vs_trajectory(test_db):
    from langchain_core.messages import AIMessage

    from tests.fakes import scripted

    async def metered_turn(db, user, question, **scope):
        model = scripted([
            AIMessage(
                content="ok",
                usage_metadata={
                    "input_tokens": 100_000,
                    "output_tokens": 10_000,
                    "total_tokens": 110_000,
                    "input_token_details": {"cache_read": 20_000},
                },
                response_metadata={"model_name": "gpt-5.4-mini"},
            )
            for _ in range(3)
        ])
        for _ in range(3):
            await model.ainvoke("hi")
        yield AgentEvent("complete", {"answer": "Dạ vâng ạ.", "thread_id": "eval", "turn_id": scope["client_message_id"]})

    sc = Scenario.model_validate({
        "id": "budget-split", "title": "t", "source": "s", "customer": {"full_name": "A"},
        "budget": {"max_tool_calls": 5, "max_same_tool_calls": 2, "max_llm_calls": 2},
        "turns": [{"say": "chào"}],
    })
    run = await run_scenario(test_db, sc, turn_fn=metered_turn, today=TODAY)
    assert run.turns[0].record.llm_calls == 3
    assert run.turns[0].record.input_tokens == 300_000
    assert run.turns[0].record.output_tokens == 30_000
    assert run.turns[0].record.cached_tokens == 60_000
    assert run.total_llm_calls == 3
    assert run.total_bot_cost_usd > 0.0
    assert run.code_passed is True
    assert run.trajectory_ok is False
    assert run.passed is False
    out = run.to_output()
    assert out["code_passed"] is True
    assert out["trajectory_ok"] is False
    assert out["passed"] is False
    assert out["total_llm_calls"] == 3
    assert out["total_bot_cost_usd"] == run.total_bot_cost_usd


async def test_to_output_includes_complete_ground_truth_judge_packet(test_db, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "shop_phone", "0901234567")
    scenario = Scenario.model_validate({
        "id": "fake",
        "title": "Kịch bản mẫu",
        "source": "s",
        "customer": {"full_name": "Nguyễn Thị Lan"},
        "closed_weekdays": [CLOSED],
        "own": [{"day": {"offset": 2}, "time": "09:00", "service": "Gội sấy"}],
        "blocked": [{"day": {"offset": 1}, "time": "10:00"}],
        "any_turn_price_of": ["Sơn gel"],
        "turns": [
            {"say": "đặt sơn gel 4 giờ chiều mai"},
            {"press": "yes"},
        ],
    })
    run = await run_scenario(test_db, scenario, turn_fn=fake_turn, today=TODAY)
    out = run.to_output()
    assert out["scenario_checks"][0]["name"] == "any_turn_price_of"
    assert out["scenario_checks"][0]["passed"] is False
    assert out["code_passed"] is False
    assert out["trajectory_ok"] is True

    pkt = out["judge_packet"]
    assert pkt["scenario_id"] == "fake"
    assert pkt["scenario_title"] == "Kịch bản mẫu"
    assert TODAY.isoformat() in pkt["today_vn"]
    assert pkt["shop_facts"]["open_time"] == "08:00"
    assert pkt["shop_facts"]["close_time"] == "19:00"
    assert len(pkt["shop_facts"]["closed_weekdays_vi"]) == 1
    assert pkt["shop_facts"]["is_busy"] is False
    assert pkt["shop_facts"]["shop_phone"] == "0901234567"
    assert len(pkt["shop_facts"]["catalog"]) == 11
    assert {"name", "category", "price_min", "price_max", "duration_minutes"} <= set(pkt["shop_facts"]["catalog"][0])
    assert pkt["world_setup"]["customer_name"] == "Nguyễn Thị Lan"
    assert len(pkt["world_setup"]["initial_own_appointments"]) == 1
    assert pkt["world_setup"]["initial_own_appointments"][0]["service"] == "Gội sấy"
    assert len(pkt["world_setup"]["blocked_slots_by_others"]) == 1
    assert pkt["turns"][0]["turn_index"] == 1
    assert pkt["turns"][0]["action_kind"] == "typed"
    assert pkt["turns"][0]["expired_before_turn"] is False
    assert pkt["turns"][0]["answer_source"] == "llm"
    assert pkt["turns"][0]["db_after"]["proposals_created_this_turn"][0]["services"] == ["Sơn gel"]
    assert pkt["turns"][0]["db_after"]["tools_called"] == ["appointment_task"]
    assert pkt["turns"][1]["turn_index"] == 2
    assert pkt["turns"][1]["action_kind"] == "button"
    assert pkt["turns"][1]["answer_source"] == "code"
