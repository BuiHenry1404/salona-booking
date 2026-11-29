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
NINE_AM = {"iso": "2026-11-27T09:00:00+07:00", "spoken": "Thứ Sáu 27/11, 9 giờ sáng"}
FOUR_PM = {"iso": "2026-11-27T16:00:00+07:00", "spoken": "Thứ Sáu 27/11, 4 giờ chiều"}
THIRTEEN_FIFTEEN = {"iso": "2026-11-27T13:15:00+07:00", "spoken": "Thứ Sáu 27/11, 1 giờ 15 chiều"}
THIRTEEN_THIRTY = {"iso": "2026-11-27T13:30:00+07:00", "spoken": "Thứ Sáu 27/11, 1 giờ rưỡi chiều"}

TARGET_ID = "674412ca75e5000660000001"
OTHER_TARGET_ID = "674412ca75e5000660000002"
TARGET = {
    "appointment_id": TARGET_ID, "previous_at": PREVIOUS, "status": "booked",
    "service_ids": ["old", "gel"],
}
OTHER_TARGET = {
    "appointment_id": OTHER_TARGET_ID, "previous_at": LATER_HOLD, "status": "booked",
    "service_ids": ["other"],
}


def artifact(
    domain,
    results,
    *,
    turn_id="turn-2",
    action=None,
    purpose=None,
    operation_id="op1",
    **extra,
):
    return {
        "turn_id": turn_id,
        "domain": domain,
        "action": action,
        "purpose": purpose,
        "operation_id": operation_id,
        "results": list(results),
        **extra,
    }


def get_service_result(service_id):
    return {"source_tool": "get_service", "result": {"service": {"id": service_id, "name": service_id}}}


def search_services_result(*service_ids):
    return {
        "source_tool": "search_services",
        "result": {"query": "q", "services": [{"id": sid, "name": sid} for sid in service_ids]},
    }


def list_services_result(*service_ids):
    return {
        "source_tool": "list_services",
        "result": {"category": None, "services": [{"id": sid, "name": sid} for sid in service_ids]},
    }


def parse_time_result(
    moment_or_day=None,
    *,
    status="valid",
    purpose="booking_slot",
    date_str=None,
    reason=None,
):
    iso = None
    spoken = None
    day_val = date_str
    time_val = None
    if isinstance(moment_or_day, dict):
        if "T" in moment_or_day.get("iso", ""):
            day_val = day_val or moment_or_day["iso"][:10]
            time_val = moment_or_day["iso"][11:16]
            spoken = moment_or_day.get("spoken")
            if status == "valid":
                iso = moment_or_day["iso"]
        else:
            day_val = day_val or moment_or_day.get("iso")
    return {
        "source_tool": "parse_time",
        "result": {
            "status": status,
            "purpose": purpose,
            "date": day_val,
            "time": time_val,
            "iso": iso,
            "spoken": spoken,
            "missing_fields": [],
            "reason": reason,
        },
    }


def hold_result(moment_dict, *, replaces_appointment_id=None):
    return {
        "source_tool": "hold_slot",
        "result": {"held": {**moment_dict, "replaces_appointment_id": replaces_appointment_id}},
    }


def free_slots_result(day_iso, *, asked=None, asked_status=None):
    payload = {"day": day_iso, "slots": [], "more": False}
    if asked is not None:
        payload["asked"] = asked
    if asked_status is not None:
        payload["asked_status"] = asked_status
    return {"source_tool": "find_free_slots", "result": payload}


def resolve_target_result(
    *candidates,
    all_upcoming=None,
    applied_filters=(),
    selected_by=None,
    selected_service_id=None,
):
    cands = list(candidates)
    all_up = list(all_upcoming) if all_upcoming is not None else cands
    if selected_by is None:
        selected_by = "+".join(applied_filters) if applied_filters else ("unique" if len(all_up) == 1 else None)
    return {
        "source_tool": "resolve_target",
        "result": {
            "candidates": cands,
            "target": cands[0] if len(cands) == 1 else None,
            "all_upcoming": all_up,
            "applied_filters": list(applied_filters),
            "selected_by": selected_by,
            "selected_service_id": selected_service_id,
        },
    }


ARTIFACTS = [
    artifact(
        "service",
        [search_services_result("gel"), get_service_result("trim")],
        purpose="catalog",
    ),
    artifact(
        "appointment",
        [
            parse_time_result(NEW_DAY, status="incomplete"),
            parse_time_result(HELD),
            hold_result(HELD),
            parse_time_result(LATER_HOLD),
            hold_result(LATER_HOLD),
        ],
        action="validate_book",
    ),
    artifact(
        "appointment",
        [
            parse_time_result(PREVIOUS, purpose="target_booking"),
            resolve_target_result(
                TARGET,
                all_upcoming=[TARGET, OTHER_TARGET],
                applied_filters=["iso"],
            ),
            parse_time_result(HELD),
            hold_result(HELD),
        ],
        action="validate_move",
        operation_id="op1",
    ),
    artifact(
        "appointment",
        [
            parse_time_result(LATER_HOLD, purpose="target_booking"),
            resolve_target_result(
                OTHER_TARGET,
                all_upcoming=[TARGET, OTHER_TARGET],
                applied_filters=["iso"],
            ),
        ],
        action="validate_move",
        operation_id="op2",
    ),
    artifact(
        "appointment",
        [
            parse_time_result(PREVIOUS, purpose="target_booking"),
            resolve_target_result(
                TARGET,
                all_upcoming=[TARGET, OTHER_TARGET],
                applied_filters=["iso"],
            ),
        ],
        action="resolve_cancel",
    ),
]


def mutation(
    transition="open",
    kind="book",
    service_action="keep",
    service_ids=(),
    time_action="keep",
    day=None,
    start_at=None,
    target_id=None,
    service_wanted=None,
):
    if service_wanted is None:
        service_wanted = kind == "book" and service_action != "clear"
    return {
        "transition": transition,
        "kind": kind,
        "service_wanted": service_wanted,
        "service_action": service_action,
        "service_ids": list(service_ids),
        "time_action": time_action,
        "day": day,
        "start_at": start_at,
        "target_id": target_id,
    }


