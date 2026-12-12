"""Exercise checkpoint loss on both sides of durable Mongo transitions."""
import asyncio
import json
from datetime import timedelta

import pytest

from app.agents.salon.booking.lifecycle import prepare_proposal, reconcile
from app.agents.salon.orchestrator.decide import (
    apply_decision,
    decide_and_advance,
)
from app.agents.salon.shared.context import SnapshotHolder, pending_view
from app.agents.salon.shared.schemas import PendingOutcome
from app.agents.salon.turn.ledger import TurnLedger
from app.core.clock import now_utc
from app.services.appointment import AppointmentService
from app.services.proposal import ProposalService
from tests.salon.subagents import (
    a_user,
    default_hours,
    moment,
    seed_services,
    tomorrow_at,
)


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


def request(name, hour, service_ids: list[str] | None = None):
    held = moment(tomorrow_at(hour)) if hour else None
    return {
        "intent_id": name, "kind": "book",
        "service_ids": list(service_ids) if service_ids is not None else [],
        "service_wanted": True,
        "day": {"iso": tomorrow_at(11).date().isoformat(), "spoken": "ngày mai"},
        "held": held, "target_id": None, "previous_at": None, "asks": [],
        "opened_turn_id": "original", "progress_turn_id": "original",
        "expires_at": (now_utc() + timedelta(minutes=30)).isoformat(),
    }


def _req(ids, name, hour):
    return request(name, hour, service_ids=[ids["Sơn gel"]])


def active(*items):
    first, *queue = items
    return dict(first, next_requests=queue, status="collecting", blocked_by_proposal_id=None)


async def prepare(intent, scope):
    return await prepare_proposal(intent, **scope)


async def recover(state, scope):
    patch = await reconcile(state, **scope)
    json.dumps(patch)
    return patch


async def decision(scope, intent, proposal_id, label, change=None, *, turn_id="decision"):
    ledger = TurnLedger(scope["db"])
    await ledger.start(turn_id=turn_id, thread_id=scope["thread_id"], user_id=str(scope["user"].id),
                       asked_at=scope["asked_at"], kind="button")
    return await decide_and_advance({"booking_intent": intent}, proposal_id=proposal_id, label=label,
                                    change=change, ledger=ledger, turn_id=turn_id, **scope)


async def latest(scope):
    return await ProposalService(scope["db"]).latest(scope["user"], thread_id=scope["thread_id"])


@pytest.mark.parametrize("queue", [False, True])
async def test_recover_after_insert(scope, ids, queue):
    items = [_req(ids, "one", 10)]
    if queue:
        items.append(_req(ids, "two", 14))
    intent = active(*items)
    await scope["holder"].current()
    original = await prepare(intent, scope)
    proposal = await latest(scope)
    assert (await scope["holder"].current()).pending.id == str(proposal.id)
    for _ in range(2):
        patch = await recover({"booking_intent": intent}, scope)
        assert patch["booking_intent"] == original["booking_intent"]
        if queue:
            assert patch["booking_intent"] == dict(intent, status="proposal_pending",
                                                  blocked_by_proposal_id=str(proposal.id))
        else:
            assert patch["booking_intent"] is None
    assert await scope["db"].proposals.count_documents({}) == 1


