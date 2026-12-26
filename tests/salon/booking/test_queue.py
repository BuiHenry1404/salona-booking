"""Tests for MongoDB-backed queue promotion, re-time revision construction, and drop notices."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from bson import ObjectId
from pydantic import TypeAdapter

from app.agents.salon.booking.contracts import RetimeRevision
from app.agents.salon.booking.queue import (
    RETIME_TTL,
    build_retime_revision,
    missing_fields,
    promote_next_requests,
)
from app.agents.salon.orchestrator.decide import apply_decision, decide_and_advance
from app.agents.salon.shared.context import SnapshotHolder, pending_view
from app.agents.salon.shared.ledger import TurnLedger
from app.core.clock import TZ, ensure_aware, now_utc
from app.services.appointment import AppointmentService
from app.services.proposal import ProposalService
from app.services.proposal_validator import ProposalValidator
from tests.salon.subagents import (
    a_user,
    default_hours,
    moment,
    seed_services,
    tomorrow_at,
)

ASKED_AT = datetime.fromisoformat("2026-11-26T09:30:00+07:00")
DAY = {"iso": "2026-11-27", "spoken": "Thứ Sáu 27/11"}
HELD = {"iso": "2026-11-27T15:00:00+07:00", "spoken": "Thứ Sáu 27/11, 3 giờ chiều"}
PREVIOUS = {"iso": "2026-11-27T08:00:00+07:00", "spoken": "Thứ Sáu 27/11, 8 giờ sáng"}
TARGET_ID = "674412ca75e5000660000001"


@pytest.fixture
async def ids(test_db):
    await default_hours(test_db)
    return await seed_services(test_db)


@pytest.fixture
async def scope(test_db, ids):
    user = await a_user(test_db)
    asked_at = now_utc() + timedelta(seconds=2)
    holder = SnapshotHolder(test_db, user, thread_id="main", asked_at=asked_at)
    return {"db": test_db, "user": user, "thread_id": "main", "asked_at": asked_at, "holder": holder}


def _req(ids, name: str, hour: int | None, *, kind: str = "book", target=None, expires_at: datetime | None = None):
    held = moment(tomorrow_at(hour)) if hour is not None else None
    return {
        "intent_id": name,
        "kind": kind,
        "service_ids": [ids["Sơn gel"]] if kind == "book" else [],
        "service_wanted": kind == "book",
        "day": {"iso": tomorrow_at(11).date().isoformat(), "spoken": "ngày mai"},
        "held": None if kind == "cancel" else held,
        "target_id": str(target.id) if target else None,
        "previous_at": moment(target.start_at) if target else None,
        "asks": [],
        "opened_turn_id": "original",
        "progress_turn_id": "original",
        "expires_at": (expires_at or (now_utc() + RETIME_TTL)).isoformat(),
    }


async def _create_card(scope, first: dict, *queue: dict, commit_turn_id: str = "t-create"):
    checked = await ProposalValidator(scope["db"]).validate(scope["user"], first, asked_at=scope["asked_at"])
    assert checked["status"] == "valid", checked
    recovery = {
        "request": {**first, "next_requests": list(queue)},
        "commit_turn_id": commit_turn_id,
        "dropped_reported": False,
    }
    prop = await ProposalService(scope["db"]).create_from_intent(
        scope["user"],
        thread_id=scope["thread_id"],
        intent=first,
        validated=checked,
        recovery=recovery,
        asked_at=scope["asked_at"],
    )
    scope["holder"].mark_stale()
    return prop


async def _run_decision(scope, proposal_id: str, label: str, change=None, *, turn_id: str = "decision", asked_at=None):
    at = asked_at or (scope["asked_at"] + timedelta(seconds=5))
    ledger = TurnLedger(scope["db"])
    await ledger.start(
        turn_id=turn_id, thread_id=scope["thread_id"], user_id=str(scope["user"].id),
        asked_at=at, kind="button",
    )
    return await decide_and_advance(
        scope["db"],
        scope["user"],
        proposal_id=proposal_id,
        label=label,
        change=change,
        thread_id=scope["thread_id"],
        holder=scope["holder"],
        asked_at=at,
        ledger=ledger,
        turn_id=turn_id,
    )


def test_missing_fields_derives_required_fields():
    base = {
        "intent_id": "x", "kind": "book", "service_ids": ["prior"], "service_wanted": True,
        "day": DAY, "held": HELD, "target_id": None, "previous_at": None, "asks": [],
    }
    assert missing_fields({**base, "service_ids": [], "day": None, "held": None}) == ["service", "day"]
    assert missing_fields({**base, "service_ids": [], "held": None}) == ["service", "time"]
    assert missing_fields({**base, "service_ids": [], "service_wanted": False}) == []
    assert missing_fields({**base, "kind": "move", "day": None, "held": None}) == ["which_appointment", "day"]
    assert missing_fields({**base, "kind": "move", "target_id": TARGET_ID, "previous_at": PREVIOUS, "service_ids": [], "asks": ["service"]}) == ["service"]
    assert missing_fields({**base, "kind": "cancel", "held": None}) == ["which_appointment"]
    assert missing_fields({**base, "kind": "cancel", "target_id": TARGET_ID, "previous_at": PREVIOUS, "held": None}) == []


def test_build_retime_revision_handles_tz_and_nullable_services():
    prop = SimpleNamespace(
        id=ObjectId("674412ca75e5000660000099"),
        kind="move",
        status="superseded",
        start_at=datetime.fromisoformat(HELD["iso"]),
        service_ids=None,
        appointment_id=TARGET_ID,
        target_snapshot=SimpleNamespace(start_at=datetime(2026, 11, 27, 8, 0, tzinfo=TZ)),
    )
    doc = build_retime_revision(prop, [], expires_at=ASKED_AT + RETIME_TTL)
    as_dict = doc.to_context_dict()
    TypeAdapter(RetimeRevision).validate_python(as_dict)
    assert doc.service_ids == []
    assert doc.day == "2026-11-27"
    assert doc.target_id == TARGET_ID
    assert isinstance(doc.expires_at, datetime)

    cancel_prop = SimpleNamespace(id=ObjectId(), kind="cancel", start_at=datetime.fromisoformat(HELD["iso"]), service_ids=[], appointment_id=TARGET_ID, target_snapshot=None)
    with pytest.raises(ValueError):
        build_retime_revision(cancel_prop, [], expires_at=ASKED_AT + RETIME_TTL)


@pytest.mark.parametrize("cut_after_next", [False, True])
async def test_promote_next_requests_crash_replay_is_idempotent(scope, ids, cut_after_next):
    first = await _create_card(scope, _req(ids, "one", 10), _req(ids, "two", 14), _req(ids, "three", 16))
    dec_at = scope["asked_at"] + timedelta(seconds=5)
    ledger = TurnLedger(scope["db"])
    await ledger.start(turn_id="approved", thread_id="main", user_id=str(scope["user"].id), asked_at=dec_at, kind="button")
    outcome = await apply_decision(
        scope["db"], scope["user"], pending=pending_view(first), label="approve",
        ledger=ledger, turn_id="approved", thread_id="main", asked_at=dec_at, require_pending=True,
    )
    assert outcome.outcome == "approved"
    closed = await ProposalService(scope["db"]).get(scope["user"], str(first.id), thread_id="main")

    if cut_after_next:
        first_promo = await promote_next_requests(
            scope["db"], scope["user"], thread_id="main", proposal=closed,
            outcome=outcome, asked_at=dec_at, holder=scope["holder"], ledger=ledger, turn_id="approved",
        )
        assert first_promo.next_proposal is not None and first_promo.next_proposal.intent_id == "two"

    for _ in range(2):
        promo = await promote_next_requests(
            scope["db"], scope["user"], thread_id="main", proposal=closed,
            outcome=outcome, asked_at=dec_at, holder=scope["holder"], ledger=ledger, turn_id="approved",
        )
        assert promo.next_proposal is not None
        assert promo.next_proposal.intent_id == "two"
        assert promo.next_proposal.status == "pending"
        assert len(promo.next_proposal.recovery.request["next_requests"]) == 1
    assert await scope["db"].appointments.count_documents({}) == 1
    assert await scope["db"].proposals.count_documents({}) == 2


async def test_promote_recovers_skipped_failure_on_crash_replay_even_if_slot_later_frees(scope, ids):
    """2-pass replay: item_A fails (slot_taken), item_B is promoted, crash before ledger.set_decision.
    Even if item_A's slot is freed before replay, replay detects item_B via Pass 1 (no PendingProposalConflict)
    and never overwrites item_B."""
    appts = AppointmentService(scope["db"])
    other = await a_user(scope["db"], phone="0987654321")
    blocker = await appts.create(other, tomorrow_at(14), None)

    card = await _create_card(scope, _req(ids, "one", 10), _req(ids, "item_A", 14), _req(ids, "item_B", 16))
    dec_at = scope["asked_at"] + timedelta(seconds=5)
    ledger = TurnLedger(scope["db"])
    await ledger.start(turn_id="t-crash", thread_id="main", user_id=str(scope["user"].id), asked_at=dec_at, kind="button")
    outcome = await apply_decision(
        scope["db"], scope["user"], pending=pending_view(card), label="reject",
        ledger=ledger, turn_id="t-crash", thread_id="main", asked_at=dec_at, require_pending=True,
    )
    closed = await ProposalService(scope["db"]).get(scope["user"], str(card.id), thread_id="main")

    # Simulate first pass creating item_B, then simulate crash before ledger.set_decision recorded promotion_failures
    promo1 = await promote_next_requests(
        scope["db"], scope["user"], thread_id="main", proposal=closed,
        outcome=outcome, asked_at=dec_at, holder=scope["holder"], ledger=ledger, turn_id="t-crash",
    )
    assert promo1.next_proposal.intent_id == "item_B"
    assert len(promo1.failures) == 1 and promo1.failures[0].reason == "slot_taken"

    # Wipe promotion_failures from ledger to simulate crash before ledger update
    await ledger.set_decision("t-crash", outcome)
    # Replay while blocker still exists -> recovers promotion_failure onto ledger without duplicating item_B
    promo_replay = await promote_next_requests(
        scope["db"], scope["user"], thread_id="main", proposal=closed,
        outcome=outcome, asked_at=dec_at, holder=scope["holder"], ledger=ledger, turn_id="t-crash",
    )
    assert promo_replay.next_proposal.id == promo1.next_proposal.id
    assert len(promo_replay.failures) == 1
    saved = await ledger.record("t-crash")
    assert len(saved.decision.promotion_failures) == 1

    # Even if blocker is now cancelled and we replay again -> Pass 1 sees item_B pending, NEVER tries to insert item_A!
    await appts.cancel(other, str(blocker.id))
    promo_replay2 = await promote_next_requests(
        scope["db"], scope["user"], thread_id="main", proposal=closed,
        outcome=saved.decision, asked_at=dec_at, holder=scope["holder"], ledger=ledger, turn_id="t-crash",
    )
    assert promo_replay2.next_proposal.id == promo1.next_proposal.id
    assert await scope["db"].proposals.count_documents({}) == 2


async def test_promote_refreshes_deadline_after_long_change_time_sequence(scope, ids):
    """Queued item whose original T1+30m timestamp has passed must STILL be promoted with fresh asked_at+30m."""
    old_exp = scope["asked_at"] - timedelta(minutes=5)
    card = await _create_card(
        scope,
        _req(ids, "one", 10),
        _req(ids, "two-bad", None, expires_at=old_exp),
        _req(ids, "three", 14, expires_at=old_exp),
        _req(ids, "four", 16, expires_at=old_exp),
    )
    dec_at = scope["asked_at"] + timedelta(seconds=5)
    res = await _run_decision(scope, str(card.id), "reject", asked_at=dec_at)
    assert res.status == "decided"
    assert res.next_proposal is not None and res.next_proposal.intent_id == "three"
    assert len(res.outcome.promotion_failures) == 1
    assert res.outcome.promotion_failures[0].reason == "missing_time"
    expected_exp = (ensure_aware(dec_at) + RETIME_TTL).isoformat()
    assert res.next_proposal.recovery.request["expires_at"] == expected_exp


async def test_promote_does_not_repromote_once_promoted_item_already_closed(scope, ids):
    card = await _create_card(scope, _req(ids, "one", 10), _req(ids, "two", 14))
    res1 = await _run_decision(scope, str(card.id), "approve", turn_id="dec-1")
    assert res1.next_proposal is not None and res1.next_proposal.intent_id == "two"
    # Close Card #2 in a later turn
    await ProposalService(scope["db"]).reject(scope["user"], str(res1.next_proposal.id), thread_id="main")
    # Replaying old turn dec-1 must NOT re-promote "two"
    closed1 = await ProposalService(scope["db"]).get(scope["user"], str(card.id), thread_id="main")
    replay = await promote_next_requests(
        scope["db"], scope["user"], thread_id="main", proposal=closed1,
        outcome=res1.outcome, asked_at=scope["asked_at"] + timedelta(seconds=5),
        holder=scope["holder"], ledger=TurnLedger(scope["db"]), turn_id="dec-1",
    )
    assert replay.next_proposal is None
    assert await scope["db"].proposals.count_documents({}) == 2


async def test_slot_taken_stores_retime_revision_carrying_queue_and_non_slot_taken_promotes(scope, ids):
    # (a) slot_taken preserves queue on retime_revision in MongoDB
    card = await _create_card(scope, _req(ids, "one", 10), _req(ids, "two", 14))
    other = await a_user(scope["db"], phone="0987654321")
    await AppointmentService(scope["db"]).create(other, tomorrow_at(10), None)
    res = await _run_decision(scope, str(card.id), "approve", turn_id="dec-taken")
    assert res.status == "decided"
    assert res.outcome.outcome == "failed" and res.outcome.reason == "slot_taken"
    assert res.next_proposal is None
    rev = await ProposalService(scope["db"]).active_retime_revision(
        scope["user"], thread_id="main", now=scope["asked_at"] + timedelta(seconds=5),
    )
    assert rev is not None and rev.source_proposal_id == str(card.id)
    assert len(rev.next_requests) == 1 and rev.next_requests[0]["intent_id"] == "two"

    # (b) non-slot_taken failure (TARGET_CHANGED) promotes queue instead of creating retime_revision
    appts = AppointmentService(scope["db"])
    target = await appts.create(scope["user"], tomorrow_at(9), None, service_ids=[ids["Sơn gel"]])
    move_card = await _create_card(
        scope, _req(ids, "mv-1", 12, kind="move", target=target), _req(ids, "next", 16), commit_turn_id="t-mv",
    )
    await appts.reschedule(scope["user"], str(target.id), tomorrow_at(11), None)
    res2 = await _run_decision(scope, str(move_card.id), "approve", turn_id="dec-changed", asked_at=scope["asked_at"] + timedelta(seconds=20))
    assert res2.outcome.outcome == "failed" and res2.outcome.reason is None
    assert res2.next_proposal is not None and res2.next_proposal.intent_id == "next"


async def test_simultaneous_decisions_and_cancel_cannot_change_time(scope, ids):
    card = await _create_card(scope, _req(ids, "one", 10))
    results = await asyncio.gather(*(
        _run_decision(scope, str(card.id), "approve", turn_id=name) for name in ("typed", "button")
    ))
    assert sorted(r.status for r in results) == ["decided", "stale"]
    assert await scope["db"].appointments.count_documents({}) == 1
    assert await scope["db"].salon_turns.count_documents({"decision.outcome": "approved"}) == 1

    target = await AppointmentService(scope["db"]).create(scope["user"], tomorrow_at(9), None)
    cancel_card = await _create_card(
        scope, _req(ids, "can-1", None, kind="cancel", target=target), commit_turn_id="t-can",
    )
    res_bad = await _run_decision(scope, str(cancel_card.id), "change", "time", turn_id="dec-bad")
    assert res_bad.status == "invalid_action"
    assert (await ProposalService(scope["db"]).get(scope["user"], str(cancel_card.id), thread_id="main")).status == "pending"
    assert await scope["db"].salon_turns.count_documents({"turn_id": "dec-bad", "decision": {"$ne": None}}) == 0


async def test_promote_replay_after_all_items_failed_does_not_create_contradictory_proposal(scope, ids):
    other = await a_user(scope["db"], phone="0987654321")
    blocker = await AppointmentService(scope["db"]).create(other, tomorrow_at(14), None)
    card = await _create_card(scope, _req(ids, "one", 10), _req(ids, "blocked-two", 14))
    res = await _run_decision(scope, str(card.id), "approve", turn_id="dec-all-fail")
    assert res.next_proposal is None
    assert len(res.outcome.promotion_failures) == 1
    assert await scope["db"].proposals.count_documents({"status": "pending"}) == 0

    # Blocker disappears before crash replay — replay must keep persisted failure, NOT mint a new card
    await AppointmentService(scope["db"]).cancel(other, str(blocker.id))
    closed = await ProposalService(scope["db"]).get(scope["user"], str(card.id), thread_id="main")
    replay = await promote_next_requests(
        scope["db"], scope["user"], thread_id="main", proposal=closed,
        outcome=res.outcome, asked_at=scope["asked_at"] + timedelta(seconds=10),
        holder=scope["holder"], ledger=TurnLedger(scope["db"]), turn_id="dec-all-fail",
    )
    assert replay.next_proposal is None
    assert len(replay.failures) == 1
    assert await scope["db"].proposals.count_documents({"status": "pending"}) == 0