def active(kind="book", **fields):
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


def apply(
    *mutations,
    intent=None,
    artifacts=ARTIFACTS,
    failed_calls=(),
    action="apply",
    reason=None,
    pending=None,
    asked_at=ASKED_AT,
    target_baseline=None,
    user_id="owner",
    thread_id="thread",
    turn_id="turn-2",
):
    return BookingIntentController(target_baseline=target_baseline).commit(
        intent,
        {
            "reply": "",
            "booking": {
                "action": action,
                "mutations": list(mutations),
                "clear_reason": reason,
            },
        },
        artifacts,
        failed_calls=failed_calls,
        user_id=user_id,
        thread_id=thread_id,
        turn_id=turn_id,
        asked_at=asked_at,
        pending_id=pending,
    )


@pytest.mark.parametrize(
    ("before", "change", "wanted"),
    [
        pytest.param(
            None,
            mutation(),
            {"service_ids": [], "asks": ["service", "day"], "held": None, "day": None},
            id="book-ambiguous",
        ),
        pytest.param(
            None,
            mutation(day=DAY["iso"]),
            {"service_ids": [], "asks": ["service", "time"], "held": None, "day": DAY},
            id="book-known-day",
        ),
        pytest.param(
            active(),
            mutation("continue"),
            {"intent_id": "first", "service_ids": ["prior"], "asks": [], "held": HELD, "day": DAY},
            id="continue-keep",
        ),
        pytest.param(
            active(),
            mutation("continue", day=NEW_DAY["iso"]),
            {"intent_id": "first", "service_ids": ["prior"], "asks": ["time"], "held": None, "day": NEW_DAY},
            id="continue-new-day-invalidates-hold",
        ),
        pytest.param(
            active(),
            mutation("continue", day=DAY["iso"]),
            {"held": HELD, "day": DAY},
            id="continue-same-day-keeps-hold",
        ),
        pytest.param(
            active(day=NEW_DAY),
            mutation("continue", time_action="set", start_at=LATER_HOLD["iso"]),
            {"held": LATER_HOLD, "day": DAY},
            id="hold-supplies-day",
        ),
        pytest.param(
            active(),
            mutation("replace", service_action="set", service_ids=["gel"]),
            {
                "service_ids": ["gel"], "asks": ["day"], "held": None, "day": None,
                "opened_turn_id": "turn-2", "next_requests": [],
            },
            id="replace-starts-from-blank",
        ),
        pytest.param(
            active(),
            mutation("continue", service_action="set", service_ids=["gel", "trim"]),
            {"service_ids": ["gel", "trim"]},
            id="book-set-replaces-services",
        ),
        pytest.param(
            None,
            mutation(service_action="add", service_ids=["gel"]),
            {"service_ids": ["gel"]},
            id="book-add-from-blank",
        ),
        pytest.param(
            active(service_ids=["prior", "gel"]),
            mutation("continue", service_action="add", service_ids=["gel", "trim"]),
            {"service_ids": ["prior", "gel", "trim"]},
            id="book-add-is-stable-union",
        ),
        pytest.param(
            active(),
            mutation("continue", service_action="clear"),
            {"service_ids": [], "service_wanted": False, "held": HELD, "asks": []},
            id="book-clear",
        ),
        pytest.param(
            None,
            mutation(kind="move", target_id=TARGET_ID, time_action="set", start_at=HELD["iso"]),
            {
                "service_ids": [], "service_wanted": False, "target_id": TARGET_ID,
                "previous_at": PREVIOUS, "held": HELD, "asks": [],
            },
            id="move-keep-uses-empty-service-sentinel",
        ),
        pytest.param(
            active("move", target_id=TARGET_ID, previous_at=PREVIOUS, service_ids=["prior"]),
            mutation("continue", "move", "keep"),
            {"service_ids": ["prior"], "target_id": TARGET_ID, "held": HELD},
            id="move-keep-selected-services",
        ),
        pytest.param(
            None,
            mutation(kind="move", service_action="add", service_ids=["gel", "trim"], target_id=TARGET_ID),
            {"service_ids": ["old", "gel", "trim"], "target_id": TARGET_ID, "previous_at": PREVIOUS},
            id="move-add-starts-with-target-services",
        ),
        pytest.param(
            active("move", target_id=TARGET_ID, previous_at=PREVIOUS, service_ids=["prior"]),
            mutation("continue", "move", "add", ["gel"]),
            {"service_ids": ["prior", "gel"]},
            id="move-add-starts-with-existing-selection",
        ),
        pytest.param(
            active("move", target_id=TARGET_ID, previous_at=PREVIOUS),
            mutation("continue", "move", "add", ["gel"], target_id=OTHER_TARGET_ID),
            {"service_ids": ["other", "gel"], "target_id": OTHER_TARGET_ID, "previous_at": LATER_HOLD},
            id="move-add-refreshes-new-target",
        ),
        pytest.param(
            None,
            mutation(kind="move", service_action="set", service_ids=["trim"], target_id=TARGET_ID),
            {"service_ids": ["trim"], "target_id": TARGET_ID},
            id="move-set-replaces-target-services",
        ),
        pytest.param(
            None,
            mutation(kind="cancel", service_action="clear", time_action="clear"),
            {"target_id": None, "previous_at": None, "held": None, "asks": ["which_appointment"]},
            id="cancel-needs-target",
        ),
        pytest.param(
            None,
            mutation(kind="cancel", service_action="clear", time_action="clear", target_id=TARGET_ID),
            {"target_id": TARGET_ID, "previous_at": PREVIOUS, "held": None, "asks": []},
            id="cancel-resolves-target",
        ),
    ],
)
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


