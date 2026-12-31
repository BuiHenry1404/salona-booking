import asyncio
from datetime import datetime, timedelta

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from pydantic import TypeAdapter

from app.agents.salon.booking.contracts import RetimeRevision
from app.agents.salon.booking.queue import (
    build_retime_revision,
    evaluate_option_b_drop_notice,
    format_expired_drop_notice,
)
from app.agents.salon.booking.submit import submit_proposal
from app.agents.salon.shared.context import SnapshotHolder
from app.core.clock import TZ, now_utc, to_local
from app.models.service import Service
from app.repositories.proposal import ProposalRepository
from app.services.appointment import AppointmentService
from app.services.proposal import ProposalService
from app.services.service_catalog import ServiceCatalogService
from app.services.shop import ShopService
from tests.salon.subagents import a_user, seed_mock_catalogue


def _future_day(offset: int):
    return to_local(now_utc()).date() + timedelta(days=offset)


def _next_weekday(base_date, target_weekday: int):
    days = (target_weekday - base_date.weekday()) % 7 or 7
    return base_date + timedelta(days=days)


def _appt_msg(results: list[dict], *, turn_id: str = "turn-1", status: str = "ok") -> ToolMessage:
    return ToolMessage(
        content="{}",
        artifact={"turn_id": turn_id, "domain": "appointment", "subagent_status": status, "question_fields": [], "results": results},
        name="appointment_task",
        tool_call_id="c-appt",
        status="success",
    )


def _svc_msg(
    results: list[dict],
    *,
    turn_id: str = "turn-1",
    status: str = "ok",
    purpose: str | None = None,
    question_fields: list[str] | None = None,
) -> ToolMessage:
    artifact: dict = {
        "turn_id": turn_id,
        "domain": "service",
        "subagent_status": status,
        "question_fields": list(question_fields or []),
        "results": results,
    }
    if purpose is not None:
        artifact["purpose"] = purpose
    return ToolMessage(
        content="{}",
        artifact=artifact,
        name="service_task",
        tool_call_id="c-svc",
        status="success",
    )


def _prop_msg(artifact: dict, *, name: str = "propose_book", tool_call_id: str = "c-prop") -> ToolMessage:
    return ToolMessage(
        content="{}",
        artifact=artifact,
        name=name,
        tool_call_id=tool_call_id,
        status="success",
    )