async def check_decided_replay(scope, ids, cut_after_next, blocked_checkpoint):
    intent = active(_req(ids, "one", 10), _req(ids, "two", 14), _req(ids, "three", 16))
    parked = (await prepare(intent, scope))["booking_intent"]
    pending = (await scope["holder"].current()).pending
    ledger = TurnLedger(scope["db"])
    await ledger.start(turn_id="approved", thread_id="main", user_id=str(scope["user"].id),
                       asked_at=scope["asked_at"], kind="typed")
    outcome = await apply_decision(scope["db"], scope["user"], pending=pending, label="approve",
                                   ledger=ledger, turn_id="approved", thread_id="main", asked_at=scope["asked_at"])
    assert outcome.outcome == "approved"
    if cut_after_next:
        await recover({"booking_intent": parked}, scope)
    state = {"booking_intent": parked if blocked_checkpoint else intent}
    for _ in range(2):
        recovered = await recover(state, scope)
        next_p = await latest(scope)
        assert next_p.intent_id == "two"
        activity = (await ledger.record("approved")).asked_at
        assert recovered["booking_intent"] == dict(active(*intent["next_requests"]), status="proposal_pending",
                                                   expires_at=(activity + timedelta(minutes=30)).isoformat(),
                                                   blocked_by_proposal_id=str(next_p.id))
        assert recovered["booking_control_result"]["decision"]["appointment_id"] == outcome.appointment_id
    assert await scope["db"].appointments.count_documents({}) == 1
    assert await scope["db"].proposals.count_documents({}) == 2
    assert await scope["db"].salon_turns.count_documents({"decision.outcome": "approved"}) == 1


@pytest.mark.parametrize("blocked_checkpoint", [True, False])
async def test_recover_after_decision(scope, ids, blocked_checkpoint):
    await check_decided_replay(scope, ids, False, blocked_checkpoint)


@pytest.mark.parametrize("blocked_checkpoint", [True, False])
async def test_next_already_inserted(scope, ids, blocked_checkpoint):
    await check_decided_replay(scope, ids, True, blocked_checkpoint)


async def test_next_request_missing_time(scope, ids):
    # Only invalid head -> skipped, no collecting booking_intent, promotion_failures populated
    intent_only_bad = active(_req(ids, "one", 10), _req(ids, "two", None))
    parked = (await prepare(intent_only_bad, scope))["booking_intent"]
    patch = await decision(scope, parked, parked["blocked_by_proposal_id"], "reject")
    assert patch["booking_intent"] is None
    assert len(patch["promotion_failures"]) == 1
    assert patch["promotion_failures"][0]["kind"] == "book"
    assert patch["promotion_failures"][0]["reason"] == "missing_time"
    assert await scope["db"].proposals.count_documents({}) == 1


async def test_promotion_skips_invalid_head_and_promotes_next(scope, ids):
    intent_skip = active(_req(ids, "one-b", 11), _req(ids, "two-b", None), _req(ids, "three-b", 15))
    parked = (await prepare(intent_skip, scope))["booking_intent"]
    patch = await decision(scope, parked, parked["blocked_by_proposal_id"], "reject", turn_id="dec-2")
    assert patch["booking_intent"] is None
    assert len(patch["promotion_failures"]) == 1
    assert patch["promotion_failures"][0]["reason"] == "missing_time"
    assert (await latest(scope)).intent_id == "three-b"
    assert (await latest(scope)).status == "pending"


async def test_failed_approve_preserves_queue(scope, ids):
    intent = active(_req(ids, "one", 10), _req(ids, "two", 14))
    parked = (await prepare(intent, scope))["booking_intent"]
    pid = parked["blocked_by_proposal_id"]
    other = await a_user(scope["db"], phone="0987654321")
    await AppointmentService(scope["db"]).create(other, tomorrow_at(10), None)
    patch = await decision(scope, parked, pid, "approve")
    assert patch["pending_outcome"]["outcome"] == "failed"
    assert patch["pending_outcome"]["reason"] == "slot_taken"
    assert 0 < len(patch["pending_outcome"]["nearest"]) <= 3
    for item in (patch, await recover({"booking_intent": parked}, scope)):
        assert item["booking_intent"] is None
        rev = item["retime_revision"]
        assert rev["kind"] == "book"
        assert rev["day"] == tomorrow_at(10).date().isoformat()
        assert rev["service_ids"] == [ids["Sơn gel"]]
        assert rev["target_id"] is None
        assert rev["next_requests"] == intent["next_requests"]
        assert rev["source_proposal_id"] == pid
    assert await scope["db"].appointments.count_documents({}) == 1