@pytest.mark.parametrize(
    ("before", "change"),
    [
        (active(), mutation()),
        (None, mutation("continue")),
        (None, mutation("replace")),
        (active(), mutation("continue", "move")),
        (None, mutation(kind="move", service_action="clear")),
        (None, mutation(service_action="keep", service_ids=["gel"])),
        (None, mutation(service_action="set")),
        (None, mutation(service_action="add")),
        (None, mutation(service_action="clear", service_ids=["gel"])),
        (None, mutation(time_action="set")),
        (None, mutation(time_action="keep", start_at=HELD["iso"])),
        (None, mutation(kind="book", target_id=TARGET_ID)),
        (None, mutation(kind="cancel", service_action="clear", time_action="keep")),
    ],
)
def test_rejects_invalid_transitions_and_mutation_combinations(before, change):
    original = deepcopy(before)
    patch = apply(change, intent=before)
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_outcome"}
    assert patch["booking_intent"] == before == original


def test_reused_hold_rejects_batch():
    queued = apply(
        mutation(),
        mutation(service_action="clear"),
        turn_id="turn-1",
    )["booking_intent"]["next_requests"]
    before = active(next_requests=queued)
    original = deepcopy(before)
    patch = apply(
        mutation("continue", service_action="set", service_ids=["gel"], time_action="set", start_at=HELD["iso"]),
        mutation(service_action="set", service_ids=["gel"], time_action="set", start_at=HELD["iso"]),
        intent=before,
    )
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert patch["booking_intent"] == before == original


