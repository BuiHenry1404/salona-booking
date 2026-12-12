"""TDD cho `app/agents/salon/orchestrator/decide.py` — `apply_decision()` (cổng ghi
duy nhất, một transaction cho ghi lịch + ledger) và `decide_and_advance()`."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest

from app.agents.salon.orchestrator.decide import apply_decision, decide_and_advance
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.ledger import TurnLedger
from app.agents.salon.shared.schemas import Moment, PendingView
from app.agents.salon.shared.templates import button_reply
from app.core.clock import TZ, now_utc, to_local
from app.core.vi_format import format_vi_datetime
from app.services.appointment import AppointmentService
from app.services.auth import AuthService
from app.services.proposal import PROPOSAL_MAX_AGE_MINUTES, ProposalService
from app.services.proposal_validator import ProposalValidator
from tests.proposal_fixtures import prepare_proposal
from tests.salon.subagents import default_hours, seed_services


async def a_user(db, phone="0912345678", name="Chị Lan"):
    return await AuthService(db).create_user(phone, "matkhau123", name)


def tomorrow_at(hour, minute=0):
    local = datetime.now(TZ) + timedelta(days=1)
    return local.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _moment(dt: datetime) -> Moment:
    return Moment(iso=to_local(dt).isoformat(), spoken=format_vi_datetime(dt))


def _pending_view(proposal) -> PendingView:
    return PendingView(
        id=str(proposal.id),
        kind=proposal.kind,
        at=_moment(proposal.start_at),
        expires_at=proposal.expires_at,
        target_id=proposal.appointment_id,
        service_ids=list(proposal.service_ids or []),
        unclear_count=proposal.unclear_count,
    )


async def _turn(db, *, asked_at=None, thread_id="main", user_id="unused", kind="typed"):
    """Mở một lượt ledger cho `apply_decision` ghi quyết định vào."""
    ledger = TurnLedger(db)
    turn_id = str(uuid.uuid4())
    asked_at = asked_at or now_utc()
    await ledger.start(
        turn_id=turn_id, user_id=user_id, thread_id=thread_id, asked_at=asked_at, kind=kind,
    )
    return ledger, turn_id, asked_at


def later(asked_at=None):
    """Mốc của LƯỢT SAU (approve chỉ hợp lệ ở lượt sau lượt đề xuất)."""
    base = asked_at or now_utc()
    return base + timedelta(seconds=5)


# ---------------------------------------------------------------------------
# apply_decision()
# ---------------------------------------------------------------------------


async def test_approve_books_and_records_in_one_transaction(test_db):
    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    pending = _pending_view(proposal)
    ledger, turn_id, asked_at = await _turn(test_db)

    outcome = await apply_decision(
        test_db, user, thread_id="main", pending=pending, label="approve", turn_id=turn_id,
        asked_at=later(asked_at), ledger=ledger,
    )

    assert outcome.outcome == "approved"
    assert outcome.appointment_id is not None
    assert await test_db["appointments"].count_documents({"status": "booked"}) == 1
    record = await ledger.record(turn_id)
    assert record.decision is not None and record.decision.outcome == "approved"


async def test_outcome_carries_the_service_ids_of_the_decided_proposal(test_db):
    """Sau khi duyệt, đề xuất hết `pending` (snapshot không còn nó) — câu "đã
    đặt" của kế hoạch đọc dịch vụ từ `PendingOutcome.service_ids`."""
    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    gel_id = "65f1a0000000000000000001"
    pending = _pending_view(proposal).model_copy(update={"service_ids": [gel_id]})
    ledger, turn_id, asked_at = await _turn(test_db)

    outcome = await apply_decision(
        test_db, user, thread_id="main", pending=pending, label="reject", turn_id=turn_id,
        asked_at=later(asked_at), ledger=ledger,
    )

    assert outcome.outcome == "rejected"
    assert outcome.service_ids == [gel_id]
    assert (await ledger.record(turn_id)).decision.service_ids == [gel_id]