@pytest.mark.parametrize("mode", ["service", "both", "time"])
async def test_change_from_cleared_intent_replays(scope, ids, mode):
    intent = active(_req(ids, "one", 15))
    assert (await prepare(intent, scope))["booking_intent"] is None
    pid = str((await latest(scope)).id)
    patch = await decision(scope, None, pid, "change", mode)
    assert patch["booking_intent"] is None
    rev = patch["retime_revision"]
    assert rev["kind"] == "book"
    assert rev["day"] == tomorrow_at(15).date().isoformat()
    assert rev["service_ids"] == [ids["Sơn gel"]]
    assert rev["source_proposal_id"] == pid
    state = {"booking_intent": None, "proposal_interrupt_payload": {"proposal_id": pid}}
    recovered = await recover(state, scope)
    assert recovered["booking_intent"] is None
    assert recovered["retime_revision"] == rev


async def test_same_intent_id_different_assembly_conflicts(scope, ids):
    intent = active(_req(ids, "one", 10), _req(ids, "two", 14))
    await prepare(intent, scope)
    unrelated = active(_req(ids, "one", 11))
    for patch in (await recover({"booking_intent": unrelated}, scope), await prepare(unrelated, scope)):
        assert patch["booking_intent"] == unrelated
        assert patch["booking_commit_result"]["code"] == "proposal_invariant_conflict"
    assert await scope["db"].proposals.count_documents({}) == 1


async def test_expired_clears_only_its_blocked_queue(scope, ids):
    intent = active(_req(ids, "one", 10), _req(ids, "two", 14))
    parked = (await prepare(intent, scope))["booking_intent"]
    proposal = await latest(scope)
    await scope["db"].proposals.update_one({"_id": proposal.id}, {"$set": {"expires_at": now_utc()}})
    patch = await recover({"booking_intent": parked}, scope)
    assert patch["booking_intent"] is None
    assert (await latest(scope)).status == "expired"


async def test_invalidation_stops_with_retained_services(scope, ids):
    intent = active(dict(_req(ids, "one", 10), service_ids=[ids["Sơn gel"], "missing"]))
    patch = await prepare(intent, scope)
    assert patch["booking_intent"]["service_ids"] == [ids["Sơn gel"]]
    assert patch["booking_intent"]["asks"] == []
    await recover(patch, scope)
    assert await scope["db"].proposals.count_documents({}) == 0


@pytest.mark.parametrize("mode", ["time", "service", "both"])
async def test_nullable_move_services_replay(scope, ids, mode):
    target = await AppointmentService(scope["db"]).create(scope["user"], tomorrow_at(9), None,
                                                          service_ids=[ids["Sơn gel"]])
    item = dict(_req(ids, "move", 12), kind="move", service_ids=[], service_wanted=False,
                target_id=str(target.id), previous_at=moment(target.start_at))
    intent = active(item, _req(ids, "next", 16))
    parked = (await prepare(intent, scope))["booking_intent"]
    assert (await latest(scope)).service_ids is None
    patch = await decision(scope, parked, parked["blocked_by_proposal_id"], "change", mode)
    assert patch["booking_intent"] is None
    rev = patch["retime_revision"]
    assert rev["service_ids"] == []
    assert rev["target_id"] == item["target_id"] and rev["previous_at"] == item["previous_at"]
    assert rev["next_requests"] == intent["next_requests"]
    recovered = await recover({"booking_intent": parked}, scope)
    assert recovered["booking_intent"] is None
    assert recovered["retime_revision"] == rev


