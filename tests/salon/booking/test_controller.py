import json
from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from app.agents.salon.booking.controller import BookingIntentController
from app.models.appointment import Appointment

ASKED_AT = datetime.fromisoformat("2026-11-26T09:30:00+07:00")
DAY = {"iso": "2026-11-27", "spoken": "Thứ Sáu 27/11"}
NEW_DAY = {"iso": "2026-11-28", "spoken": "Thứ Bảy 28/11"}
HELD = {"iso": "2026-11-27T15:00:00+07:00", "spoken": "Thứ Sáu 27/11, 3 giờ chiều"}
LATER_HOLD = {"iso": "2026-11-27T17:00:00+07:00", "spoken": "Thứ Sáu 27/11, 5 giờ chiều"}
PREVIOUS = {"iso": "2026-11-27T08:00:00+07:00", "spoken": "Thứ Sáu 27/11, 8 giờ sáng"}
TARGET_ID = "674412ca75e5000660000001"
OTHER_TARGET_ID = "674412ca75e5000660000002"
TARGET = {
    "appointment_id": TARGET_ID, "previous_at": PREVIOUS, "status": "booked",
    "service_ids": ["old", "gel"],
}


def evidence_item(domain, source_tool, item, **fields):
    return {"turn_id": "turn-2", "domain": domain, "source_tool": source_tool, "item": item, **fields}


EVIDENCE = {
    "svc_abcd_1": evidence_item("service", "search_services", {"service_id": "gel"}),
    "svc_abcd_2": evidence_item("service", "get_service", {"service_id": "trim"}),
    "day_abcd_1": evidence_item("appointment", "parse_time", DAY),
    "day_abcd_2": evidence_item("appointment", "parse_time", NEW_DAY),
    "hold_abcd_1": evidence_item("appointment", "hold_slot", HELD),
    "hold_abcd_2": evidence_item("appointment", "hold_slot", LATER_HOLD),
    "tgt_abcd_1": evidence_item("appointment", "resolve_target", TARGET),
    "tgt_abcd_2": evidence_item("appointment", "resolve_target", {
        **TARGET, "appointment_id": OTHER_TARGET_ID, "service_ids": ["other"], "previous_at": LATER_HOLD,
    }),
}


def mutation(transition="open", kind="book", action="keep", services=(), appointments=()):
    return {
        "transition": transition,
        "kind": kind,
        "service_wanted": kind == "book" and action != "clear",
        "service_action": action,
        "service_refs": list(services),
        "appointment_refs": list(appointments),
    }


def active(kind="book", **fields):
    return {
        "intent_id": "first", "kind": kind, "service_ids": ["prior"] if kind == "book" else [],
        "service_wanted": kind == "book", "day": DAY, "held": HELD,
        "target_id": None, "previous_at": None, "asks": [],
        "opened_turn_id": "turn-1", "progress_turn_id": "turn-1",
        "expires_at": "2026-11-26T09:45:00+07:00", "status": "collecting",
        "next_requests": [], "blocked_by_proposal_id": None, **fields,
    }


def apply(
    *mutations, intent=None, evidence=EVIDENCE, action="apply", reason=None, pending=None,
    asked_at=ASKED_AT, target_baseline=None, user_id="owner", thread_id="thread", turn_id="turn-2",
):
    return BookingIntentController(target_baseline=target_baseline).commit(
        intent, {"reply": "", "booking": {
            "action": action, "mutations": list(mutations), "clear_reason": reason,
        }}, evidence, user_id=user_id, thread_id=thread_id, turn_id=turn_id,
        asked_at=asked_at, pending_id=pending,
    )