async def test_approve_on_taken_slot_is_failed_with_nearest(test_db):
    taker = await a_user(test_db, "0938111222", "Cô Hoa")
    from app.services.appointment import AppointmentService

    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    await AppointmentService(test_db).create(taker, tomorrow_at(15), None)
    pending = _pending_view(proposal)
    ledger, turn_id, asked_at = await _turn(test_db)

    outcome = await apply_decision(
        test_db, user, thread_id="main", pending=pending, label="approve", turn_id=turn_id,
        asked_at=later(asked_at), ledger=ledger,
    )

    assert outcome.outcome == "failed"
    assert outcome.error is not None
    assert 1 <= len(outcome.nearest) <= 3
    raw = await test_db["proposals"].find_one({"_id": proposal.id})
    assert raw["status"] == "failed"
    assert isinstance(raw["retime_revision"]["expires_at"], datetime)
    record = await ledger.record(turn_id)
    assert record.decision.outcome == "failed"


async def test_expired_pending_is_not_approvable(test_db, monkeypatch):
    from app.services import proposal as proposal_module

    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    pending = _pending_view(proposal)
    ledger, turn_id, asked_at = await _turn(test_db)

    future = now_utc() + timedelta(minutes=PROPOSAL_MAX_AGE_MINUTES + 1)
    monkeypatch.setattr(proposal_module, "now_utc", lambda: future)

    outcome = await apply_decision(
        test_db, user, thread_id="main", pending=pending, label="approve", turn_id=turn_id,
        asked_at=future, ledger=ledger,
    )

    assert outcome.outcome == "not_approvable"
    assert outcome.reason == "expired"
    assert await test_db["appointments"].count_documents({}) == 0


async def test_reject_closes_proposal_and_records_rejected(test_db):
    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    pending = _pending_view(proposal)
    ledger, turn_id, asked_at = await _turn(test_db)

    outcome = await apply_decision(
        test_db, user, thread_id="main", pending=pending, label="reject", turn_id=turn_id,
        asked_at=asked_at, ledger=ledger,
    )

    assert outcome.outcome == "rejected"
    assert (await test_db["proposals"].find_one({"_id": proposal.id}))["status"] == "rejected"
    record = await ledger.record(turn_id)
    assert record.decision.outcome == "rejected"


async def test_change_supersedes_proposal_and_records_superseded(test_db):
    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    pending = _pending_view(proposal)
    ledger, turn_id, asked_at = await _turn(test_db)

    outcome = await apply_decision(
        test_db, user, thread_id="main", pending=pending, label="change", turn_id=turn_id,
        asked_at=asked_at, ledger=ledger,
    )

    assert outcome.outcome == "superseded"
    raw = await test_db["proposals"].find_one({"_id": proposal.id})
    assert raw["status"] == "superseded"
    assert isinstance(raw["retime_revision"]["expires_at"], datetime)
    record = await ledger.record(turn_id)
    assert record.decision.outcome == "superseded"


async def test_require_pending_skips_ledger_write_on_not_approvable_race(test_db):
    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    pending = _pending_view(proposal)
    await ProposalService(test_db).reject(user, str(proposal.id), thread_id="main")
    ledger, turn_id, asked_at = await _turn(test_db, user_id=str(user.id), kind="button")

    outcome = await apply_decision(
        test_db, user, thread_id="main", pending=pending, label="approve", turn_id=turn_id,
        asked_at=later(asked_at), ledger=ledger, require_pending=True,
    )
    assert outcome.outcome == "not_approvable"
    assert (await ledger.record(turn_id)).decision is None


async def test_reject_after_already_approved_elsewhere_reports_the_true_state(test_db):
    """Review round 1 #3: nút bấm (hay lượt khác) đã duyệt đề xuất này TRƯỚC
    khi `apply_decision(label="reject")` chạy tới — ledger phải ghi đúng sự
    thật (`approved`), không phải bịa `rejected` theo nhãn."""
    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    pending = _pending_view(proposal)
    await ProposalService(test_db).approve(user, pending.id, thread_id="main", turn_at=later())
    ledger, turn_id, asked_at = await _turn(test_db)

    outcome = await apply_decision(
        test_db, user, thread_id="main", pending=pending, label="reject", turn_id=turn_id,
        asked_at=later(asked_at), ledger=ledger,
    )

    assert outcome.outcome == "approved"
    assert outcome.appointment_id is not None
    assert (await test_db["proposals"].find_one({"_id": proposal.id}))["status"] == "approved"
    record = await ledger.record(turn_id)
    assert record.decision.outcome == "approved"