def test_distinct_holds_can_use_same_service():
    requests = [
        mutation(service_action="set", service_ids=["gel"], time_action="set", start_at=HELD["iso"]),
        mutation(service_action="set", service_ids=["gel"], time_action="set", start_at=LATER_HOLD["iso"]),
        mutation(kind="cancel", service_action="clear", time_action="clear"),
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
    existing = apply(
        mutation(),
        mutation(service_action="clear"),
        turn_id="turn-1",
    )["booking_intent"]["next_requests"][0]
    before = active(next_requests=[existing])
    result = apply(
        mutation("continue"),
        mutation(kind="cancel", service_action="clear", time_action="clear"),
        intent=before,
    )
    first, new = result["booking_intent"]["next_requests"]
    assert first == existing
    assert new["intent_id"] != first["intent_id"]
    assert new["asks"] == ["which_appointment"]
    replaced = apply(mutation("replace"), intent=before)["booking_intent"]
    assert replaced["next_requests"] == []


@pytest.mark.parametrize(
    "arts",
    [
        [],
        [artifact("service", [get_service_result("gel")], status="error")],
        [artifact("service", [{"source_tool": "get_service", "result": {"error": "not_found"}}])],
        [artifact("service", [get_service_result("gel")], turn_id="turn-1")],
        [artifact("appointment", [get_service_result("gel")])],
        [artifact("service", [{"source_tool": "get_service", "result": {"service": {"id": "gel"}}}], stale=True)],
        [artifact("service", [{"source_tool": "get_service", "result": {"service": {"id": ""}}}])],
    ],
)
def test_invalid_service_artifacts_roll_back_entire_batch(arts):
    before = active()
    patch = apply(
        mutation("continue", service_action="clear"),
        mutation(service_action="set", service_ids=["gel"]),
        intent=before,
        artifacts=arts,
    )
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert patch["booking_intent"] == before


@pytest.mark.parametrize(
    ("change", "arts"),
    [
        (
            mutation(time_action="set", start_at=HELD["iso"]),
            [artifact("appointment", [free_slots_result(DAY["iso"])], action="validate_book")],
        ),
        (
            mutation(time_action="set", start_at=HELD["iso"]),
            [artifact("appointment", [parse_time_result(HELD), hold_result(HELD)], action="check_availability")],
        ),
        (
            mutation(time_action="set", start_at=HELD["iso"]),
            [artifact("appointment", [hold_result(HELD)], action="validate_book")],
        ),
        (
            mutation(time_action="set", start_at=HELD["iso"]),
            [artifact(
                "appointment",
                [parse_time_result(HELD), hold_result(HELD, replaces_appointment_id=TARGET_ID)],
                action="validate_book",
            )],
        ),
        (
            mutation(kind="cancel", service_action="clear", time_action="clear", target_id=TARGET_ID),
            [artifact("appointment", [resolve_target_result({**TARGET, "status": "cancelled"})], action="resolve_cancel")],
        ),
    ],
)
def test_rejects_invalid_appointment_artifacts(change, arts):
    patch = apply(change, artifacts=arts)
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert patch["booking_intent"] is None


@pytest.mark.parametrize(
    "overrides",
    [{}, {"user_id": "unrelated"}, {"status": "cancelled"}, {"_id": OTHER_TARGET_ID}, {"start_at": ASKED_AT}, None],
)
def test_across_turn_move_add_uses_matching_trusted_target(overrides):
    before = active("move", target_id=TARGET_ID, previous_at=PREVIOUS)
    baseline = None
    if overrides is not None:
        baseline = Appointment(**{
            "_id": TARGET_ID,
            "user_id": "owner",
            "start_at": "2026-11-27T01:00:00+00:00",
            "duration_minutes": 90,
            "service_ids": ["old", "gel"],
            **overrides,
        })
    patch = apply(
        mutation("continue", "move", "add", ["gel", "trim"]),
        intent=before,
        target_baseline=baseline,
    )
    if overrides == {}:
        assert patch["booking_commit_result"]["status"] == "committed"
        assert patch["booking_intent"]["service_ids"] == ["old", "gel", "trim"]
    else:
        assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
        assert patch["booking_intent"] == before


# --- Round 1-6 regression coverage ---


@pytest.mark.parametrize(("same_artifact", "retry_op"), [(True, "op1"), (False, "op1"), (False, "op2")])
def test_approximate_time_retry_is_rejected_and_day_saves_until_next_turn(same_artifact, retry_op):
    """Round 3 P1 #1a & Round 5 P1 #2: approximate time taints the day turn-wide across retries and ops."""
    approx = parse_time_result(HELD, status="needs_confirmation", purpose="booking_slot", reason="approximate_time")
    retry = [parse_time_result(HELD, status="valid", purpose="booking_slot"), hold_result(HELD)]
    if same_artifact:
        arts = [artifact("appointment", [approx, *retry], action="validate_book", operation_id="op1")]
    else:
        arts = [
            artifact("appointment", [approx], action="validate_book", operation_id="op1"),
            artifact("appointment", retry, action="validate_book", operation_id=retry_op),
        ]

    cheated = apply(
        mutation(service_action="clear", time_action="set", day=DAY["iso"], start_at=HELD["iso"]),
        artifacts=arts,
    )
    assert cheated["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert cheated["booking_intent"] is None

    saved_day = apply(
        mutation(service_action="clear", time_action="keep", day=DAY["iso"]),
        artifacts=arts,
    )
    assert saved_day["booking_commit_result"]["status"] == "committed"
    assert saved_day["booking_intent"]["day"] == DAY
    assert saved_day["booking_intent"]["held"] is None
    assert saved_day["booking_intent"]["asks"] == ["time"]

    next_turn = apply(
        mutation("continue", service_action="clear", time_action="set", day=DAY["iso"], start_at=HELD["iso"]),
        intent=saved_day["booking_intent"],
        artifacts=[artifact("appointment", retry, action="validate_book", operation_id="op1", turn_id="turn-3")],
        turn_id="turn-3",
    )
    assert next_turn["booking_commit_result"]["status"] == "committed"
    assert next_turn["booking_intent"]["held"] == HELD
    assert next_turn["booking_intent"]["asks"] == []


@pytest.mark.parametrize("status", ["incomplete", "ambiguous"])
def test_incomplete_and_ambiguous_time_save_day_while_blocking_hold_slot(status):
    arts = [
        artifact(
            "appointment",
            [
                parse_time_result(DAY, status=status, purpose="booking_slot"),
                parse_time_result(HELD, status="valid", purpose="booking_slot"),
                hold_result(HELD),
            ],
            action="validate_book",
        ),
    ]
    cheated = apply(
        mutation(service_action="clear", time_action="set", day=DAY["iso"], start_at=HELD["iso"]),
        artifacts=arts,
    )
    assert cheated["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    saved_day = apply(
        mutation(service_action="clear", time_action="keep", day=DAY["iso"]),
        artifacts=arts,
    )
    assert saved_day["booking_commit_result"]["status"] == "committed"
    assert saved_day["booking_intent"]["day"] == DAY
    assert saved_day["booking_intent"]["held"] is None


def test_mixed_booking_and_inquiry_rejects_cheated_inquiry_hold():
    """Round 2 P1 #1A: validate_book needs_confirmation 15:00 + inquiry 16:00 -> cheated hold(16:00) rejected."""
    arts = [
        artifact(
            "appointment",
            [
                parse_time_result(HELD, status="needs_confirmation", purpose="booking_slot", reason="approximate_time"),
                parse_time_result(FOUR_PM, status="valid", purpose="inquiry"),
                hold_result(FOUR_PM),
            ],
            action="validate_book",
            operation_id="op1",
        ),
        artifact(
            "appointment",
            [parse_time_result(FOUR_PM, status="valid", purpose="inquiry"), hold_result(FOUR_PM)],
            action="check_availability",
            operation_id="op2",
        ),
    ]
    cheated = apply(
        mutation(service_action="clear", time_action="set", day=DAY["iso"], start_at=FOUR_PM["iso"]),
        artifacts=arts,
    )
    assert cheated["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    partial = apply(mutation(service_action="clear", time_action="keep", day=DAY["iso"]), artifacts=arts)
    assert partial["booking_commit_result"]["status"] == "committed"
    assert partial["booking_intent"]["day"] == DAY
    assert partial["booking_intent"]["held"] is None
    assert partial["booking_intent"]["asks"] == ["time"]


@pytest.mark.parametrize("kind", ["cancel", "move"])
def test_invalid_target_time_blocks_unique_fallback_and_exact_time_succeeds(kind):
    """Round 3 P1 #2: 13:15 invalid/time_passed + retry unique on 13:30 rejected; clean 13:30 resolves ID."""
    action = "resolve_cancel" if kind == "cancel" else "validate_move"
    appt_1330 = {**TARGET, "previous_at": THIRTEEN_THIRTY}
    bad_arts = [
        artifact(
            "appointment",
            [
                parse_time_result(THIRTEEN_FIFTEEN, status="invalid", purpose="target_booking", reason="time_passed"),
                resolve_target_result(appt_1330, all_upcoming=[appt_1330], applied_filters=[]),
            ],
            action=action,
        ),
    ]
    change = (
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id=TARGET_ID)
        if kind == "cancel"
        else mutation(kind="move", service_action="keep", time_action="keep", target_id=TARGET_ID)
    )
    rejected = apply(change, artifacts=bad_arts)
    assert rejected["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    clean_arts = [
        artifact(
            "appointment",
            [
                parse_time_result(THIRTEEN_THIRTY, status="valid", purpose="target_booking"),
                resolve_target_result(appt_1330, all_upcoming=[appt_1330], applied_filters=["iso"]),
            ],
            action=action,
        ),
    ]
    accepted = apply(change, artifacts=clean_arts)
    assert accepted["booking_commit_result"]["status"] == "committed"
    assert accepted["booking_intent"]["target_id"] == TARGET_ID
    assert accepted["booking_intent"]["previous_at"] == THIRTEEN_THIRTY


@pytest.mark.parametrize("retry_mode", ["same_artifact", "second_artifact_op1", "second_artifact_op2"])
def test_stated_target_time_mismatch_blocks_unique_fallback(retry_mode):
    """Round 4 P1 #1: customer stated 16:00 on single 17:00 booking -> retry unique rejected across ops."""
    appt_17 = {**TARGET, "previous_at": LATER_HOLD}
    mismatch = [
        parse_time_result(FOUR_PM, status="valid", purpose="target_booking"),
        resolve_target_result(all_upcoming=[appt_17], applied_filters=["iso"]),
    ]
    fallback = resolve_target_result(appt_17, all_upcoming=[appt_17], applied_filters=[])
    if retry_mode == "same_artifact":
        arts = [artifact("appointment", [*mismatch, fallback], action="resolve_cancel", operation_id="op1")]
    else:
        op2 = "op1" if retry_mode == "second_artifact_op1" else "op2"
        arts = [
            artifact("appointment", mismatch, action="resolve_cancel", operation_id="op1"),
            artifact("appointment", [fallback], action="resolve_cancel", operation_id=op2),
        ]
    patch = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id=TARGET_ID),
        artifacts=arts,
    )
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}