@pytest.mark.parametrize(("before", "change", "wanted"), [
    pytest.param(None, mutation(), {
        "service_ids": [], "asks": ["service", "day"], "held": None, "day": None,
    }, id="book-ambiguous"),
    pytest.param(None, mutation(appointments=["day_abcd_1"]), {
        "service_ids": [], "asks": ["service", "time"], "held": None, "day": DAY,
    }, id="book-known-day"),
    pytest.param(active(), mutation("continue"), {
        "intent_id": "first", "service_ids": ["prior"], "asks": [], "held": HELD, "day": DAY,
    }, id="continue-keep"),
    pytest.param(active(), mutation("continue", appointments=["day_abcd_2"]), {
        "intent_id": "first", "service_ids": ["prior"], "asks": ["time"], "held": None, "day": NEW_DAY,
    }, id="continue-new-day-invalidates-hold"),
    pytest.param(active(), mutation("continue", appointments=["day_abcd_1"]), {
        "held": HELD, "day": DAY,
    }, id="continue-same-day-keeps-hold"),
    pytest.param(active(day=NEW_DAY), mutation("continue", appointments=["hold_abcd_2"]), {
        "held": LATER_HOLD, "day": DAY,
    }, id="hold-supplies-day"),
    pytest.param(active(), mutation("replace", action="set", services=["svc_abcd_1"]), {
        "service_ids": ["gel"], "asks": ["day"], "held": None, "day": None,
        "opened_turn_id": "turn-2", "next_requests": [],
    }, id="replace-starts-from-blank"),
    pytest.param(active(), mutation("continue", action="set", services=["svc_abcd_1", "svc_abcd_2"]), {
        "service_ids": ["gel", "trim"],
    }, id="book-set-replaces-services"),
    pytest.param(None, mutation(action="add", services=["svc_abcd_1"]), {
        "service_ids": ["gel"],
    }, id="book-add-from-blank"),
    pytest.param(active(service_ids=["prior", "gel"]), mutation(
        "continue", action="add", services=["svc_abcd_1", "svc_abcd_2"],
    ), {"service_ids": ["prior", "gel", "trim"]}, id="book-add-is-stable-union"),
    pytest.param(active(), mutation("continue", action="clear"), {
        "service_ids": [], "service_wanted": False, "held": HELD, "asks": [],
    }, id="book-clear"),
    pytest.param(None, mutation(kind="move", appointments=["tgt_abcd_1", "hold_abcd_1"]), {
        "service_ids": [], "service_wanted": False, "target_id": TARGET_ID, "previous_at": PREVIOUS,
        "held": HELD, "asks": [],
    }, id="move-keep-uses-empty-service-sentinel"),
    pytest.param(active("move", target_id=TARGET_ID, previous_at=PREVIOUS, service_ids=["prior"]), mutation(
        "continue", "move", "keep",
    ), {"service_ids": ["prior"], "target_id": TARGET_ID, "held": HELD}, id="move-keep-selected-services"),
    pytest.param(None, mutation(kind="move", action="add", services=["svc_abcd_1", "svc_abcd_2"],
                                appointments=["tgt_abcd_1"]), {
        "service_ids": ["old", "gel", "trim"], "target_id": TARGET_ID, "previous_at": PREVIOUS,
    }, id="move-add-starts-with-target-services"),
    pytest.param(active("move", target_id=TARGET_ID, previous_at=PREVIOUS, service_ids=["prior"]), mutation(
        "continue", "move", "add", ["svc_abcd_1"],
    ), {"service_ids": ["prior", "gel"]}, id="move-add-starts-with-existing-selection"),
    pytest.param(active("move", target_id=TARGET_ID, previous_at=PREVIOUS), mutation(
        "continue", "move", "add", ["svc_abcd_1"], ["tgt_abcd_2"],
    ), {"service_ids": ["other", "gel"], "target_id": OTHER_TARGET_ID, "previous_at": LATER_HOLD}, id="move-add-refreshes-new-target"),
    pytest.param(None, mutation(kind="move", action="set", services=["svc_abcd_2"],
                                appointments=["tgt_abcd_1"]), {
        "service_ids": ["trim"], "target_id": TARGET_ID,
    }, id="move-set-replaces-target-services"),
    pytest.param(None, mutation(kind="cancel", action="clear"), {
        "target_id": None, "previous_at": None, "held": None, "asks": ["which_appointment"],
    }, id="cancel-needs-target"),
    pytest.param(None, mutation(kind="cancel", action="clear", appointments=["tgt_abcd_1"]), {
        "target_id": TARGET_ID, "previous_at": PREVIOUS, "held": None, "asks": [],
    }, id="cancel-resolves-target"),
])
def test_mutation_matrix(before, change, wanted):
    original = deepcopy(before)
    patch = apply(change, intent=before)

    assert patch["booking_commit_result"]["status"] == "committed"
    assert before == original
    updated = patch["booking_intent"]
    assert {key: updated[key] for key in wanted} == wanted
    assert updated["progress_turn_id"] == "turn-2"
    assert updated["expires_at"] == "2026-11-26T10:00:00+07:00"
    assert json.loads(json.dumps(updated)) == updated