async def test_foreign_and_stale_decisions_have_no_effect(scope, ids):
    intent = active(_req(ids, "one", 10), _req(ids, "two", 14))
    parked = (await prepare(intent, scope))["booking_intent"]
    pid = parked["blocked_by_proposal_id"]
    for other_scope in ({**scope, "thread_id": "foreign"},
                        {**scope, "user": await a_user(scope["db"], phone="0909000001")}):
        patch = await decision(other_scope, None, pid, "approve")
        assert patch.get("pending_outcome") is None
        assert patch["booking_control_result"]["status"] == "stale"
    unrelated = active(_req(ids, "one", 11))
    patch = await decision(scope, unrelated, pid, "approve")
    assert patch["booking_commit_result"]["code"] == "proposal_invariant_conflict"
    assert not await scope["db"].appointments.count_documents({})
    assert not await scope["db"].salon_turns.count_documents({"decision.outcome": {"$exists": True}})
    await ProposalService(scope["db"]).reject(scope["user"], pid, thread_id="main")
    patch = await decision(scope, parked, pid, "approve")
    assert patch.get("pending_outcome") is None
    assert not await scope["db"].appointments.count_documents({})


async def test_same_turn_cannot_reject_new_successor(scope, ids):
    await prepare(active(_req(ids, "one", 11)), scope)
    proposal = await latest(scope)
    patch = await decision(dict(scope, asked_at=proposal.created_at), None, str(proposal.id), "reject")
    assert patch["booking_control_result"]["status"] == "stale"
    assert (await latest(scope)).status == "pending"


async def test_promoted_request_inherits_latest_customer_activity(scope, ids):
    # The immutable queue snapshot may be older than 30 minutes after several inquiry turns.
    old = (scope["asked_at"] - timedelta(minutes=5)).isoformat()
    intent = active(
        _req(ids, "one", 10),
        dict(_req(ids, "two-bad", None), expires_at=old),
        dict(_req(ids, "three", 14), expires_at=old),
        dict(_req(ids, "four", 16), expires_at=old),
    )
    parked = (await prepare(intent, scope))["booking_intent"]
    patch = await decision(scope, parked, parked["blocked_by_proposal_id"], "reject")
    record = await TurnLedger(scope["db"]).record("decision")
    assert patch["booking_intent"]["intent_id"] == "three"
    assert patch["booking_intent"]["expires_at"] == (record.asked_at + timedelta(minutes=30)).isoformat()
    assert (await recover({"booking_intent": parked}, scope))["booking_intent"] == patch["booking_intent"]


async def test_recover_change_from_checkpoint_before_projection(scope, ids):
    state = await prepare(active(_req(ids, "one", 15)), scope)
    pid = state["booking_commit_result"]["proposal_id"]
    expected = await decision(scope, None, pid, "change", "service")
    recovered = await recover(state, scope)
    assert recovered["booking_intent"] == expected["booking_intent"]


async def test_simultaneous_decisions_only_winner_reports_approval(scope, ids):
    state = await prepare(active(_req(ids, "one", 10)), scope)
    pid = state["booking_commit_result"]["proposal_id"]
    patches = await asyncio.gather(*(decision(scope, None, pid, "approve", turn_id=name)
                                     for name in ("typed", "button")))
    statuses = sorted(patch["booking_control_result"]["status"] for patch in patches)
    assert statuses == ["approved", "stale"]
    assert await scope["db"].appointments.count_documents({}) == 1
    assert await scope["db"].salon_turns.count_documents({"decision.outcome": "approved"}) == 1


async def test_cancel_cannot_change_time(scope, ids):
    target = await AppointmentService(scope["db"]).create(scope["user"], tomorrow_at(9), None)
    intent = active(dict(_req(ids, "cancel", None), kind="cancel", service_ids=[], service_wanted=False,
                         target_id=str(target.id), previous_at=moment(target.start_at)))
    await prepare(intent, scope)
    pid = str((await latest(scope)).id)
    patch = await decision(scope, None, pid, "change", "time")
    assert patch["booking_control_result"]["code"] == "invalid_action_for_proposal"
    assert (await latest(scope)).status == "pending"
    assert await scope["db"].salon_turns.count_documents({"decision.outcome": {"$exists": True}}) == 0