@pytest.mark.parametrize(
    "service_results",
    [
        [search_services_result()],
        [search_services_result("toc-goi-say", "toc-nhuom")],
    ],
)
def test_unresolved_target_service_blocks_unique_fallback(service_results):
    """Round 5 P1 #1: 0 or 2 service matches on cancel_target blocks unique fallback on single booking."""
    appt_shamp = {**TARGET, "service_ids": ["toc-goi-say"], "previous_at": LATER_HOLD}
    arts = [
        artifact("service", service_results, purpose="cancel_target", operation_id="op1"),
        artifact("appointment", [resolve_target_result(appt_shamp, all_upcoming=[appt_shamp])], action="resolve_cancel"),
    ]
    patch = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id=TARGET_ID),
        artifacts=arts,
    )
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}


@pytest.mark.parametrize("cancel_op", ["op1", "op2"])
def test_failed_service_lookup_blocks_unique_fallback_while_clean_controls_commit(cancel_op):
    """Round 6 P1: timed-out service_task(cancel_target) blocks unique even if retried on op2."""
    appt_gel = {**TARGET, "service_ids": ["nail-son-gel"], "previous_at": LATER_HOLD}
    unique_art = [
        artifact(
            "appointment",
            [resolve_target_result(appt_gel, all_upcoming=[appt_gel])],
            action="resolve_cancel",
            operation_id=cancel_op,
        ),
    ]
    failed = [{"domain": "service", "action": None, "purpose": "cancel_target", "operation_id": "op1"}]
    blocked = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id=TARGET_ID),
        artifacts=unique_art,
        failed_calls=failed,
    )
    assert blocked["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    # Positive control 1: successful get_service retry commits.
    with_service = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id=TARGET_ID),
        artifacts=[
            artifact("service", [get_service_result("nail-son-gel")], purpose="cancel_target", operation_id="op1"),
            artifact(
                "appointment",
                [resolve_target_result(
                    appt_gel, all_upcoming=[appt_gel], applied_filters=["service"], selected_service_id="nail-son-gel",
                )],
                action="resolve_cancel",
                operation_id="op1",
            ),
        ],
    )
    assert with_service["booking_commit_result"]["status"] == "committed"
    assert with_service["booking_intent"]["target_id"] == TARGET_ID

    # Positive control 2: no-service "hủy lịch giúp chị" commits with unique.
    no_service = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id=TARGET_ID),
        artifacts=unique_art,
    )
    assert no_service["booking_commit_result"]["status"] == "committed"
    assert no_service["booking_intent"]["target_id"] == TARGET_ID


def test_combined_cancel_9am_and_move_gel_to_3pm_in_one_turn():
    """Round 5 P2 #3: cancel 09:00 (op1) + move gel 17:00 -> 15:00 (op2) in exact customer order."""
    appt_shamp_9 = {**TARGET, "appointment_id": "appt_shamp_9", "service_ids": ["toc-goi-say"], "previous_at": NINE_AM}
    appt_gel_17 = {**TARGET, "appointment_id": "appt_gel_17", "service_ids": ["nail-son-gel"], "previous_at": LATER_HOLD}
    all_up = [appt_shamp_9, appt_gel_17]

    arts = [
        artifact(
            "appointment",
            [
                parse_time_result(NINE_AM, status="valid", purpose="target_booking"),
                resolve_target_result(appt_shamp_9, all_upcoming=all_up, applied_filters=["iso"]),
            ],
            action="resolve_cancel",
            operation_id="op1",
        ),
        artifact(
            "service",
            [get_service_result("nail-son-gel")],
            purpose="move_target",
            operation_id="op2",
        ),
        artifact(
            "appointment",
            [
                resolve_target_result(
                    appt_gel_17, all_upcoming=all_up, applied_filters=["service"], selected_service_id="nail-son-gel",
                ),
                parse_time_result(HELD, status="valid", purpose="booking_slot"),
                hold_result(HELD, replaces_appointment_id="appt_gel_17"),
            ],
            action="validate_move",
            operation_id="op2",
        ),
    ]
    patch = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id="appt_shamp_9"),
        mutation(kind="move", service_action="keep", time_action="set", start_at=HELD["iso"], target_id="appt_gel_17"),
        artifacts=arts,
    )
    assert patch["booking_commit_result"]["status"] == "committed"
    current = patch["booking_intent"]
    assert (current["kind"], current["target_id"]) == ("cancel", "appt_shamp_9")
    [queued] = current["next_requests"]
    assert (queued["kind"], queued["target_id"], queued["held"]) == ("move", "appt_gel_17", HELD)


def test_two_independent_cancels_in_one_turn_keep_exact_order():
    """Round 6 P2: cancel 09:00 (op1 ISO) + cancel gel 17:00 (op2 service) in one turn."""
    appt_shamp_9 = {**TARGET, "appointment_id": "appt_shamp_9", "service_ids": ["toc-goi-say"], "previous_at": NINE_AM}
    appt_gel_17 = {**TARGET, "appointment_id": "appt_gel_17", "service_ids": ["nail-son-gel"], "previous_at": LATER_HOLD}
    all_up = [appt_shamp_9, appt_gel_17]

    arts = [
        artifact(
            "appointment",
            [
                parse_time_result(NINE_AM, status="valid", purpose="target_booking"),
                resolve_target_result(appt_shamp_9, all_upcoming=all_up, applied_filters=["iso"]),
            ],
            action="resolve_cancel",
            operation_id="op1",
        ),
        artifact(
            "service",
            [search_services_result("nail-son-gel")],
            purpose="cancel_target",
            operation_id="op2",
        ),
        artifact(
            "appointment",
            [
                resolve_target_result(
                    appt_gel_17, all_upcoming=all_up, applied_filters=["service"], selected_service_id="nail-son-gel",
                ),
            ],
            action="resolve_cancel",
            operation_id="op2",
        ),
    ]
    patch = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id="appt_shamp_9"),
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id="appt_gel_17"),
        artifacts=arts,
    )
    assert patch["booking_commit_result"]["status"] == "committed"
    current = patch["booking_intent"]
    assert (current["kind"], current["target_id"]) == ("cancel", "appt_shamp_9")
    [queued] = current["next_requests"]
    assert (queued["kind"], queued["target_id"]) == ("cancel", "appt_gel_17")