@pytest.mark.parametrize(("before", "change"), [
    (active(), mutation()),
    (None, mutation("continue")),
    (None, mutation("replace")),
    (active(), mutation("continue", "move")),
    (None, mutation(kind="move", action="clear")),
    (None, mutation(action="keep", services=["svc_abcd_1"])),
    (None, mutation(action="set")),
    (None, mutation(action="add")),
    (None, mutation(action="clear", services=["svc_abcd_1"])),
])
def test_rejects_invalid_transitions_and_service_actions(before, change):
    original = deepcopy(before)
    patch = apply(change, intent=before)
    assert patch["booking_commit_result"]["status"] == "rejected"
    assert patch["booking_intent"] == before == original


def test_reused_hold_rejects_batch():
    queued = apply(mutation(), mutation(action="clear"), turn_id="turn-1")["booking_intent"]["next_requests"]
    before = active(next_requests=queued)
    original = deepcopy(before)
    patch = apply(
        mutation("continue", action="set", services=["svc_abcd_1"], appointments=["hold_abcd_1"]),
        mutation(action="set", services=["svc_abcd_1"], appointments=["hold_abcd_1"]),
        intent=before,
    )
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert patch["booking_intent"] == before == original


def test_distinct_holds_can_use_same_service():
    requests = [
        mutation(action="set", services=["svc_abcd_1"], appointments=["hold_abcd_1"]),
        mutation(action="set", services=["svc_abcd_1"], appointments=["hold_abcd_2"]),
        mutation(kind="cancel", action="clear"),
    ]
    patch = apply(*requests)
    assert patch["booking_commit_result"]["status"] == "committed"
    current = patch["booking_intent"]
    second, third = current["next_requests"]
    assert (current["held"], second["held"], third["held"]) == (HELD, LATER_HOLD, None)
    assert (current["service_ids"], second["service_ids"], third["service_ids"]) == (["gel"], ["gel"], [])
    assert second.keys() == {
        "intent_id", "kind", "service_ids", "service_wanted", "day", "held", "target_id", "previous_at",
        "asks", "opened_turn_id", "progress_turn_id", "expires_at",
    }
    ids = {current["intent_id"], second["intent_id"], third["intent_id"]}
    assert len(ids) == 3
    assert apply(*requests) == patch
    assert apply(*requests, user_id="other")["booking_intent"]["intent_id"] not in ids
    assert apply(*requests, thread_id="other")["booking_intent"]["intent_id"] not in ids


def test_continue_appends_after_existing_queue():
    existing = apply(mutation(), mutation(action="clear"), turn_id="turn-1")["booking_intent"]["next_requests"][0]
    before = active(next_requests=[existing])
    result = apply(mutation("continue"), mutation(kind="cancel", action="clear"), intent=before)
    first, new = result["booking_intent"]["next_requests"]
    assert first == existing
    assert new["intent_id"] != first["intent_id"]
    assert new["asks"] == ["which_appointment"]
    replaced = apply(mutation("replace"), intent=before)["booking_intent"]
    assert replaced["next_requests"] == []


@pytest.mark.parametrize(("ref", "override"), [
    ("svc_fake_1", None),
    ("svc_abcd_1", None),
    ("svc_abcd_1", {"status": "error"}),
    ("svc_abcd_1", {"item": {"error": "not_found", "service_id": "gel"}}),
    ("svc_abcd_1", {"turn_id": "turn-1"}),
    ("svc_abcd_1", {"domain": "appointment"}),
    ("svc_abcd_1", {"source_tool": "service_task"}),
    ("svc_abcd_1", {"stale": True}),
    ("svc_abcd_1", {"item": {"service_id": ""}}),
    ("hold_abcd_1", {}),
])
def test_invalid_service_evidence_rolls_back_entire_batch(ref, override):
    before = active()
    evidence = deepcopy(EVIDENCE)
    if override is None:
        evidence.pop(ref, None)
    else:
        evidence[ref].update(override)
    patch = apply(
        mutation("continue", action="clear"),
        mutation(action="set", services=[ref]),
        intent=before, evidence=evidence,
    )
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert patch["booking_intent"] == before