async def test_conflict_alternatives_obey_mongo_hours(scope, ids, monkeypatch):
    from app.services.shop import ShopService
    service = ShopService(scope["db"])
    cached = await service.read_current_hours()

    async def stale_hours(self):
        return cached

    monkeypatch.setattr(ShopService, "get_hours", stale_hours)
    await prepare(active(_req(ids, "one", 10)), scope)
    pid = str((await latest(scope)).id)
    other = await a_user(scope["db"], phone="0987654321")
    await AppointmentService(scope["db"]).create(other, tomorrow_at(10), None)
    await service.set_hours("10:00", "12:00", [])
    patch = await decision(scope, None, pid, "approve")
    assert [slot["iso"] for slot in patch["pending_outcome"]["nearest"]] == [tomorrow_at(11).isoformat()]


async def test_replay_after_inactivity_does_not_offer_an_expired_queue(scope, ids):
    intent = active(_req(ids, "one", 10), _req(ids, "two", 14))
    parked = (await prepare(intent, scope))["booking_intent"]
    pid = parked["blocked_by_proposal_id"]
    await ProposalService(scope["db"]).reject(scope["user"], pid, thread_id="main")
    later = {**scope, "asked_at": scope["asked_at"] + timedelta(minutes=31)}
    patch = await recover({"booking_intent": parked}, later)
    assert patch["booking_intent"] is None
    assert patch["booking_control_result"]["decision"]["outcome"] == "rejected"
    assert await scope["db"].proposals.count_documents({}) == 1


@pytest.mark.parametrize("was_collecting", [False, True])
async def test_insert_replays_against_checkpoint_before_controller_commit(scope, ids, was_collecting):
    before = active(_req(ids, "A", None)) if was_collecting else None
    checkpoint = {"booking_intent": before} if was_collecting else {}
    expires = (scope["asked_at"] + timedelta(minutes=30)).isoformat()
    first = {
        **(before if was_collecting else _req(ids, "A", 10)),
        "held": moment(tomorrow_at(10)),
        "asks": [],
        "progress_turn_id": "turn-2",
        "expires_at": expires,
    }
    if not was_collecting:
        first["opened_turn_id"] = "turn-2"
    second = {
        **_req(ids, "B", 14),
        "opened_turn_id": "turn-2",
        "progress_turn_id": "turn-2",
        "expires_at": expires,
    }
    resolved = active(first, second)
    await prepare_proposal(resolved, previous_intent=before, **scope)
    pid = str((await latest(scope)).id)
    for _ in range(2):
        patch = await reconcile(checkpoint, recovery_turn_id="turn-2", **scope)
        assert patch["booking_intent"] == dict(resolved, status="proposal_pending", blocked_by_proposal_id=pid)
    # The correlated turn cannot replace an unrelated checkpoint or a different thread's intent.
    other = active(_req(ids, "foreign", None))
    assert (await reconcile({"booking_intent": other}, recovery_turn_id="turn-2", **scope)
            )["booking_commit_result"]["code"] == "proposal_invariant_conflict"
    assert not (await reconcile({}, recovery_turn_id="different", **scope)).get("booking_intent")
    assert not (await reconcile({}, recovery_turn_id="turn-2", **dict(scope, thread_id="other"))).get("booking_intent")
    assert await scope["db"].proposals.count_documents({}) == 1