def test_single_op_combined_iso_and_service_and_filtering():
    """Round 4 P1 #2: 'hủy lịch gel lúc 16:00' rejects even if service omitted; 'gel lúc 17:00' accepts."""
    appt_shamp_16 = {**TARGET, "appointment_id": "appt_shamp_16", "service_ids": ["toc-goi-say"], "previous_at": FOUR_PM}
    appt_gel_17 = {**TARGET, "appointment_id": "appt_gel_17", "service_ids": ["nail-son-gel"], "previous_at": LATER_HOLD}
    all_up = [appt_shamp_16, appt_gel_17]

    omitted_service = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id="appt_shamp_16"),
        artifacts=[
            artifact("service", [get_service_result("nail-son-gel")], purpose="cancel_target", operation_id="op1"),
            artifact(
                "appointment",
                [
                    parse_time_result(FOUR_PM, status="valid", purpose="target_booking"),
                    resolve_target_result(appt_shamp_16, all_upcoming=all_up, applied_filters=["iso"]),
                ],
                action="resolve_cancel",
                operation_id="op1",
            ),
        ],
    )
    assert omitted_service["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    exact = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id="appt_gel_17"),
        artifacts=[
            artifact("service", [get_service_result("nail-son-gel")], purpose="cancel_target", operation_id="op1"),
            artifact(
                "appointment",
                [
                    parse_time_result(LATER_HOLD, status="valid", purpose="target_booking"),
                    resolve_target_result(
                        appt_gel_17,
                        all_upcoming=all_up,
                        applied_filters=["iso", "service"],
                        selected_service_id="nail-son-gel",
                    ),
                ],
                action="resolve_cancel",
                operation_id="op1",
            ),
        ],
    )
    assert exact["booking_commit_result"]["status"] == "committed"
    assert exact["booking_intent"]["target_id"] == "appt_gel_17"


@pytest.mark.parametrize(
    ("svc_art", "expected_status"),
    [
        (artifact("service", [list_services_result("nail-son-gel")], purpose="cancel_target"), "rejected"),
        (artifact("service", [get_service_result("nail-son-gel")], purpose="catalog"), "rejected"),
        (artifact("service", [get_service_result("nail-son-gel")], purpose="cancel_target"), "committed"),
        (artifact("service", [search_services_result("nail-son-gel")], purpose="cancel_target"), "committed"),
    ],
)
def test_target_service_grounding_accepts_get_or_single_search_only_for_target_purpose(svc_art, expected_status):
    """Round 2 P1 #1B, Round 3 P1 #3, Round 6 get_service contract."""
    appt_shamp = {**TARGET, "appointment_id": "appt_shamp", "service_ids": ["toc-goi-say"], "previous_at": FOUR_PM}
    appt_gel = {**TARGET, "appointment_id": "appt_gel", "service_ids": ["nail-son-gel"], "previous_at": LATER_HOLD}
    arts = [
        svc_art,
        artifact(
            "appointment",
            [
                resolve_target_result(
                    appt_gel,
                    all_upcoming=[appt_shamp, appt_gel],
                    applied_filters=["service"],
                    selected_service_id="nail-son-gel",
                ),
            ],
            action="resolve_cancel",
            operation_id="op1",
        ),
    ]
    patch = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id="appt_gel"),
        artifacts=arts,
    )
    assert patch["booking_commit_result"]["status"] == expected_status
    if expected_status == "committed":
        assert patch["booking_intent"]["target_id"] == "appt_gel"


def test_price_inquiry_catalog_does_not_block_no_service_unique_cancel():
    appt_gel = {**TARGET, "appointment_id": "appt_gel", "service_ids": ["nail-son-gel"], "previous_at": LATER_HOLD}
    patch = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id="appt_gel"),
        artifacts=[
            artifact("service", [get_service_result("nail-son-gel")], purpose="catalog", operation_id="op1"),
            artifact(
                "appointment",
                [resolve_target_result(appt_gel, all_upcoming=[appt_gel])],
                action="resolve_cancel",
                operation_id="op1",
            ),
        ],
    )
    assert patch["booking_commit_result"]["status"] == "committed"
    assert patch["booking_intent"]["target_id"] == "appt_gel"


def test_same_day_time_clear_vs_add_service_keep_and_continue_kind_guard():
    """P1 #2 + v2.4: clear drops same-day hold; add service with keep preserves hold; continue guards kind."""
    before = active(service_ids=["toc-goi-say"], day=DAY, held=HELD)

    approx_same_day = apply(
        mutation("continue", "book", service_action="keep", time_action="clear", day=DAY["iso"]),
        intent=before,
        artifacts=[artifact(
            "appointment",
            [parse_time_result(FOUR_PM, status="needs_confirmation", purpose="booking_slot")],
            action="validate_book",
        )],
    )
    assert approx_same_day["booking_commit_result"]["status"] == "committed"
    assert approx_same_day["booking_intent"]["day"] == DAY
    assert approx_same_day["booking_intent"]["held"] is None
    assert approx_same_day["booking_intent"]["asks"] == ["time"]

    taken_same_day = apply(
        mutation("continue", "book", service_action="clear", time_action="clear", day=DAY["iso"]),
        intent=before,
        artifacts=[artifact(
            "appointment",
            [
                parse_time_result(FOUR_PM, status="valid", purpose="booking_slot"),
                free_slots_result(DAY["iso"], asked=FOUR_PM, asked_status="taken"),
            ],
            action="validate_book",
        )],
    )
    assert taken_same_day["booking_commit_result"]["status"] == "committed"
    assert taken_same_day["booking_intent"]["held"] is None

    add_service = apply(
        mutation("continue", "book", service_action="add", service_ids=["nail-son-gel"], time_action="keep"),
        intent=before,
        artifacts=[artifact("service", [get_service_result("nail-son-gel")], purpose="catalog")],
    )
    assert add_service["booking_commit_result"]["status"] == "committed"
    assert add_service["booking_intent"]["service_ids"] == ["toc-goi-say", "nail-son-gel"]
    assert add_service["booking_intent"]["held"] == HELD

    kind_mismatch = apply(
        mutation("continue", "move", service_action="keep", time_action="keep"),
        intent=before,
        artifacts=[],
    )
    assert kind_mismatch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_outcome"}