async def test_approve_sends_deferred_notices_after_commit(test_db, monkeypatch):
    from app.agents.salon.orchestrator import decide as decide_module

    sent: list = []

    async def fake_send_notices(notices):
        sent.append(list(notices))

    monkeypatch.setattr(decide_module, "send_notices", fake_send_notices)

    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    pending = _pending_view(proposal)
    ledger, turn_id, asked_at = await _turn(test_db)

    outcome = await apply_decision(
        test_db, user, thread_id="main", pending=pending, label="approve", turn_id=turn_id,
        asked_at=later(asked_at), ledger=ledger,
    )
    await asyncio.sleep(0)  # để task "shield" của _send_notices chạy xong

    assert outcome.outcome == "approved"
    assert len(sent) == 1
    assert len(sent[0]) == 1


async def test_owner_notice_survives_a_turn_cancelled_right_after_the_commit(
        test_db, monkeypatch):
    """Lượt mới thay lượt này (huỷ task) đúng lúc đang báo chủ tiệm sau khi lịch
    đã commit: lượt dừng, nhưng việc báo tin (trong `asyncio.shield`) vẫn chạy
    xong — chủ tiệm không bỏ lỡ một lịch đã ghi thật."""
    from app.agents.salon.orchestrator import decide as decide_module
    from app.services.appointment import AppointmentService

    started, gate, sent = asyncio.Event(), asyncio.Event(), []

    async def slow_send_notices(notices):
        started.set()
        await gate.wait()
        sent.append(list(notices))

    monkeypatch.setattr(decide_module, "send_notices", slow_send_notices)

    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    ledger, turn_id, asked_at = await _turn(test_db)

    turn = asyncio.create_task(apply_decision(
        test_db, user, thread_id="main", pending=_pending_view(proposal), label="approve", turn_id=turn_id,
        asked_at=later(asked_at), ledger=ledger,
    ))
    await asyncio.wait_for(started.wait(), 5)   # transaction đã commit, đang báo tin
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn

    assert [to_local(a.start_at) for a in await AppointmentService(test_db).upcoming_for(user)] \
        == [tomorrow_at(15)]
    assert sent == []
    gate.set()
    for _ in range(50):
        if sent:
            break
        await asyncio.sleep(0.01)
    assert len(sent) == 1 and len(sent[0]) == 1


async def test_failed_approve_sends_no_notice(test_db, monkeypatch):
    from app.agents.salon.orchestrator import decide as decide_module
    from app.services.appointment import AppointmentService

    sent: list = []

    async def fake_send_notices(notices):
        sent.append(list(notices))

    monkeypatch.setattr(decide_module, "send_notices", fake_send_notices)

    taker = await a_user(test_db, "0938111222", "Cô Hoa")

    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="main")
    await AppointmentService(test_db).create(taker, tomorrow_at(15), None)
    pending = _pending_view(proposal)
    ledger, turn_id, asked_at = await _turn(test_db)

    outcome = await apply_decision(
        test_db, user, thread_id="main", pending=pending, label="approve", turn_id=turn_id,
        asked_at=later(asked_at), ledger=ledger,
    )
    await asyncio.sleep(0)

    assert outcome.outcome == "failed"
    assert sent == []


@pytest.mark.parametrize("concurrent", [True, False])
async def test_threads_approving_the_same_users_slot_have_one_winner(test_db, concurrent):
    user = await a_user(test_db)
    at = tomorrow_at(15)
    validated = {"status": "valid", "kind": "book", "start_at": at.isoformat(),
                 "service_ids": [], "duration_minutes": 90, "target_id": None, "previous_at": None}

    proposals = {thread: await ProposalService(test_db).create_from_intent(
        user, thread_id=thread, intent={"intent_id": "i"}, validated=validated) for thread in ("a", "b")}

    async def approve_in_thread(thread):
        p = proposals[thread]
        ledger, turn_id, asked_at = await _turn(test_db, thread_id=thread)
        return await apply_decision(
            test_db, user, pending=_pending_view(p), label="approve", turn_id=turn_id,
            asked_at=later(asked_at), ledger=ledger, thread_id=thread)

    if concurrent:
        outcomes = await asyncio.gather(approve_in_thread("a"), approve_in_thread("b"))
    else:
        outcomes = [await approve_in_thread("a"), await approve_in_thread("b")]
    assert sorted(o.outcome for o in outcomes) == ["approved", "failed"]
    assert await test_db.proposals.count_documents({"status": "approved"}) == 1
    assert await test_db.proposals.count_documents({"status": "failed"}) == 1
    assert await test_db.appointments.count_documents({}) == 1
    assert (await test_db.appointments.find_one())["duration_minutes"] == 90


