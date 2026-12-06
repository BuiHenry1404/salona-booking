from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from bson import ObjectId
from pydantic import TypeAdapter

from app.agents.salon.booking import controller as controller_module
from app.agents.salon.booking.contracts import RetimeRevision
from app.agents.salon.booking.controller import (
    BookingIntentController,
    build_retime_revision,
)
from app.agents.salon.shared.schemas import Moment, PendingOutcome
from app.core.clock import TZ

ASKED_AT = datetime.fromisoformat("2026-11-26T09:30:00+07:00")
DAY = {"iso": "2026-11-27", "spoken": "Thứ Sáu 27/11"}
HELD = {"iso": "2026-11-27T15:00:00+07:00", "spoken": "Thứ Sáu 27/11, 3 giờ chiều"}
PREVIOUS = {"iso": "2026-11-27T08:00:00+07:00", "spoken": "Thứ Sáu 27/11, 8 giờ sáng"}
TARGET_ID = "674412ca75e5000660000001"


def _intent(kind="book", **fields):
    return {
        "intent_id": "first",
        "kind": kind,
        "service_ids": ["prior"] if kind == "book" else [],
        "service_wanted": kind == "book",
        "day": DAY,
        "held": HELD,
        "target_id": None,
        "previous_at": None,
        "asks": [],
        "opened_turn_id": "turn-1",
        "progress_turn_id": "turn-1",
        "expires_at": "2026-11-26T09:45:00+07:00",
        "status": "collecting",
        "next_requests": [],
        "blocked_by_proposal_id": None,
        **fields,
    }


def _proposal(*, pid="674412ca75e5000660000099", kind="book", status="approved", service_ids=None, next_requests=(), target_id=None, prev_at=None):
    return SimpleNamespace(
        id=ObjectId(pid),
        kind=kind,
        status=status,
        start_at=datetime.fromisoformat(HELD["iso"]),
        service_ids=service_ids,
        appointment_id=target_id,
        target_snapshot=SimpleNamespace(start_at=prev_at) if prev_at else None,
        updated_at=ASKED_AT,
        recovery=SimpleNamespace(request={"next_requests": list(next_requests)}) if next_requests else None,
    )


def _outcome(pid: str, outcome: str, *, kind="book", reason=None):
    return PendingOutcome(
        outcome=outcome,
        proposal_id=pid,
        kind=kind,
        at=Moment(**HELD),
        reason=reason,
    )


def test_commit_and_turn_facts_helpers_are_removed():
    assert not hasattr(controller_module, "_TurnFacts")
    assert not hasattr(controller_module, "_apply_appointment_fields")
    assert not hasattr(controller_module, "_apply_services")
    assert not hasattr(BookingIntentController, "commit")
    assert not hasattr(BookingIntentController, "_persisted_target_services")


def test_start_turn_refreshes_active_and_expires_at_deadline():
    before = _intent()
    expiry = datetime.fromisoformat(before["expires_at"])
    assert BookingIntentController.start_turn(None, ASKED_AT) is None
    assert BookingIntentController.start_turn(before, expiry) is None

    query_at = expiry - timedelta(seconds=1)
    refreshed = BookingIntentController.start_turn(before, query_at)
    assert refreshed == {**before, "expires_at": (query_at + timedelta(minutes=30)).isoformat()}
    assert refreshed is not before


def test_missing_derives_required_fields():
    assert BookingIntentController.missing(_intent("book", service_ids=[], service_wanted=True, day=None, held=None)) == ["service", "day"]
    assert BookingIntentController.missing(_intent("book", service_ids=[], service_wanted=True, held=None)) == ["service", "time"]
    assert BookingIntentController.missing(_intent("book", service_ids=[], service_wanted=False, held=HELD)) == []
    assert BookingIntentController.missing(_intent("move", target_id=None, previous_at=None, day=None, held=None)) == ["which_appointment", "day"]
    assert BookingIntentController.missing(_intent("move", target_id=TARGET_ID, previous_at=PREVIOUS, asks=["service"])) == ["service"]
    assert BookingIntentController.missing(_intent("cancel", target_id=None, previous_at=None, held=None)) == ["which_appointment"]
    assert BookingIntentController.missing(_intent("cancel", target_id=TARGET_ID, previous_at=PREVIOUS, held=None)) == []