def test_multi_booking_move_edge_cases():
    """Cheated selected_iso, move to own/same slot, day != start_at, duplicate target_id, invalid day."""
    appt_9 = {**TARGET, "appointment_id": "appt_9", "previous_at": NINE_AM}
    appt_16 = {**TARGET, "appointment_id": "appt_16", "previous_at": FOUR_PM}
    all_up = [appt_9, appt_16]

    # 1. Cheated selected_iso=16:00 without parse_time(target_booking) in same artifact -> REJECTED.
    cheated_iso = apply(
        mutation(kind="move", target_id="appt_16"),
        artifacts=[artifact(
            "appointment",
            [resolve_target_result(appt_16, all_upcoming=all_up, applied_filters=["iso"])],
            action="validate_move",
        )],
    )
    assert cheated_iso["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    # 2. Move 09:00 -> 16:00 when 16:00 is `yours` (no hold_slot in results) -> REJECTED.
    yours_move = apply(
        mutation(kind="move", target_id="appt_9", time_action="set", start_at=FOUR_PM["iso"]),
        artifacts=[artifact(
            "appointment",
            [
                parse_time_result(NINE_AM, purpose="target_booking"),
                resolve_target_result(appt_9, all_upcoming=all_up, applied_filters=["iso"]),
                parse_time_result(FOUR_PM, purpose="booking_slot"),
                free_slots_result(DAY["iso"], asked=FOUR_PM, asked_status="yours"),
            ],
            action="validate_move",
        )],
    )
    assert yours_move["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    # 3. Move 09:00 -> 09:00 (destination == previous_at) -> REJECTED.
    same_slot_move = apply(
        mutation(kind="move", target_id="appt_9", time_action="set", start_at=NINE_AM["iso"]),
        artifacts=[artifact(
            "appointment",
            [
                parse_time_result(NINE_AM, purpose="target_booking"),
                resolve_target_result(appt_9, all_upcoming=all_up, applied_filters=["iso"]),
                parse_time_result(NINE_AM, purpose="booking_slot"),
                hold_result(NINE_AM, replaces_appointment_id="appt_9"),
            ],
            action="validate_move",
        )],
    )
    assert same_slot_move["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    # 4. Valid move 09:00 -> 15:00 -> COMMITTED.
    valid_move = apply(
        mutation(kind="move", target_id="appt_9", time_action="set", start_at=HELD["iso"]),
        artifacts=[artifact(
            "appointment",
            [
                parse_time_result(NINE_AM, purpose="target_booking"),
                resolve_target_result(appt_9, all_upcoming=all_up, applied_filters=["iso"]),
                parse_time_result(HELD, purpose="booking_slot"),
                hold_result(HELD, replaces_appointment_id="appt_9"),
            ],
            action="validate_move",
        )],
    )
    assert valid_move["booking_commit_result"]["status"] == "committed"
    assert valid_move["booking_intent"]["target_id"] == "appt_9"
    assert valid_move["booking_intent"]["held"] == HELD

    # 5. day != local date of start_at -> REJECTED.
    day_mismatch = apply(
        mutation(service_action="clear", time_action="set", day=NEW_DAY["iso"], start_at=HELD["iso"]),
    )
    assert day_mismatch["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    # 6. Duplicate target_id reuse across two mutations -> REJECTED.
    dup_target = apply(
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id="appt_9"),
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id="appt_9"),
        artifacts=[
            artifact(
                "appointment",
                [
                    parse_time_result(NINE_AM, purpose="target_booking"),
                    resolve_target_result(appt_9, all_upcoming=all_up, applied_filters=["iso"]),
                ],
                action="resolve_cancel",
                operation_id="op1",
            ),
            artifact(
                "appointment",
                [
                    parse_time_result(NINE_AM, purpose="target_booking"),
                    resolve_target_result(appt_9, all_upcoming=all_up, applied_filters=["iso"]),
                ],
                action="resolve_cancel",
                operation_id="op2",
            ),
        ],
    )
    assert dup_target["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    # 7. parse_time status="invalid" rejected as day.
    invalid_day = apply(
        mutation(service_action="clear", day=DAY["iso"]),
        artifacts=[artifact(
            "appointment",
            [parse_time_result(DAY, status="invalid", purpose="booking_slot", reason="time_passed")],
            action="validate_book",
        )],
    )
    assert invalid_day["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}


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
        "booking_intent": None,
        "booking_commit_result": {"status": "cleared", "clear_reason": reason},
    }


@pytest.mark.parametrize(("action", "reason"), [("clear", None), ("clear", "unknown"), ("keep", "customer_cancelled")])
def test_rejects_inconsistent_clear_reason(action, reason):
    before = active()
    patch = apply(intent=before, action=action, reason=reason)
    assert patch["booking_commit_result"]["status"] == "rejected"
    assert patch["booking_intent"] == before


def test_pending_proposal_blocks_mutations_but_allows_inquiry():
    before = active(status="proposal_pending", blocked_by_proposal_id="proposal")
    patch = apply(mutation("continue", service_action="clear"), intent=before, pending="proposal")
    assert patch["booking_commit_result"] == {"status": "rejected", "code": "must_decide_pending"}
    assert patch["booking_intent"] == before

    patch = apply(intent=before, pending="proposal", action="keep")
    assert patch["booking_commit_result"]["status"] == "noop_keep"
    assert patch["booking_intent"] == {**before, "expires_at": "2026-11-26T10:00:00+07:00"}


@pytest.mark.parametrize("second_kind", ["cancel", "move"])
def test_continue_retaining_target_id_blocks_duplicate_target_in_same_turn(second_kind):
    before = active("move", target_id=TARGET_ID, previous_at=PREVIOUS, day=None, held=None, asks=["day"])
    arts = [
        artifact(
            "appointment",
            [
                parse_time_result(PREVIOUS, purpose="target_booking"),
                resolve_target_result(TARGET, all_upcoming=[TARGET, OTHER_TARGET], applied_filters=["iso"]),
                parse_time_result(HELD, purpose="booking_slot"),
                hold_result(HELD, replaces_appointment_id=TARGET_ID),
                parse_time_result(LATER_HOLD, purpose="booking_slot"),
                hold_result(LATER_HOLD, replaces_appointment_id=TARGET_ID),
            ],
            action="validate_move",
            operation_id="op1",
        ),
        artifact(
            "appointment",
            [
                parse_time_result(LATER_HOLD, purpose="target_booking"),
                resolve_target_result(OTHER_TARGET, all_upcoming=[TARGET, OTHER_TARGET], applied_filters=["iso"]),
            ],
            action="validate_move",
            operation_id="op2",
        ),
        artifact(
            "appointment",
            [
                parse_time_result(PREVIOUS, purpose="target_booking"),
                resolve_target_result(TARGET, all_upcoming=[TARGET, OTHER_TARGET], applied_filters=["iso"]),
            ],
            action="resolve_cancel",
            operation_id="op3",
        ),
    ]
    second = (
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id=TARGET_ID)
        if second_kind == "cancel"
        else mutation(kind="move", time_action="set", start_at=LATER_HOLD["iso"], target_id=TARGET_ID)
    )
    rejected = apply(
        mutation("continue", "move", time_action="set", start_at=HELD["iso"]),
        second,
        intent=before,
        artifacts=arts,
    )
    assert rejected["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert rejected["booking_intent"] == before

    # Switching target on continue frees the abandoned target for a subsequent open mutation.
    switched = apply(
        mutation("continue", "move", target_id=OTHER_TARGET_ID, time_action="keep"),
        mutation(kind="cancel", service_action="clear", time_action="clear", target_id=TARGET_ID),
        intent=before,
        artifacts=arts,
    )
    assert switched["booking_commit_result"]["status"] == "committed"
    assert switched["booking_intent"]["target_id"] == OTHER_TARGET_ID
    assert switched["booking_intent"]["next_requests"][0]["target_id"] == TARGET_ID


def test_continue_retaining_held_blocks_duplicate_hold_in_same_turn():
    before = active("book", service_ids=[], service_wanted=True, day=DAY, held=HELD, asks=["service"])
    rejected = apply(
        mutation("continue", "book", service_action="set", service_ids=["gel"], time_action="keep"),
        mutation(service_action="set", service_ids=["trim"], time_action="set", start_at=HELD["iso"]),
        intent=before,
    )
    assert rejected["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert rejected["booking_intent"] == before

    # Clearing held on continue (explicitly or via day change) does not reserve the old hold.
    cleared = apply(
        mutation("continue", "book", service_action="set", service_ids=["gel"], time_action="clear"),
        mutation(service_action="set", service_ids=["trim"], time_action="set", start_at=HELD["iso"]),
        intent=before,
    )
    assert cleared["booking_commit_result"]["status"] == "committed"
    assert cleared["booking_intent"]["held"] is None
    assert cleared["booking_intent"]["next_requests"][0]["held"] == HELD

    day_changed = apply(
        mutation("continue", "book", service_action="set", service_ids=["gel"], day=NEW_DAY["iso"]),
        mutation(service_action="set", service_ids=["trim"], time_action="set", start_at=HELD["iso"]),
        intent=before,
    )
    assert day_changed["booking_commit_result"]["status"] == "committed"
    assert day_changed["booking_intent"]["held"] is None
    assert day_changed["booking_intent"]["next_requests"][0]["held"] == HELD


def test_move_continue_keep_held_rejects_target_with_matching_previous_at():
    before = active("move", target_id=None, previous_at=None, day=DAY, held=LATER_HOLD, asks=["which_appointment"])
    rejected = apply(
        mutation("continue", "move", time_action="keep", target_id=OTHER_TARGET_ID),
        intent=before,
    )
    assert rejected["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert rejected["booking_intent"] == before


def test_move_rejects_mismatched_replaces_appointment_id_on_hold():
    arts = [
        artifact(
            "appointment",
            [
                parse_time_result(PREVIOUS, purpose="target_booking"),
                resolve_target_result(TARGET, all_upcoming=[TARGET, OTHER_TARGET], applied_filters=["iso"]),
                parse_time_result(HELD, purpose="booking_slot"),
                hold_result(HELD, replaces_appointment_id=OTHER_TARGET_ID),
            ],
            action="validate_move",
        ),
    ]
    rejected = apply(
        mutation(kind="move", target_id=TARGET_ID, time_action="set", start_at=HELD["iso"]),
        artifacts=arts,
    )
    assert rejected["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}
    assert rejected["booking_intent"] is None


@pytest.mark.parametrize("move_op", ["op1", "op2"])
def test_failed_move_target_lookup_blocks_unique_fallback(move_op):
    appt_gel = {**TARGET, "service_ids": ["nail-son-gel"], "previous_at": LATER_HOLD}
    unique_art = [
        artifact(
            "appointment",
            [resolve_target_result(appt_gel, all_upcoming=[appt_gel])],
            action="validate_move",
            operation_id=move_op,
        ),
    ]
    failed = [{"domain": "service", "action": None, "purpose": "move_target", "operation_id": "op1"}]
    blocked = apply(
        mutation(kind="move", service_action="keep", time_action="keep", target_id=TARGET_ID),
        artifacts=unique_art,
        failed_calls=failed,
    )
    assert blocked["booking_commit_result"] == {"status": "rejected", "code": "invalid_booking_evidence"}

    clean = apply(
        mutation(kind="move", service_action="keep", time_action="keep", target_id=TARGET_ID),
        artifacts=unique_art,
    )
    assert clean["booking_commit_result"]["status"] == "committed"
    assert clean["booking_intent"]["target_id"] == TARGET_ID