@pytest.mark.asyncio
async def test_submit_proposal_grounding_checks_and_zero_customer_clocks(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    d1 = _future_day(2)
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-sp-1")
    dt_1445 = datetime(d1.year, d1.month, d1.day, 14, 45, tzinfo=TZ)

    # 1) hold_slot alone WITHOUT parse_time(status="valid") -> unverified_time
    only_hold = _appt_msg([{"source_tool": "hold_slot", "result": {"held": {"iso": dt_1445.isoformat(), "spoken": "2h45"}}}])
    c1, a1 = await submit_proposal(
        db=test_db, user=user, thread_id="th-sp-1", turn_id="turn-1", asked_at=now,
        holder=holder, messages=[HumanMessage(content="3h kem 15"), only_hold],
        kind="book", start_at=dt_1445.isoformat(), service_ids=[],
    )
    assert c1["error"] == "unverified_time" and a1["status"] == "refused" and "error" not in a1

    # 2) parse_time(status="valid") works even with purpose="inquiry" (two-turn inquiry->book) and
    #    natural Vietnamese like "3 giờ kém 15" (0 customer_clocks scan!);
    #    single-hit search_services grounds even if subagent_status == "need_info" (v1.11)
    pt_ok = _appt_msg([{"source_tool": "parse_time", "result": {"status": "valid", "purpose": "inquiry", "iso": dt_1445.isoformat(), "date": d1.isoformat(), "time": "14:45", "spoken": "2 giờ 45 chiều"}}])
    svc_1hit = _svc_msg([{"source_tool": "search_services", "result": {"services": [{"id": ids["Sơn gel"], "name": "Sơn gel"}]}}], status="need_info")
    c2, a2 = await submit_proposal(
        db=test_db, user=user, thread_id="th-sp-1", turn_id="turn-1", asked_at=now,
        holder=holder, messages=[HumanMessage(content="3h kem 15"), pt_ok, svc_1hit],
        kind="book", start_at=dt_1445.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c2["status"] == "proposed" and a2["status"] == "proposed"

    # 3) 60-minute overlapping slot (15:15 overlaps 14:45's 60m frame) -> duplicate_slot
    dt_1515 = datetime(d1.year, d1.month, d1.day, 15, 15, tzinfo=TZ)
    pt_1515 = _appt_msg([{"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_1515.isoformat(), "date": d1.isoformat(), "time": "15:15", "spoken": "3h15"}}])
    c3, a3 = await submit_proposal(
        db=test_db, user=user, thread_id="th-sp-1", turn_id="turn-1", asked_at=now,
        holder=holder, messages=[HumanMessage(content="3h kem 15"), pt_ok, pt_1515, svc_1hit],
        kind="book", start_at=dt_1515.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c3["error"] == "duplicate_slot" and a3["status"] == "refused"


@pytest.mark.asyncio
async def test_submit_proposal_normalizes_uppercase_service_objectid(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    gel_id = ids["Sơn gel"]
    now = to_local(now_utc())
    d1 = _future_day(2)
    dt_10 = datetime(d1.year, d1.month, d1.day, 10, 0, tzinfo=TZ)
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-upper")
    pt_ok = _appt_msg([{"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_10.isoformat(), "date": d1.isoformat(), "time": "10:00", "spoken": "10 giờ sáng"}}])
    svc_hit = _svc_msg([{"source_tool": "search_services", "result": {"services": [{"id": gel_id, "name": "Sơn gel"}]}}])
    c_up, a_up = await submit_proposal(
        db=test_db, user=user, thread_id="th-upper", turn_id="turn-1", asked_at=now,
        holder=holder, messages=[HumanMessage(content="10h sáng"), pt_ok, svc_hit],
        kind="book", start_at=dt_10.isoformat(), service_ids=[gel_id.upper()],
    )
    assert c_up["status"] == "proposed" and a_up["status"] == "proposed"
    assert a_up["service_ids"] == [gel_id]
    persisted = await ProposalRepository(test_db).get_owned(str(user.id), c_up["proposal_id"], thread_id="th-upper")
    assert persisted is not None and persisted.service_ids == [gel_id]


@pytest.mark.asyncio
async def test_dependent_move_queues_behind_cancel_and_blocked_hint(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    d1 = _future_day(2)
    appts = AppointmentService(test_db)
    a_gel = await appts.create(user, datetime(d1.year, d1.month, d1.day, 15, 0, tzinfo=TZ), None, service_ids=[ids["Sơn gel"]])
    a_cut = await appts.create(user, datetime(d1.year, d1.month, d1.day, 17, 0, tzinfo=TZ), None, service_ids=[ids["Cắt tóc nữ"]])
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-sp-2")
    dt_15 = datetime(d1.year, d1.month, d1.day, 15, 0, tzinfo=TZ)

    msgs = [
        HumanMessage(content="Hủy sơn gel rồi dời cắt tóc sang 3h"),
        _appt_msg([
            {"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(a_gel.id)}}},
            {"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(a_cut.id)}}},
            {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_15.isoformat(), "date": d1.isoformat(), "time": "15:00", "spoken": "3 giờ chiều"}},
        ]),
    ]

    # Before cancelling a_gel, moving a_cut -> 15:00 returns blocked_by_own_appointment
    c_blk, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-sp-2", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="move", target_id=str(a_cut.id), start_at=dt_15.isoformat(), service_ids=[],
    )
    assert c_blk["error"] == "blocked_by_own_appointment" and c_blk["appointment_id"] == str(a_gel.id)

    # Cancel a_gel -> Card #1; then move a_cut -> 15:00 -> queued with depends_on!
    c_can, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-sp-2", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="cancel", target_id=str(a_gel.id),
    )
    assert c_can["status"] == "proposed"

    c_mv, a_mv = await submit_proposal(
        db=test_db, user=user, thread_id="th-sp-2", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="move", target_id=str(a_cut.id), start_at=dt_15.isoformat(), service_ids=[],
    )
    assert c_mv["status"] == "queued" and c_mv["depends_on"] == c_can["proposal_id"]
    assert a_mv["status"] == "queued"

    # Replaying the exact same queued move returns "queued" idempotently (NOT duplicate_target!)
    c_mv_replay, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-sp-2", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="move", target_id=str(a_cut.id), start_at=dt_15.isoformat(), service_ids=[],
    )
    assert c_mv_replay["status"] == "queued"


@pytest.mark.asyncio
async def test_swap_a_b_detects_same_turn_refused_move_and_returns_swap_not_supported(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    d1 = _future_day(2)
    appts = AppointmentService(test_db)
    dt_15 = datetime(d1.year, d1.month, d1.day, 15, 0, tzinfo=TZ)
    dt_17 = datetime(d1.year, d1.month, d1.day, 17, 0, tzinfo=TZ)
    a_gel = await appts.create(user, dt_15, None, service_ids=[ids["Sơn gel"]])
    b_cut = await appts.create(user, dt_17, None, service_ids=[ids["Cắt tóc nữ"]])
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-swap")

    msgs = [
        HumanMessage(content="Đổi lịch sơn gel sang 5h, cắt tóc sang 3h"),
        _appt_msg([
            {"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(a_gel.id)}}},
            {"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(b_cut.id)}}},
            {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_17.isoformat(), "date": d1.isoformat(), "time": "17:00", "spoken": "5 giờ chiều"}},
            {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_15.isoformat(), "date": d1.isoformat(), "time": "15:00", "spoken": "3 giờ chiều"}},
        ]),
    ]

    # Call 1: propose_move(A, 17:00) -> blocked_by_own_appointment(B)
    c1, a1 = await submit_proposal(
        db=test_db, user=user, thread_id="th-swap", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="move", target_id=str(a_gel.id), start_at=dt_17.isoformat(), service_ids=[],
    )
    assert c1["error"] == "blocked_by_own_appointment"
    assert c1["appointment_id"] == str(b_cut.id)
    assert a1["target_id"] == str(a_gel.id)
    assert "error" not in a1

    # Call 2: propose_move(B, 15:00) sees Call 1's refusal artifact in messages -> swap_not_supported!
    msgs_after = [*msgs, _prop_msg(a1, name="propose_move", tool_call_id="c-mv-1")]
    c2, a2 = await submit_proposal(
        db=test_db, user=user, thread_id="th-swap", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs_after,
        kind="move", target_id=str(b_cut.id), start_at=dt_15.isoformat(), service_ids=[],
    )
    assert c2["error"] == "swap_not_supported"
    assert a2["status"] == "refused" and a2["reason"] == "swap_not_supported"


@pytest.mark.asyncio
async def test_parallel_submit_proposal_serializes_with_lock_and_replays_closed(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    d1 = _future_day(2)
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-par")
    dt_10 = datetime(d1.year, d1.month, d1.day, 10, 0, tzinfo=TZ)
    dt_14 = datetime(d1.year, d1.month, d1.day, 14, 0, tzinfo=TZ)

    msgs = [
        HumanMessage(content="Đặt sơn gel 10h và cắt tóc 14h"),
        _appt_msg([
            {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_10.isoformat(), "date": d1.isoformat(), "time": "10:00", "spoken": "10 giờ sáng"}},
            {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_14.isoformat(), "date": d1.isoformat(), "time": "14:00", "spoken": "2 giờ chiều"}},
        ]),
        _svc_msg([
            {"source_tool": "get_service", "result": {"service": {"id": ids["Sơn gel"], "name": "Sơn gel"}}},
            {"source_tool": "get_service", "result": {"service": {"id": ids["Cắt tóc nữ"], "name": "Cắt tóc nữ"}}},
        ]),
    ]

    lock = asyncio.Lock()
    (c1, _), (c2, _) = await asyncio.gather(
        submit_proposal(
            db=test_db, user=user, thread_id="th-par", turn_id="turn-1", asked_at=now,
            holder=holder, messages=msgs,
            kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Sơn gel"]], lock=lock,
        ),
        submit_proposal(
            db=test_db, user=user, thread_id="th-par", turn_id="turn-1", asked_at=now,
            holder=holder, messages=msgs,
            kind="book", start_at=dt_14.isoformat(), service_ids=[ids["Cắt tóc nữ"]], lock=lock,
        ),
    )
    assert c1["status"] == "proposed"
    assert c2["status"] == "queued" and c2["position"] == 2
    assert c2["after_proposal_id"] == c1["proposal_id"]
    assert await test_db.proposals.count_documents({}) == 1

    # Replay Card #1 while pending -> proposed idempotently
    c1_replay, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-par", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Sơn gel"]], lock=lock,
    )
    assert c1_replay["status"] == "proposed" and c1_replay["proposal_id"] == c1["proposal_id"]

    # Expire Card #1 -> replay of Card #1 or queued item returns proposal_closed (never "proposed"/"queued")
    await test_db.proposals.update_one({}, {"$set": {"expires_at": now - timedelta(minutes=1)}})
    c1_closed, a1_closed = await submit_proposal(
        db=test_db, user=user, thread_id="th-par", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Sơn gel"]], lock=lock,
    )
    assert c1_closed["error"] == "proposal_closed" and c1_closed["status"] == "expired"
    assert a1_closed["status"] == "refused"

    c2_closed, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-par", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="book", start_at=dt_14.isoformat(), service_ids=[ids["Cắt tóc nữ"]], lock=lock,
    )
    assert c2_closed["error"] == "proposal_closed" and c2_closed["status"] == "expired"


@pytest.mark.asyncio
async def test_submit_proposal_refuses_bad_iso_needs_confirmation_target_override_and_ambiguous_services(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    off_ids = await ServiceCatalogService(test_db).upsert_many([
        Service(category="nail", name="Ngưng phục vụ", price_min=50000, price_max=50000, duration_minutes=30, active=False)
    ])
    now = to_local(now_utc())
    d1 = _future_day(2)
    dt_10 = datetime(d1.year, d1.month, d1.day, 10, 0, tzinfo=TZ)
    dt_11 = datetime(d1.year, d1.month, d1.day, 11, 0, tzinfo=TZ)
    appts = AppointmentService(test_db)
    my_appt = await appts.create(user, dt_11, None, service_ids=[ids["Sơn gel"]])
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-edge")

    # 1) Spoken Vietnamese or naive ISO in start_at -> unverified_time without raising
    for bad_start in ("Thứ Hai, 10 giờ sáng", "2026-12-10T10:00:00", None):
        c_bad, a_bad = await submit_proposal(
            db=test_db, user=user, thread_id="th-edge", turn_id="t1", asked_at=now,
            holder=holder, messages=[HumanMessage("10h")],
            kind="book", start_at=bad_start, service_ids=[],
        )
        assert c_bad["error"] == "unverified_time" and "ISO 8601" in c_bad["hint"]
        assert a_bad["status"] == "refused"

    # 2) Latest parse_time for (date, HH:MM) is needs_confirmation -> overrides earlier valid
    msgs_approx = [
        HumanMessage("10h"),
        _appt_msg([
            {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_10.isoformat(), "date": d1.isoformat(), "time": "10:00", "spoken": "10h"}},
            {"source_tool": "parse_time", "result": {"status": "needs_confirmation", "purpose": "booking_slot", "iso": None, "date": d1.isoformat(), "time": "10:00"}},
        ], turn_id="t1"),
    ]
    c_approx, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-edge", turn_id="t1", asked_at=now,
        holder=holder, messages=msgs_approx,
        kind="book", start_at=dt_10.isoformat(), service_ids=[],
    )
    assert c_approx["error"] == "unverified_time"

    # 3) Target grounding: current turn resolve_target(target=None) overrides earlier turn's target
    msgs_override = [
        HumanMessage("hủy lịch"),
        _appt_msg([{"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(my_appt.id)}}}], turn_id="t0"),
        HumanMessage("hủy lịch 9h"),
        _appt_msg([{"source_tool": "resolve_target", "result": {"target": None}}], turn_id="t1"),
    ]
    c_t_ov, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-edge", turn_id="t1", asked_at=now,
        holder=holder, messages=msgs_override,
        kind="cancel", target_id=str(my_appt.id),
    )
    assert c_t_ov["error"] == "unverified_target"

    # 4) Inactive/unknown service -> unknown_service
    pt_10 = _appt_msg([{"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_10.isoformat(), "date": d1.isoformat(), "time": "10:00", "spoken": "10 giờ"}}], turn_id="t1")
    c_unk, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-edge", turn_id="t1", asked_at=now,
        holder=holder, messages=[HumanMessage("10h"), pt_10],
        kind="book", start_at=dt_10.isoformat(), service_ids=[off_ids["Ngưng phục vụ"]],
    )
    assert c_unk["error"] == "unknown_service"

    # 5) Multi-hit search_services with subagent_status == "need_info" or list_services -> unverified_service
    svc_ambig = _svc_msg([
        {"source_tool": "search_services", "result": {"services": [{"id": ids["Sơn gel"], "name": "Sơn gel"}, {"id": ids["Sơn thường"], "name": "Sơn thường"}]}},
        {"source_tool": "list_services", "result": {"services": [{"id": ids["Cắt tóc nữ"], "name": "Cắt tóc nữ"}]}},
    ], turn_id="t1", status="need_info")
    c_unv_svc, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-edge", turn_id="t1", asked_at=now,
        holder=holder, messages=[HumanMessage("10h"), pt_10, svc_ambig],
        kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c_unv_svc["error"] == "unverified_service"

    c_list_svc, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-edge", turn_id="t1", asked_at=now,
        holder=holder, messages=[HumanMessage("10h"), pt_10, svc_ambig],
        kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Cắt tóc nữ"]],
    )
    assert c_list_svc["error"] == "unverified_service"

    # 6) same_time check on move
    pt_11 = _appt_msg([
        {"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(my_appt.id)}}},
        {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_11.isoformat(), "date": d1.isoformat(), "time": "11:00", "spoken": "11 giờ"}},
    ], turn_id="t1")
    c_same, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-edge", turn_id="t1", asked_at=now,
        holder=holder, messages=[HumanMessage("11h"), pt_11],
        kind="move", target_id=str(my_appt.id), start_at=dt_11.isoformat(), service_ids=[],
    )
    assert c_same["error"] == "same_time"


@pytest.mark.asyncio
async def test_proposal_refuses_service_disabled_after_cache_fill(test_db, fake_redis):
    """Bản nhớ danh mục còn ấm (đã nạp trước khi dịch vụ bị tắt thẳng trong
    Mongo) nhưng `check_service_grounding` phải đọc lại Mongo nên vẫn từ chối
    `unknown_service` — không được lấy tên/trạng thái cũ từ bản nhớ."""
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    catalog = ServiceCatalogService(test_db)
    await catalog.list()  # làm ấm bản nhớ TRƯỚC khi tắt dịch vụ
    await catalog.repo.update(ids["Sơn gel"], {"active": False})

    now = to_local(now_utc())
    d1 = _future_day(2)
    dt_10 = datetime(d1.year, d1.month, d1.day, 10, 0, tzinfo=TZ)
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-cache")
    pt_10 = _appt_msg([{"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_10.isoformat(), "date": d1.isoformat(), "time": "10:00", "spoken": "10 giờ"}}], turn_id="t1")

    c_unk, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-cache", turn_id="t1", asked_at=now,
        holder=holder, messages=[HumanMessage("10h"), pt_10],
        kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c_unk["error"] == "unknown_service"


@pytest.mark.asyncio
async def test_submit_proposal_validator_held_reasons_and_pending_invariant(test_db):
    user = await a_user(test_db)
    other = await a_user(test_db, phone="0988776655")
    ids = await seed_mock_catalogue(test_db)
    await ShopService(test_db).set_hours("08:00", "19:00", [0])
    now = to_local(now_utc())
    mon = _next_weekday(now.date(), 0)
    sun = _next_weekday(now.date(), 6)
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-hr")

    dt_mon_15 = datetime(mon.year, mon.month, mon.day, 15, 0, tzinfo=TZ)
    dt_sun_15 = datetime(sun.year, sun.month, sun.day, 15, 0, tzinfo=TZ)
    dt_mon_20 = datetime(mon.year, mon.month, mon.day, 20, 0, tzinfo=TZ)
    dt_mon_1510 = datetime(mon.year, mon.month, mon.day, 15, 10, tzinfo=TZ)
    await AppointmentService(test_db).create(other, dt_mon_15, None, service_ids=[ids["Sơn gel"]])

    pt = _appt_msg([
        {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_mon_15.isoformat(), "date": mon.isoformat(), "time": "15:00", "spoken": "3h"}},
        {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_sun_15.isoformat(), "date": sun.isoformat(), "time": "15:00", "spoken": "CN 3h"}},
        {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_mon_20.isoformat(), "date": mon.isoformat(), "time": "20:00", "spoken": "8h toi"}},
        {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_mon_1510.isoformat(), "date": mon.isoformat(), "time": "15:10", "spoken": "3h10"}},
    ])

    c_taken, a_taken = await submit_proposal(
        db=test_db, user=user, thread_id="th-hr", turn_id="t1", asked_at=now,
        holder=holder, messages=[HumanMessage("test"), pt],
        kind="book", start_at=dt_mon_15.isoformat(), service_ids=[],
    )
    assert c_taken["error"] == "slot_taken" and c_taken["nearest"]
    assert a_taken["nearest"] == c_taken["nearest"] and "error" not in a_taken

    for dt_bad, expected_err in ((dt_sun_15, "closed_day"), (dt_mon_20, "outside_hours"), (dt_mon_1510, "off_grid")):
        c_err, _ = await submit_proposal(
            db=test_db, user=user, thread_id="th-hr", turn_id="t1", asked_at=now,
            holder=holder, messages=[HumanMessage("test"), pt],
            kind="book", start_at=dt_bad.isoformat(), service_ids=[],
        )
        assert c_err["error"] == expected_err

    # Unexpired pending proposal from an earlier turn -> pending_proposal_exists
    await ProposalRepository(test_db).insert(
        {
            "intent_id": "prior", "assembly_key": "k-prior", "kind": "book",
            "start_at": datetime(mon.year, mon.month, mon.day, 11, 0, tzinfo=TZ),
            "duration_minutes": 45, "service_ids": [], "status": "pending",
            "expires_at": now + timedelta(minutes=10),
            "recovery": {"request": {"intent_id": "prior", "next_requests": []}, "commit_turn_id": "t-other"},
        },
        user_id=str(user.id), thread_id="th-hr", now=now,
    )
    dt_mon_12 = datetime(mon.year, mon.month, mon.day, 12, 0, tzinfo=TZ)
    pt_12 = _appt_msg([{"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_mon_12.isoformat(), "date": mon.isoformat(), "time": "12:00", "spoken": "12h"}}], turn_id="t2")
    c_pend, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-hr", turn_id="t2", asked_at=now,
        holder=holder, messages=[HumanMessage("12h"), pt_12],
        kind="book", start_at=dt_mon_12.isoformat(), service_ids=[],
    )
    assert c_pend["error"] == "pending_proposal_exists"


@pytest.mark.asyncio
async def test_retime_revision_grounding_seeding_collisions_and_option_b_drop_notice(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    d1 = _future_day(2)
    appts = AppointmentService(test_db)
    dt_10 = datetime(d1.year, d1.month, d1.day, 10, 0, tzinfo=TZ)
    dt_14 = datetime(d1.year, d1.month, d1.day, 14, 0, tzinfo=TZ)
    dt_16 = datetime(d1.year, d1.month, d1.day, 16, 0, tzinfo=TZ)
    appt_move = await appts.create(user, dt_10, None, service_ids=[ids["Sơn gel"]])
    appt_cancel = await appts.create(user, dt_16, None, service_ids=[ids["Cắt tóc nữ"]])

    # Build a RetimeRevision from a move proposal carrying a queued book request at 14:00
    queued_book = {
        "intent_id": "q-book-14",
        "kind": "book",
        "service_ids": [ids["Gội sấy"]],
        "service_wanted": True,
        "day": {"iso": d1.isoformat(), "spoken": "ngày kia"},
        "held": {"iso": dt_14.isoformat(), "spoken": "2 giờ chiều"},
        "target_id": None,
        "previous_at": None,
        "asks": [],
        "opened_turn_id": "t0",
        "progress_turn_id": "t0",
        "expires_at": (now + timedelta(minutes=30)).isoformat(),
    }
    # Seed a superseded move proposal carrying retime_revision + queued book request in MongoDB
    src_prop = await ProposalRepository(test_db).insert(
        {
            "intent_id": "src-mv",
            "assembly_key": "k-src-mv",
            "kind": "move",
            "start_at": dt_10,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "appointment_id": str(appt_move.id),
            "target_snapshot": {"status": "booked", "start_at": dt_10},
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
        },
        user_id=str(user.id),
        thread_id="th-rev",
        now=now,
    )
    rev_doc = build_retime_revision(src_prop, [queued_book], expires_at=now + timedelta(minutes=30))
    assert await ProposalService(test_db).supersede(
        user, str(src_prop.id), thread_id="th-rev", retime_revision=rev_doc,
    )
    rev = rev_doc.to_context_dict()
    TypeAdapter(RetimeRevision).validate_python(rev)

    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-rev", turn_id="turn-1")
    msgs = [
        HumanMessage("Thôi hủy lịch cắt tóc giúp chị"),
        _appt_msg([
            # resolve_target returns None (did not resolve appt_move), yet appt_move stays grounded by rev!
            {"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(appt_cancel.id)}}},
            {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_14.isoformat(), "date": d1.isoformat(), "time": "14:00", "spoken": "2 giờ chiều"}},
        ]),
    ]

    # Duplicate slot against seeded revision queue (14:00) is rejected before Card #1 exists
    c_dup, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-rev", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="book", start_at=dt_14.isoformat(), service_ids=[],
    )
    assert c_dup["error"] == "duplicate_slot"

    # Cancel appt_cancel -> Card #1 inherits queued_book in inherited_queue and atomically consumes retime!
    c_can, a_can = await submit_proposal(
        db=test_db, user=user, thread_id="th-rev", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="cancel", target_id=str(appt_cancel.id),
    )
    assert c_can["status"] == "proposed"
    assert c_can["inherited_queue"] == [{"kind": "book", "when": "2 giờ chiều", "services": ["Gội sấy"]}]
    # Same turn still sees consumed retime_revision (for verify_reply / Option B), next turn sees None!
    same_turn_rev = await ProposalService(test_db).active_retime_revision(
        user, thread_id="th-rev", now=now, turn_id="turn-1",
    )
    assert same_turn_rev is not None and same_turn_rev.source_proposal_id == str(src_prop.id)
    assert await ProposalService(test_db).active_retime_revision(
        user, thread_id="th-rev", now=now, turn_id="turn-2",
    ) is None

    # Option B drop notice fires because Card #1 was cancel(appt_cancel), not move(appt_move)
    catalog_names = {ids["Sơn gel"]: "Sơn gel", ids["Gội sấy"]: "Gội sấy"}
    notice = evaluate_option_b_drop_notice(
        rev, [*msgs, _prop_msg(a_can, name="propose_cancel")],
        turn_id="turn-1", address="chị", catalog_names=catalog_names,
    )
    assert notice is not None and "đổi lịch" in notice and "Sơn gel" in notice and "chị cần thì nhắn lại ạ" in notice

    # If revision's own move was also queued in this turn, Option B emits no drop notice
    notice_kept = evaluate_option_b_drop_notice(
        rev,
        [*msgs, _prop_msg(a_can, name="propose_cancel"), _prop_msg({"turn_id": "turn-1", "domain": "proposal", "status": "queued", "kind": "move", "target_id": str(appt_move.id)}, name="propose_move")],
        turn_id="turn-1", address="chị", catalog_names=catalog_names,
    )
    assert notice_kept is None
    assert format_expired_drop_notice([], address="chị", catalog_names=catalog_names) is None


@pytest.mark.asyncio
async def test_build_retime_revision_formats_book_and_move_proposals(test_db):
    user = await a_user(test_db)
    await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    d1 = _future_day(2)
    dt_10 = datetime(d1.year, d1.month, d1.day, 10, 0, tzinfo=TZ)
    dt_15 = datetime(d1.year, d1.month, d1.day, 15, 0, tzinfo=TZ)
    repo = ProposalRepository(test_db)
    prop = await repo.insert(
        {
            "intent_id": "m1", "assembly_key": "km1", "kind": "move", "start_at": dt_15,
            "duration_minutes": 45, "service_ids": None, "appointment_id": "appt-1",
            "target_snapshot": {"status": "booked", "start_at": dt_10},
            "status": "superseded", "expires_at": now + timedelta(minutes=10),
        },
        user_id=str(user.id), thread_id="th-br", now=now,
    )
    rev_doc = build_retime_revision(prop, [], expires_at=now + timedelta(minutes=30))
    rev = rev_doc.to_context_dict()
    TypeAdapter(RetimeRevision).validate_python(rev)
    assert rev["kind"] == "move"
    assert rev["day"] == d1.isoformat()
    assert rev["service_ids"] == []
    assert rev["target_id"] == "appt-1"
    assert rev["previous_at"] is not None and rev["source_proposal_id"] == str(prop.id)


@pytest.mark.asyncio
async def test_submit_proposal_replays_idempotently_from_mongo_without_checkpoint(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    d1 = _future_day(2)
    dt_10 = datetime(d1.year, d1.month, d1.day, 10, 0, tzinfo=TZ)
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-dig")
    msgs = [
        HumanMessage("Đặt sơn gel 10h"),
        _appt_msg([{"source_tool": "parse_time", "result": {
            "status": "valid", "purpose": "booking_slot",
            "iso": dt_10.isoformat(), "date": d1.isoformat(), "time": "10:00", "spoken": "10 giờ sáng",
        }}], turn_id="turn-dig"),
        _svc_msg([{"source_tool": "get_service", "result": {"service": {"id": ids["Sơn gel"], "name": "Sơn gel"}}}], turn_id="turn-dig"),
    ]
    c1, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-dig", turn_id="turn-dig", asked_at=now,
        holder=holder, messages=msgs,
        kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c1["status"] == "proposed"

    # Re-calling submit_proposal in the same turn recovers the exact Mongo proposal idempotently
    c2, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-dig", turn_id="turn-dig", asked_at=now,
        holder=holder, messages=msgs,
        kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c2["status"] == "proposed" and c2["proposal_id"] == c1["proposal_id"]
    found = await ProposalService(test_db).find_by_commit_turn(user, thread_id="th-dig", turn_id="turn-dig")
    assert found is not None and str(found.id) == c1["proposal_id"]


@pytest.mark.asyncio
async def test_replay_after_approved_cancel_and_move_returns_proposal_closed_before_mutable_checks(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    d1 = _future_day(2)
    dt_10 = datetime(d1.year, d1.month, d1.day, 10, 0, tzinfo=TZ)
    dt_12 = datetime(d1.year, d1.month, d1.day, 12, 0, tzinfo=TZ)
    appts = AppointmentService(test_db)
    proposals = ProposalService(test_db)

    # (a) propose_cancel(A): pending replay -> proposed; after approve (A cancelled) -> proposal_closed, NOT unverified_target
    a_cancel = await appts.create(user, dt_10, None, service_ids=[ids["Sơn gel"]])
    holder_can = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-rep-can")
    msgs_can = [
        HumanMessage("Hủy lịch sơn gel"),
        _appt_msg([{"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(a_cancel.id)}}}], turn_id="t-can"),
    ]
    c_can, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-rep-can", turn_id="t-can", asked_at=now,
        holder=holder_can, messages=msgs_can,
        kind="cancel", target_id=str(a_cancel.id),
    )
    assert c_can["status"] == "proposed"

    c_can_pend, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-rep-can", turn_id="t-can", asked_at=now,
        holder=holder_can, messages=msgs_can,
        kind="cancel", target_id=str(a_cancel.id),
    )
    assert c_can_pend["status"] == "proposed" and c_can_pend["proposal_id"] == c_can["proposal_id"]

    res_can = await proposals.approve(user, c_can["proposal_id"], thread_id="th-rep-can", turn_at=now + timedelta(seconds=2))
    assert res_can.outcome == "approved"

    c_can_closed, a_can_closed = await submit_proposal(
        db=test_db, user=user, thread_id="th-rep-can", turn_id="t-can", asked_at=now,
        holder=holder_can, messages=msgs_can,
        kind="cancel", target_id=str(a_cancel.id),
    )
    assert c_can_closed["error"] == "proposal_closed" and c_can_closed["status"] == "approved"
    assert a_can_closed["status"] == "refused"

    # (b) propose_move(A -> 12:00): after approval -> proposal_closed (NOT unverified_target or same_time)
    a_move = await appts.create(user, dt_10, None, service_ids=[ids["Cắt tóc nữ"]])
    holder_mv = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-rep-mv")
    msgs_mv = [
        HumanMessage("Dời cắt tóc sang 12h"),
        _appt_msg([
            {"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(a_move.id)}}},
            {"source_tool": "parse_time", "result": {
                "status": "valid", "purpose": "booking_slot",
                "iso": dt_12.isoformat(), "date": d1.isoformat(), "time": "12:00", "spoken": "12 giờ trưa",
            }},
        ], turn_id="t-mv"),
    ]
    c_mv, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-rep-mv", turn_id="t-mv", asked_at=now,
        holder=holder_mv, messages=msgs_mv,
        kind="move", target_id=str(a_move.id), start_at=dt_12.isoformat(), service_ids=[],
    )
    assert c_mv["status"] == "proposed"

    res_mv = await proposals.approve(user, c_mv["proposal_id"], thread_id="th-rep-mv", turn_at=now + timedelta(seconds=2))
    assert res_mv.outcome == "approved"
    # Even if target_id still pointed to a booked appointment at 12:00 (same_time check), by_commit_turn wins
    await test_db.appointments.update_one({"_id": a_move.id}, {"$set": {"status": "booked", "start_at": dt_12}})

    c_mv_closed, a_mv_closed = await submit_proposal(
        db=test_db, user=user, thread_id="th-rep-mv", turn_id="t-mv", asked_at=now,
        holder=holder_mv, messages=msgs_mv,
        kind="move", target_id=str(a_move.id), start_at=dt_12.isoformat(), service_ids=[],
    )
    assert c_mv_closed["error"] == "proposal_closed" and c_mv_closed["status"] == "approved"
    assert a_mv_closed["status"] == "refused"

    # (c) Service deactivated after Card #1 + queued #2 created: pending replay still resolves service name;
    #     after expiry, replay returns proposal_closed (NOT unknown_service)
    dt_14 = datetime(d1.year, d1.month, d1.day, 14, 0, tzinfo=TZ)
    dt_16 = datetime(d1.year, d1.month, d1.day, 16, 0, tzinfo=TZ)
    holder_svc = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-rep-svc")
    msgs_svc = [
        HumanMessage("Đặt sơn gel 14h và 16h"),
        _appt_msg([
            {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_14.isoformat(), "date": d1.isoformat(), "time": "14:00", "spoken": "2 giờ chiều"}},
            {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_16.isoformat(), "date": d1.isoformat(), "time": "16:00", "spoken": "4 giờ chiều"}},
        ], turn_id="t-svc"),
        _svc_msg([{"source_tool": "get_service", "result": {"service": {"id": ids["Sơn gel"], "name": "Sơn gel"}}}], turn_id="t-svc"),
    ]
    c_s1, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-rep-svc", turn_id="t-svc", asked_at=now,
        holder=holder_svc, messages=msgs_svc,
        kind="book", start_at=dt_14.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    c_s2, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-rep-svc", turn_id="t-svc", asked_at=now,
        holder=holder_svc, messages=msgs_svc,
        kind="book", start_at=dt_16.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c_s1["status"] == "proposed" and c_s2["status"] == "queued"

    await test_db.services.update_one({"name": "Sơn gel"}, {"$set": {"active": False}})
    c_s1_pend, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-rep-svc", turn_id="t-svc", asked_at=now,
        holder=holder_svc, messages=msgs_svc,
        kind="book", start_at=dt_14.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c_s1_pend["status"] == "proposed" and c_s1_pend["services"] == ["Sơn gel"]
    c_s2_pend, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-rep-svc", turn_id="t-svc", asked_at=now,
        holder=holder_svc, messages=msgs_svc,
        kind="book", start_at=dt_16.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c_s2_pend["status"] == "queued" and c_s2_pend["services"] == ["Sơn gel"]

    await test_db.proposals.update_one({"thread_id": "th-rep-svc"}, {"$set": {"expires_at": now - timedelta(minutes=1)}})
    c_s2_exp, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-rep-svc", turn_id="t-svc", asked_at=now,
        holder=holder_svc, messages=msgs_svc,
        kind="book", start_at=dt_16.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c_s2_exp["error"] == "proposal_closed" and c_s2_exp["status"] == "expired"


@pytest.mark.asyncio
async def test_move_overlapping_freed_own_and_other_customer_returns_slot_taken(test_db):
    user = await a_user(test_db)
    other = await a_user(test_db, phone="0988776655")
    ids = await seed_mock_catalogue(test_db)
    await ShopService(test_db).set_hours("08:00", "19:00", [0])
    now = to_local(now_utc())
    mon = _next_weekday(now.date(), 0)
    appts = AppointmentService(test_db)

    a_own = await appts.create(
        user, datetime(mon.year, mon.month, mon.day, 14, 0, tzinfo=TZ), None, service_ids=[ids["Sơn gel"]]
    )
    b_move = await appts.create(
        user, datetime(mon.year, mon.month, mon.day, 17, 0, tzinfo=TZ), None, service_ids=[ids["Cắt tóc nữ"]]
    )
    await appts.create(
        other, datetime(mon.year, mon.month, mon.day, 15, 0, tzinfo=TZ), None, service_ids=[ids["Sơn gel"]]
    )
    dt_1430 = datetime(mon.year, mon.month, mon.day, 14, 30, tzinfo=TZ)
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-mixed-overlap")

    msgs = [
        HumanMessage("Hủy lịch 2h rồi dời cắt tóc sang 2h30"),
        _appt_msg([
            {"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(a_own.id)}}},
            {"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(b_move.id)}}},
            {"source_tool": "parse_time", "result": {
                "status": "valid", "purpose": "booking_slot",
                "iso": dt_1430.isoformat(), "date": mon.isoformat(), "time": "14:30", "spoken": "2 giờ 30 chiều",
            }},
        ]),
    ]

    c_can, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-mixed-overlap", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="cancel", target_id=str(a_own.id),
    )
    assert c_can["status"] == "proposed"

    c_mv, a_mv = await submit_proposal(
        db=test_db, user=user, thread_id="th-mixed-overlap", turn_id="turn-1", asked_at=now,
        holder=holder, messages=msgs,
        kind="move", target_id=str(b_move.id), start_at=dt_1430.isoformat(), service_ids=[],
    )
    assert c_mv["error"] == "slot_taken"
    assert c_mv["nearest"]
    assert a_mv["status"] == "refused" and a_mv["reason"] == "slot_taken"
    assert a_mv["nearest"] == c_mv["nearest"]


@pytest.mark.asyncio
async def test_check_4b_and_strict_grounding_rules(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    await ShopService(test_db).set_hours("08:00", "19:00", [])
    now = to_local(now_utc())
    d1 = _future_day(2)
    dt_10 = datetime(d1.year, d1.month, d1.day, 10, 0, tzinfo=TZ)
    dt_14 = datetime(d1.year, d1.month, d1.day, 14, 0, tzinfo=TZ)
    dt_16 = datetime(d1.year, d1.month, d1.day, 16, 0, tzinfo=TZ)
    appts = AppointmentService(test_db)
    appt = await appts.create(user, dt_16, None, service_ids=[ids["Cắt tóc nam"]])

    pt_10 = _appt_msg([{"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_10.isoformat(), "date": d1.isoformat(), "time": "10:00", "spoken": "10 giờ"}}], turn_id="t1")
    pt_14 = _appt_msg([
        {"source_tool": "resolve_target", "result": {"target": {"appointment_id": str(appt.id)}}},
        {"source_tool": "parse_time", "result": {"status": "valid", "purpose": "booking_slot", "iso": dt_14.isoformat(), "date": d1.isoformat(), "time": "14:00", "spoken": "2 giờ chiều"}},
    ], turn_id="t1")

    # 1) 1-hit partial search_services and multi-hit search_services(status="ok") do NOT auto-ground
    svc_partial = _svc_msg([{"source_tool": "search_services", "result": {"services": [{"id": ids["Sơn gel"], "name": "Sơn gel", "match_type": "partial"}]}}], turn_id="t1", purpose="book")
    c_p, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-1", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-1"),
        messages=[HumanMessage("gel 10h"), pt_10, svc_partial],
        kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c_p["error"] == "unverified_service"

    svc_multi_ok = _svc_msg([{"source_tool": "search_services", "result": {"services": [
        {"id": ids["Sơn gel"], "name": "Sơn gel", "match_type": "full"},
        {"id": ids["Sơn thường"], "name": "Sơn thường", "match_type": "full"},
    ]}}], turn_id="t1", status="ok", purpose="book")
    c_m, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-2", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-2"),
        messages=[HumanMessage("sơn 10h"), pt_10, svc_multi_ok],
        kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c_m["error"] == "unverified_service"

    # 2) purpose="book" returning list_services with status="ok" (0 grounded rows) -> service_needs_clarification + question_fields=["service"]
    svc_list_book = _svc_msg([{"source_tool": "list_services", "result": {"services": [{"id": ids["Sơn gel"], "name": "Sơn gel"}]}}], turn_id="t1", status="ok", purpose="book")
    c_vague, a_vague = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-3", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-3"),
        messages=[HumanMessage("làm móng 10h"), pt_10, svc_list_book],
        kind="book", start_at=dt_10.isoformat(), service_ids=[],
    )
    assert c_vague["error"] == "service_needs_clarification"
    assert a_vague["status"] == "refused" and a_vague["reason"] == "service_needs_clarification"
    assert a_vague["question_fields"] == ["service"]

    # 3) Mixed single call: 1 grounded service + need_info(["service"]) -> sids=[] refused, sids=[grounded] proposed
    svc_mixed = _svc_msg(
        [{"source_tool": "search_services", "result": {"services": [{"id": ids["Sơn gel"], "name": "Sơn gel", "match_type": "full"}]}}],
        turn_id="t1", status="need_info", purpose="book", question_fields=["service"],
    )
    c_mix_empty, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-4", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-4"),
        messages=[HumanMessage("sơn gel và làm móng"), pt_10, svc_mixed],
        kind="book", start_at=dt_10.isoformat(), service_ids=[],
    )
    assert c_mix_empty["error"] == "service_needs_clarification"
    c_mix_ok, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-4", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-4"),
        messages=[HumanMessage("sơn gel và làm móng"), pt_10, svc_mixed],
        kind="book", start_at=dt_10.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    assert c_mix_ok["status"] == "proposed"

    # 4) purpose="change_service" with list/need_info blocks propose_move(sids=[])
    svc_chg = _svc_msg([{"source_tool": "list_services", "result": {"services": []}}], turn_id="t1", status="ok", purpose="change_service")
    c_chg, a_chg = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-5", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-5"),
        messages=[HumanMessage("đổi sang làm móng 14h"), pt_14, svc_chg],
        kind="move", target_id=str(appt.id), start_at=dt_14.isoformat(), service_ids=[],
    )
    assert c_chg["error"] == "service_needs_clarification" and a_chg["question_fields"] == ["service"]

    # 5) Move isolation (Review Focus #3): purpose="book" need_info OR error does NOT block ready propose_move(sids=[])
    svc_book_ni = _svc_msg([], turn_id="t1", status="need_info", purpose="book", question_fields=["service"])
    svc_book_err = ToolMessage(
        content="{}", name="service_task", tool_call_id="c-err", status="error",
        artifact={"turn_id": "t1", "domain": "service", "purpose": "book", "error": "timeout"},
    )
    c_mv_ok, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-6", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-6"),
        messages=[HumanMessage("dời lịch sang 14h và đặt làm móng"), pt_14, svc_book_ni, svc_book_err],
        kind="move", target_id=str(appt.id), start_at=dt_14.isoformat(), service_ids=[],
    )
    assert c_mv_ok["status"] == "proposed"

    # 6) Inquiry isolation (Review Focus #4): purpose="inquiry" ok/need_info/error NEVER blocks book/move(sids=[])
    svc_inq_ni = _svc_msg([], turn_id="t1", status="need_info", purpose="inquiry", question_fields=["service"])
    svc_inq_err = ToolMessage(
        content="{}", name="service_task", tool_call_id="c-ierr", status="error",
        artifact={"turn_id": "t1", "domain": "service", "purpose": "inquiry", "error": "timeout"},
    )
    c_inq_ok, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-7", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-7"),
        messages=[HumanMessage("10h đặt lịch + hỏi bảng giá"), pt_10, svc_inq_ni, svc_inq_err],
        kind="book", start_at=dt_10.isoformat(), service_ids=[],
    )
    assert c_inq_ok["status"] == "proposed"

    # 7) Legacy artifact (purpose=None, Review Focus #2): need_info(["service"]) blocks, status="ok" list does not
    svc_leg_ni = _svc_msg([], turn_id="t1", status="need_info", question_fields=["service"])
    c_leg_ni, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-8", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-8"),
        messages=[HumanMessage("làm móng"), pt_10, svc_leg_ni],
        kind="book", start_at=dt_10.isoformat(), service_ids=[],
    )
    assert c_leg_ni["error"] == "service_needs_clarification"

    svc_leg_ok = _svc_msg([{"source_tool": "list_services", "result": {"services": []}}], turn_id="t1", status="ok")
    c_leg_ok, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-9", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-9"),
        messages=[HumanMessage("10h"), pt_10, svc_leg_ok],
        kind="book", start_at=dt_10.isoformat(), service_ids=[],
    )
    assert c_leg_ok["status"] == "proposed"

    # 8) Errored service_task(purpose="book") -> service_lookup_failed; bad_args (artifact=None) ignored
    bad_args_msg = ToolMessage(content='{"error_code":"bad_args"}', name="service_task", tool_call_id="c-ba", status="error")
    c_ba_ok, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-10", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-10"),
        messages=[HumanMessage("10h"), pt_10, bad_args_msg],
        kind="book", start_at=dt_10.isoformat(), service_ids=[],
    )
    assert c_ba_ok["status"] == "proposed"

    c_err, _ = await submit_proposal(
        db=test_db, user=user, thread_id="th-4b-11", turn_id="t1", asked_at=now,
        holder=SnapshotHolder(test_db, user, asked_at=now, thread_id="th-4b-11"),
        messages=[HumanMessage("làm móng 10h"), pt_10, svc_book_err],
        kind="book", start_at=dt_10.isoformat(), service_ids=[],
    )
    assert c_err["error"] == "service_lookup_failed"