@pytest.mark.parametrize(
    "was_collecting,successor_inserted",
    [(False, False), (False, True), (True, False), (True, True)],
)
@pytest.mark.parametrize("label,outcome", [("approve", "approved"), ("reject", "rejected")])
async def test_terminal_creation_receipt_recovers_queue(scope, ids, was_collecting, successor_inserted, label, outcome):
    before = active(_req(ids, "A", None)) if was_collecting else None
    checkpoint = {"booking_intent": before} if was_collecting else {}
    first = {**(before or _req(ids, "A", 10)), "held": moment(tomorrow_at(10)), "progress_turn_id": "creation"}
    queued = [_req(ids, "B", 14), _req(ids, "C", 16)]
    parked = (await prepare_proposal(active(first, *queued), previous_intent=before, **scope))["booking_intent"]
    pending = (await scope["holder"].current()).pending
    ledger = TurnLedger(scope["db"])
    await ledger.start(turn_id="decision", thread_id="main", user_id=str(scope["user"].id),
                       asked_at=scope["asked_at"], kind="typed")
    durable = await apply_decision(scope["db"], scope["user"], pending=pending, label=label,
                                   ledger=ledger, turn_id="decision", thread_id="main", asked_at=scope["asked_at"])
    assert durable.outcome == outcome
    next_id = None
    if successor_inserted:
        inserted = await reconcile({"booking_intent": parked}, **scope)
        next_id = inserted["booking_commit_result"]["proposal_id"]

    for _ in range(2):
        patch = await reconcile(checkpoint, recovery_turn_id="creation", **scope)
        next_id = next_id or patch["booking_commit_result"]["proposal_id"]
        assert patch["booking_committed_turn_id"] == "creation"
        assert patch["pending_outcome"] == durable.model_dump(mode="json")
        assert patch["booking_control_result"]["next_proposal_id"] == next_id
        intent = patch["booking_intent"]
        assert (intent["intent_id"], intent["status"], intent["blocked_by_proposal_id"]) == (
            "B", "proposal_pending", next_id,
        )
        assert intent["next_requests"] == [queued[1]]
    assert await scope["db"].appointments.count_documents({}) == (1 if label == "approve" else 0)
    assert await scope["db"].proposals.count_documents({}) == 2
    assert await scope["db"].salon_turns.count_documents({"decision.outcome": outcome}) == 1


@pytest.mark.parametrize("outcome", ["kept", "clarify"])
async def test_replayed_nonterminal_decision_clears_expired_queue(scope, ids, outcome):
    await prepare(active(_req(ids, "A", 10), _req(ids, "B", 14)), scope)
    proposal = await latest(scope)
    ledger = TurnLedger(scope["db"])
    await ledger.start(turn_id="decision", thread_id=scope["thread_id"], user_id=str(scope["user"].id),
                       asked_at=scope["asked_at"], kind="typed")
    await ledger.set_decision("decision", PendingOutcome(
        outcome=outcome, proposal_id=str(proposal.id), kind=proposal.kind,
        at=pending_view(proposal).at, service_ids=list(proposal.service_ids or []),
    ))
    await scope["db"].proposals.update_one({"_id": proposal.id}, {"$set": {"expires_at": now_utc()}})

    for _ in range(2):
        patch = await reconcile({}, recovery_turn_id="decision", **scope)
        assert patch["booking_intent"] is None
        assert patch["pending_outcome"]["outcome"] == "not_approvable"
        assert patch["pending_outcome"]["reason"] == "expired"
    assert (await latest(scope)).status == "expired"
    assert await scope["db"].proposals.count_documents({}) == 1
    assert (await TurnLedger(scope["db"]).record("decision")).decision.outcome == outcome