@pytest.mark.parametrize(("change", "ref", "override"), [
    (mutation(appointments=["hold_abcd_1"]), "hold_abcd_1", {"source_tool": "find_free_slots"}),
    (mutation(appointments=["hold_abcd_1"]), "hold_abcd_1",
     {"item": {"iso": "2026-11-27", "spoken": "Thứ Sáu 27/11"}}),
    (mutation(appointments=["hold_abcd_1"]), "hold_abcd_1",
     {"item": {**HELD, "replaces_appointment_id": TARGET_ID}}),
    (mutation(appointments=["svc_abcd_1"]), "svc_abcd_1", {}),
    (mutation(kind="cancel", action="clear", appointments=["tgt_abcd_1"]), "tgt_abcd_1",
     {"item": {**TARGET, "status": "cancelled"}}),
    (mutation(kind="cancel", action="clear", appointments=["hold_abcd_1"]), "hold_abcd_1", {}),
])
def test_rejects_invalid_appointment_evidence(change, ref, override):
    evidence = {**EVIDENCE, ref: {**EVIDENCE[ref], **override}}
    patch = apply(change, evidence=evidence)
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert patch["booking_intent"] is None


@pytest.mark.parametrize("overrides", [
    {}, {"user_id": "unrelated"}, {"status": "cancelled"}, {"_id": OTHER_TARGET_ID},
    {"start_at": ASKED_AT}, None,
])
def test_across_turn_move_add_uses_matching_trusted_target(overrides):
    before = active("move", target_id=TARGET_ID, previous_at=PREVIOUS)
    baseline = None
    if overrides is not None:
        baseline = Appointment(**{
            "_id": TARGET_ID, "user_id": "owner", "start_at": "2026-11-27T01:00:00+00:00",
            "duration_minutes": 90, "service_ids": ["old", "gel"], **overrides,
        })
    patch = apply(
        mutation("continue", "move", "add", ["svc_abcd_1", "svc_abcd_2"]), intent=before,
        target_baseline=baseline,
    )
    if overrides == {}:
        assert patch["booking_commit_result"]["status"] == "committed"
        assert patch["booking_intent"]["service_ids"] == ["old", "gel", "trim"]
    else:
        assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
        assert patch["booking_intent"] == before


def test_inquiry_refreshes_intent_until_exact_expiry():
    before = active()
    expiry = datetime.fromisoformat(before["expires_at"])
    assert BookingIntentController.start_turn(before, expiry) is None

    query_at = expiry - timedelta(seconds=1)
    patch = apply(intent=before, action="keep", asked_at=query_at)
    assert patch["booking_commit_result"]["status"] == "noop_keep"
    assert patch["booking_intent"] == {**before, "expires_at": "2026-11-26T10:14:59+07:00"}
    assert apply(intent=before, action="keep", asked_at=expiry)["booking_intent"] is None
    assert apply(mutation(), intent=before, asked_at=expiry)["booking_intent"]["opened_turn_id"] == "turn-2"


@pytest.mark.parametrize("reason", ["customer_cancelled", "customer_paused"])
def test_clear_includes_validated_reason(reason):
    patch = apply(intent=active(), action="clear", reason=reason)
    assert patch == {
        "booking_intent": None, "booking_commit_result": {"status": "cleared", "clear_reason": reason},
    }


@pytest.mark.parametrize(("action", "reason"), [
    ("clear", None), ("clear", "unknown"), ("keep", "customer_cancelled"),
])
def test_rejects_inconsistent_clear_reason(action, reason):
    before = active()
    patch = apply(intent=before, action=action, reason=reason)
    assert patch["booking_commit_result"]["status"] == "rejected"
    assert patch["booking_intent"] == before


def test_pending_proposal_blocks_mutations_but_allows_inquiry():
    before = active(status="proposal_pending", blocked_by_proposal_id="proposal")
    patch = apply(mutation("continue", action="clear"), intent=before, pending="proposal")
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "must_decide_pending"}
    assert patch["booking_intent"] == before

    patch = apply(intent=before, pending="proposal", action="keep")
    assert patch["booking_commit_result"]["status"] == "noop_keep"
    assert patch["booking_intent"] == {**before, "expires_at": "2026-11-26T10:00:00+07:00"}