def test_acknowledge_parks_only_when_queue_non_empty():
    prop = _proposal()
    without_q = _intent(next_requests=[])
    assert BookingIntentController.acknowledge(without_q, prop) == {
        "booking_intent": None,
        "booking_commit_result": {"status": "committed", "proposal_id": str(prop.id)},
    }

    with_q = _intent(next_requests=[_intent("cancel", target_id=TARGET_ID, previous_at=PREVIOUS, held=None)])
    parked = BookingIntentController.acknowledge(with_q, prop)
    assert parked["booking_commit_result"] == {"status": "committed", "proposal_id": str(prop.id)}
    assert parked["booking_intent"]["status"] == "proposal_pending"
    assert parked["booking_intent"]["blocked_by_proposal_id"] == str(prop.id)


def test_apply_invalidations_updates_copy():
    intent = _intent("move", target_id=TARGET_ID, previous_at=PREVIOUS, service_ids=["a", "b"])
    original = deepcopy(intent)
    updated = BookingIntentController.apply_invalidations(
        intent,
        {"invalid_fields": ["target_id", "held", "service_ids"], "retained_service_ids": []},
    )
    assert intent == original
    assert updated["target_id"] is None
    assert updated["previous_at"] is None
    assert updated["held"] is None
    assert updated["service_ids"] == []
    assert updated["asks"] == ["which_appointment", "service", "time"]


def test_after_decision_promotes_or_builds_retime_revision():
    pid = "674412ca75e5000660000099"
    queued = [_intent("book", intent_id="q2")]

    # Approved with queue -> promotes head
    prop_ok = _proposal(pid=pid, status="approved", next_requests=queued)
    patch_ok = BookingIntentController.after_decision(
        _intent(next_requests=queued),
        prop_ok,
        _outcome(pid, "approved"),
        change=None,
        asked_at=ASKED_AT,
    )
    assert patch_ok["booking_intent"]["intent_id"] == "q2"
    assert patch_ok["booking_intent"]["status"] == "collecting"
    assert patch_ok["retime_revision"] is None

    # Superseded book/move -> clears booking_intent, builds retime_revision carrying queue
    prop_sup = _proposal(pid=pid, kind="move", status="superseded", service_ids=["gel"], target_id=TARGET_ID, prev_at=datetime.fromisoformat(PREVIOUS["iso"]), next_requests=queued)
    patch_sup = BookingIntentController.after_decision(
        _intent("move", next_requests=queued),
        prop_sup,
        _outcome(pid, "superseded", kind="move"),
        change="time",
        asked_at=ASKED_AT,
    )
    assert patch_sup["booking_intent"] is None
    rev = patch_sup["retime_revision"]
    TypeAdapter(RetimeRevision).validate_python(rev)
    assert rev["kind"] == "move"
    assert rev["target_id"] == TARGET_ID
    assert rev["next_requests"] == queued

    # Failed slot_taken -> builds retime_revision
    prop_fail = _proposal(pid=pid, status="failed", service_ids=["gel"])
    patch_fail = BookingIntentController.after_decision(
        None, prop_fail, _outcome(pid, "failed", reason="slot_taken"), change=None, asked_at=ASKED_AT,
    )
    assert patch_fail["retime_revision"]["source_proposal_id"] == pid

    # Cancel superseded -> no retime_revision
    prop_can = _proposal(pid=pid, kind="cancel", status="superseded")
    patch_can = BookingIntentController.after_decision(
        None, prop_can, _outcome(pid, "superseded", kind="cancel"), change=None, asked_at=ASKED_AT,
    )
    assert patch_can["retime_revision"] is None

    # Stale status mismatch
    prop_pending = _proposal(pid=pid, status="pending")
    stale = BookingIntentController.after_decision(
        None, prop_pending, _outcome(pid, "approved"), change=None, asked_at=ASKED_AT,
    )
    assert stale["booking_control_result"]["status"] == "stale"

    # Proposal ID mismatch raises
    with pytest.raises(ValueError):
        BookingIntentController.after_decision(
            None, prop_ok, _outcome("674412ca75e5000660000000", "approved"), change=None,
        )


def test_build_retime_revision_handles_tz_and_nullable_services():
    prop = _proposal(
        kind="move",
        status="superseded",
        service_ids=None,
        target_id=TARGET_ID,
        prev_at=datetime(2026, 11, 27, 1, 0, tzinfo=TZ).replace(tzinfo=None).replace(tzinfo=datetime.fromisoformat(PREVIOUS["iso"]).tzinfo),
    )
    rev = build_retime_revision(prop, [], expires_at=ASKED_AT + timedelta(minutes=30))
    TypeAdapter(RetimeRevision).validate_python(rev)
    assert rev["service_ids"] == []
    assert rev["day"] == "2026-11-27"
    assert rev["target_id"] == TARGET_ID