@pytest.mark.parametrize("outcome", ["kept", "clarify"])
async def test_replayed_nonterminal_decision_preserves_unrelated_projection(scope, ids, outcome):
    await prepare(active(_req(ids, "A", 10), _req(ids, "queued", 14)), scope)
    first = await latest(scope)
    ledger = TurnLedger(scope["db"])
    await ledger.start(turn_id="decision", thread_id=scope["thread_id"], user_id=str(scope["user"].id),
                       asked_at=scope["asked_at"], kind="typed")
    await ledger.set_decision("decision", PendingOutcome(
        outcome=outcome, proposal_id=str(first.id), kind=first.kind,
        at=pending_view(first).at, service_ids=list(first.service_ids or []),
    ))
    await scope["db"].proposals.update_one({"_id": first.id}, {"$set": {"expires_at": now_utc()}})

    other = active(dict(_req(ids, "B", 16), progress_turn_id="later"))
    checkpoint = await prepare(other, scope)
    other_id = checkpoint["booking_commit_result"]["proposal_id"]
    checkpoint.update(booking_committed_turn_id="later", proposal_interrupt_payload={"proposal_id": other_id})
    assert checkpoint["booking_intent"] is None

    patch = await reconcile(checkpoint, recovery_turn_id="decision", **scope)
    assert patch["booking_commit_result"]["code"] == "proposal_invariant_conflict"
    restored = {**checkpoint, **patch}
    assert restored["booking_intent"] is None
    assert restored["proposal_interrupt_payload"]["proposal_id"] == other_id
    assert "pending_outcome" not in patch
    assert (await latest(scope)).status == "pending"


@pytest.mark.parametrize("action", ["change", "failed", "approve", "reject"])
@pytest.mark.parametrize("with_queue", [True, False])
async def test_exact_decision_replays_after_gate_cleared_all_pointers(scope, ids, action, with_queue):
    resolved = active(_req(ids, "A", 10), _req(ids, "B", 15)) if with_queue else active(_req(ids, "A", 10))
    parked = (await prepare(resolved, scope))["booking_intent"]
    pid = str((await latest(scope)).id)
    if action == "failed":
        other = await a_user(scope["db"], phone="0987654321")
        await AppointmentService(scope["db"]).create(other, tomorrow_at(10), None)
    expected = await decision(scope, parked, pid, "approve" if action == "failed" else action, "service")
    for _ in range(2):
        patch = await reconcile({}, recovery_turn_id="decision", **scope)
        assert patch["booking_intent"] == expected["booking_intent"]
        assert patch["booking_control_result"] == expected["booking_control_result"]
        assert patch["pending_outcome"] == expected["pending_outcome"]
    assert not (await reconcile({}, recovery_turn_id="new-customer-action", **scope)).get("pending_outcome")
    assert not (await reconcile({}, recovery_turn_id="decision", **dict(scope, thread_id="other"))).get("pending_outcome")
    assert await scope["db"].salon_turns.count_documents({"decision.outcome": {"$exists": True}}) == 1


async def test_replay_of_decision_cannot_attach_to_unrelated_new_pending(scope, ids):
    await prepare(active(_req(ids, "A", 10)), scope)
    await decision(scope, None, str((await latest(scope)).id), "change", "service")
    other = active(dict(_req(ids, "another", 16), progress_turn_id="later"))
    await prepare(other, scope)
    patch = await reconcile({}, recovery_turn_id="decision", **scope)
    assert patch["booking_commit_result"]["code"] == "proposal_invariant_conflict"
    assert not patch.get("pending_outcome") and not patch.get("booking_intent")
    assert (await latest(scope)).intent_id == "another"