@pytest.mark.parametrize("label", ["approve", "reject", "change"])
async def test_decision_does_not_resolve_another_threads_proposal(test_db, label):
    user = await a_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", tomorrow_at(15), thread_id="a")
    ledger, turn_id, asked_at = await _turn(test_db, thread_id="b")
    outcome = await apply_decision(test_db, user, pending=_pending_view(proposal), label=label,
                                   thread_id="b", turn_id=turn_id, ledger=ledger, asked_at=later(asked_at))
    assert outcome.outcome == "not_approvable" and outcome.reason == "not_found"
    assert await test_db.proposals.count_documents({"_id": proposal.id, "status": "pending",
                                                    "unclear_count": 0}) == 1
    assert await test_db.appointments.count_documents({}) == 0


async def test_decide_and_advance_persists_promotion_failures_for_replay(test_db):
    await default_hours(test_db)
    ids = await seed_services(test_db)
    user = await a_user(test_db)
    appts = AppointmentService(test_db)
    a_block = await appts.create(user, tomorrow_at(10), None, service_ids=[ids["Sơn gel"]])
    a_move = await appts.create(user, tomorrow_at(14), None, service_ids=[ids["Sơn gel"]])
    asked_at = now_utc() + timedelta(seconds=1)
    holder = SnapshotHolder(test_db, user, asked_at=asked_at, thread_id="main")

    def _req(name: str, kind: str, *, hour: int | None, target) -> dict:
        at = tomorrow_at(hour) if hour is not None else None
        return {
            "intent_id": name,
            "kind": kind,
            "service_ids": [] if kind in {"move", "cancel"} else [ids["Sơn gel"]],
            "service_wanted": kind == "book",
            "day": {"iso": tomorrow_at(10).date().isoformat(), "spoken": "ngày mai"},
            "held": {"iso": to_local(at).isoformat(), "spoken": format_vi_datetime(at)} if at else None,
            "target_id": str(target.id),
            "previous_at": {"iso": to_local(target.start_at).isoformat(), "spoken": format_vi_datetime(target.start_at)},
            "asks": [],
            "opened_turn_id": "t-prop",
            "progress_turn_id": "t-prop",
            "expires_at": (asked_at + timedelta(minutes=30)).isoformat(),
        }

    first = _req("can-1", "cancel", hour=None, target=a_block)
    checked = await ProposalValidator(test_db).validate(user, first, asked_at=asked_at)
    assert checked["status"] == "valid"
    created = await ProposalService(test_db).create_from_intent(
        user,
        thread_id="main",
        intent=first,
        validated=checked,
        recovery={
            "request": {**first, "next_requests": [_req("mv-dep", "move", hour=10, target=a_move)]},
            "commit_turn_id": "t-prop",
            "dropped_reported": False,
        },
        asked_at=asked_at,
    )
    pid = str(created.id)
    ledger, turn_id, dec_at = await _turn(
        test_db, asked_at=asked_at + timedelta(seconds=5), thread_id="main", user_id=str(user.id), kind="button",
    )

    res = await decide_and_advance(
        test_db,
        user,
        proposal_id=pid,
        label="reject",
        change=None,
        thread_id="main",
        holder=holder,
        asked_at=dec_at,
        ledger=ledger,
        turn_id=turn_id,
    )

    assert res.status == "decided"
    assert res.next_proposal is None
    assert res.outcome is not None
    assert len(res.outcome.promotion_failures) == 1
    assert res.outcome.promotion_failures[0].reason == "slot_taken"
    assert res.outcome.promotion_failures[0].nearest

    saved = await ledger.decision_for_turn(user_id=str(user.id), thread_id="main", turn_id=turn_id)
    assert saved is not None
    assert len(saved.decision.promotion_failures) == 1
    assert saved.decision.promotion_failures[0].reason == "slot_taken"

    today = to_local(dec_at).date()
    direct_reply = button_reply(res.outcome, address="chị Lan", shop_phone=None, today=today)
    replayed_reply = button_reply(saved.decision, address="chị Lan", shop_phone=None, today=today)
    assert direct_reply == replayed_reply
    assert "chưa làm được" in replayed_reply and "còn trống" in replayed_reply