async def test_decision_then_same_turn_replacement_replays_both_writes(scope, ids):
    from langchain_core.messages import HumanMessage, ToolMessage

    from app.agents.salon.booking.lifecycle import _digest, submit_proposal

    await prepare(active(_req(ids, "A", 10)), scope)
    pid = str((await latest(scope)).id)
    changed = await decision(scope, None, pid, "change", "time")
    assert changed["booking_intent"] is None
    new_at = tomorrow_at(16)
    msgs = [
        HumanMessage("Đổi sang 4h chiều"),
        ToolMessage(
            content="{}",
            artifact={
                "turn_id": "decision", "domain": "appointment", "subagent_status": "ok", "question_fields": [],
                "results": [{"source_tool": "parse_time", "result": {
                    "status": "valid", "purpose": "booking_slot",
                    "iso": new_at.isoformat(), "date": new_at.date().isoformat(), "time": "16:00", "spoken": "4 giờ chiều",
                }}],
            },
            name="appointment_task", tool_call_id="c1", status="success",
        ),
    ]
    await submit_proposal(
        db=scope["db"], user=scope["user"], thread_id=scope["thread_id"], turn_id="decision",
        asked_at=scope["asked_at"], holder=scope["holder"], messages=msgs,
        retime_revision=changed["retime_revision"], previous_digest=_digest(changed["booking_intent"]),
        kind="book", start_at=new_at.isoformat(), service_ids=[ids["Sơn gel"]],
    )
    replacement = await latest(scope)
    patch = await reconcile({}, recovery_turn_id="decision", **scope)
    assert patch["pending_outcome"]["proposal_id"] == pid
    assert patch["booking_commit_result"]["proposal_id"] == str(replacement.id)
    assert patch["booking_intent"] is None
    assert await scope["db"].proposals.count_documents({}) == 2


async def test_failed_approve_non_slot_taken_promotes_queue(scope, ids):
    appts = AppointmentService(scope["db"])
    target = await appts.create(scope["user"], tomorrow_at(9), None, service_ids=[ids["Sơn gel"]])
    move_req = dict(_req(ids, "mv-1", 12), kind="move", service_ids=[], service_wanted=False,
                    target_id=str(target.id), previous_at=moment(target.start_at))
    intent = active(move_req, _req(ids, "next", 16))
    parked = (await prepare(intent, scope))["booking_intent"]
    # Target appointment changes out-of-band before approval -> TARGET_CHANGED (reason=None != "slot_taken")
    await appts.reschedule(scope["user"], str(target.id), tomorrow_at(11), None)
    patch = await decision(scope, parked, parked["blocked_by_proposal_id"], "approve")
    assert patch["pending_outcome"]["outcome"] == "failed"
    assert patch["pending_outcome"]["reason"] is None
    assert patch["booking_intent"] is None
    assert (await latest(scope)).intent_id == "next"
    assert (await latest(scope)).status == "pending"


async def test_replay_turn_persists_promotion_failures_on_ledger(scope, ids):
    appts = AppointmentService(scope["db"])
    a_block = await appts.create(scope["user"], tomorrow_at(10), None, service_ids=[ids["Sơn gel"]])
    a_move = await appts.create(scope["user"], tomorrow_at(14), None, service_ids=[ids["Sơn gel"]])
    can_req = dict(_req(ids, "can-1", None), kind="cancel", service_ids=[], service_wanted=False,
                   target_id=str(a_block.id), previous_at=moment(a_block.start_at))
    dep_move = dict(_req(ids, "mv-dep", 10), kind="move", service_ids=[], service_wanted=False,
                    target_id=str(a_move.id), previous_at=moment(a_move.start_at))
    parked = (await prepare(active(can_req, dep_move), scope))["booking_intent"]

    pending = (await scope["holder"].current()).pending
    ledger = TurnLedger(scope["db"])
    await ledger.start(turn_id="dec-crash", thread_id="main", user_id=str(scope["user"].id),
                       asked_at=scope["asked_at"], kind="button")
    await apply_decision(scope["db"], scope["user"], pending=pending, label="reject",
                         ledger=ledger, turn_id="dec-crash", thread_id="main", asked_at=scope["asked_at"])

    patch = await reconcile({"booking_intent": parked}, recovery_turn_id="dec-crash", **scope)
    assert patch["booking_intent"] is None
    assert len(patch["promotion_failures"]) == 1
    assert patch["promotion_failures"][0]["reason"] == "slot_taken"
    assert patch["promotion_failures"][0]["nearest"]
    assert patch["pending_outcome"]["promotion_failures"] == patch["promotion_failures"]
    saved = await ledger.record("dec-crash")
    assert len(saved.decision.promotion_failures) == 1
    assert saved.decision.promotion_failures[0].reason == "slot_taken"
