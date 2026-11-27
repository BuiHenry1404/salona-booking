"""Validate and commit current-turn booking evidence as one checkpoint patch."""

import json
from copy import deepcopy
from datetime import date, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from pydantic import TypeAdapter, ValidationError

from app.agents.salon.booking.contracts import BookingMutationDict, TurnOutcomeDict
from app.agents.salon.shared.schemas import PendingOutcome
from app.core.clock import ensure_aware, to_local
from app.core.vi_format import format_vi_datetime
from app.models.appointment import Appointment
from app.models.proposal import Proposal

_OUTCOME = TypeAdapter(TurnOutcomeDict)
_TTL = timedelta(minutes=30)
_SOURCES = {
    "svc": ("service", ("get_service", "list_services", "search_services")),
    "day": ("appointment", ("parse_time",)),
    "hold": ("appointment", ("hold_slot",)),
    "tgt": ("appointment", ("resolve_target",)),
}


class _Rejected(ValueError):
    pass


def _bad_evidence() -> _Rejected:
    return _Rejected("invalid_booking_evidence")


def _resolve(ref: str, kind: str, evidence: dict, turn_id: str) -> dict:
    record = evidence.get(ref)
    domain, sources = _SOURCES[kind]
    if not (
        ref.startswith(f"{kind}_")
        and isinstance(record, dict)
        and record.get("turn_id") == turn_id
        and record.get("domain") == domain
        and record.get("source_tool") in sources
        and record.get("status", "success") == "success"
        and not record.get("stale")
        and "error" not in record
    ):
        raise _bad_evidence()
    item = record.get("item")
    if not isinstance(item, dict) or "error" in item or item.get("stale"):
        raise _bad_evidence()
    return item


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _moment(item: dict) -> dict:
    if not _text(item.get("iso")) or not _text(item.get("spoken")):
        raise _bad_evidence()
    return {"iso": item["iso"], "spoken": item["spoken"]}


def _db_moment(at: datetime) -> dict:
    return {"iso": to_local(at).isoformat(), "spoken": format_vi_datetime(at)}


def _moment_datetime(moment: dict) -> datetime:
    try:
        parsed = datetime.fromisoformat(moment["iso"])
    except ValueError as exc:
        raise _bad_evidence() from exc
    if parsed.utcoffset() is None:
        raise _bad_evidence()
    return parsed


def _target_services(item: dict) -> list[str]:
    ids = item.get("service_ids")
    if (
        item.get("status") != "booked"
        or not _text(item.get("appointment_id"))
        or not isinstance(ids, list)
        or not all(_text(value) for value in ids)
        or not isinstance(item.get("previous_at"), dict)
    ):
        raise _bad_evidence()
    _moment_datetime(_moment(item["previous_at"]))
    return ids


def _appointment_fields(
    request: dict, refs: list[str], evidence: dict, turn_id: str, used_holds: set[str],
) -> list[str] | None:
    allowed = {
        "book": {"day", "hold"},
        "move": {"day", "hold", "tgt"},
        "cancel": {"tgt"},
    }[request["kind"]]
    items: dict[str, dict] = {}
    for ref in refs:
        kind = ref.split("_", 1)[0]
        if kind not in allowed or kind in items or ref in used_holds:
            raise _bad_evidence()
        items[kind] = _resolve(ref, kind, evidence, turn_id)
        if kind == "hold":
            used_holds.add(ref)

    baseline = None
    if "tgt" in items:
        target = items["tgt"]
        baseline = _target_services(target)
        if request["target_id"] != target["appointment_id"] and "service" in request.get("asks", []):
            request["asks"].remove("service")
        request["target_id"] = target["appointment_id"]
        request["previous_at"] = _moment(target["previous_at"])

    if "day" in items:
        day = _moment(items["day"])
        try:
            parsed_day = date.fromisoformat(day["iso"])
        except ValueError as exc:
            raise _bad_evidence() from exc
        if day["iso"] != parsed_day.isoformat():
            raise _bad_evidence()
        if (request["day"] or {}).get("iso") != day["iso"]:
            request["held"] = None
        request["day"] = day

    if "hold" in items:
        hold = items["hold"]
        replaces = hold.get("replaces_appointment_id")
        if replaces is not None and replaces != request["target_id"]:
            raise _bad_evidence()
        held = _moment(hold)
        local = to_local(_moment_datetime(held))
        request["held"] = held
        request["day"] = {
            "iso": local.date().isoformat(),
            "spoken": format_vi_datetime(local).split(", ", 1)[0],
        }
    return baseline


def _blank_request(kind: str, *, user_id: str, thread_id: str, turn_id: str, ordinal: int) -> dict:
    identity = json.dumps([user_id, thread_id, turn_id, ordinal], separators=(",", ":"))
    return {
        "intent_id": str(uuid5(NAMESPACE_URL, identity)),
        "kind": kind,
        "service_ids": [],
        "service_wanted": False,
        "day": None,
        "held": None,
        "target_id": None,
        "previous_at": None,
        "opened_turn_id": turn_id,
    }


def missing(intent: dict) -> list[str]:
    """Derive the fields a booking request still needs."""
    kind = intent["kind"]
    asks = []
    if kind in ("move", "cancel") and not (intent.get("target_id") and intent.get("previous_at")):
        asks.append("which_appointment")
    # A move usually keeps the target's services. Once validation found that
    # baseline unusable, keep collecting until a new target or service arrives.
    needs_services = ((kind == "book" and intent["service_wanted"])
                      or (kind == "move" and "service" in intent.get("asks", [])))
    if needs_services and not intent["service_ids"]:
        asks.append("service")
    if kind in ("book", "move") and not intent.get("held"):
        asks.append("time" if intent.get("day") else "day")
    return asks


def start_turn(intent: dict | None, asked_at: datetime) -> dict | None:
    """Expire the active intent or refresh its activity deadline."""
    asked_at = ensure_aware(asked_at)
    if intent is None or asked_at >= ensure_aware(datetime.fromisoformat(intent["expires_at"])):
        return None
    return {**deepcopy(intent), "expires_at": (asked_at + _TTL).isoformat()}


def _patch(intent: dict | None, status: str, **result) -> dict:
    return {"booking_intent": intent, "booking_commit_result": {"status": status, **result}}


class BookingIntentController:
    """Resolve trusted evidence and atomically apply booking decisions.

    The outer caller may provide a freshly read Appointment as the service
    baseline when the intent already holds a move target from an earlier turn.
    """

    def __init__(self, *, target_baseline: Appointment | None = None):
        self._target_baseline = target_baseline

    missing = staticmethod(missing)
    start_turn = staticmethod(start_turn)

    @staticmethod
    def apply_invalidations(intent: dict, validation: dict) -> dict:
        updated = deepcopy(intent)
        fields = validation["invalid_fields"]
        if "target_id" in fields:
            updated.update(target_id=None, previous_at=None)
        if "held" in fields:
            updated["held"] = None
        if "service_ids" in fields:
            updated["service_ids"] = list(validation["retained_service_ids"])
            if updated["kind"] == "move" and not updated["service_ids"]:
                updated["asks"] = ["service"]
        updated["asks"] = missing(updated)
        return updated

    @staticmethod
    def acknowledge(intent: dict, proposal: Proposal) -> dict:
        parked = None
        if intent["next_requests"]:
            parked = {**intent, "status": "proposal_pending", "blocked_by_proposal_id": str(proposal.id)}
        return _patch(parked, "committed", proposal_id=str(proposal.id))

    @staticmethod
    def after_decision(intent: dict | None, proposal: Proposal, outcome: PendingOutcome, *,
                       change: str | None, turn_id: str | None = None, asked_at: datetime | None = None) -> dict:
        """Apply a scoped durable decision to the request that produced its proposal."""
        raw = outcome.model_dump(mode="json")
        patch = {"booking_intent": intent, "pending_outcome": raw,
                 "booking_control_result": {"status": outcome.outcome, "decision": raw}}
        status = proposal.status
        if outcome.proposal_id != str(proposal.id):
            raise ValueError("Decision refers to a different proposal")
        if outcome.outcome in {"kept", "clarify"} and status == "pending":
            return patch
        expired = status == "expired" and outcome.reason == "expired"
        if status != outcome.outcome and not expired:
            return {"booking_intent": intent, "booking_control_result": {"status": "stale"}}

        queue = deepcopy(intent["next_requests"]) if intent else []
        patch["proposal_interrupt_payload"] = None
        patch["booking_intent"] = None
        deadline = ((asked_at or proposal.updated_at) + _TTL).isoformat()
        if status in {"approved", "rejected"} and queue:
            head, *tail = queue
            patch["booking_intent"] = {**head, "asks": missing(head), "next_requests": tail, "expires_at": deadline,
                                       "status": "collecting", "blocked_by_proposal_id": None}
            return patch

        changing = status == "superseded"
        retry_slot = status == "failed" and outcome.reason == "slot_taken"
        if not (changing or retry_slot) or proposal.kind == "cancel":
            return patch
        # A revision may choose the same facts again after a slot frees up. Give the new
        # customer request its own deterministic identity, so the closed assembly stays closed.
        origin = turn_id or str(proposal.id)
        revision = _blank_request(proposal.kind, user_id=proposal.user_id, thread_id=proposal.thread_id,
                                  turn_id=origin, ordinal=0)
        at = to_local(proposal.start_at)
        needs_service = changing and change in {"both", "service"}
        revision.update(
            held=_db_moment(at) if changing and change == "service" else None,
            day=deepcopy(intent["day"]) if intent and intent.get("day") else
                {"iso": at.date().isoformat(), "spoken": format_vi_datetime(at).split(", ", 1)[0]},
            service_ids=[] if needs_service else list(proposal.service_ids or []),
            service_wanted=proposal.kind == "book" and (needs_service or bool(proposal.service_ids)),
            target_id=proposal.appointment_id,
            previous_at=_db_moment(proposal.target_snapshot.start_at) if proposal.target_snapshot else None,
            next_requests=queue, status="collecting", blocked_by_proposal_id=None,
            asks=["service"] if needs_service else [], progress_turn_id=origin,
            expires_at=deadline,
        )
        revision["asks"] = missing(revision)
        patch["booking_intent"] = revision
        return patch

    def _persisted_target_services(self, request: dict, user_id: str, asked_at: datetime) -> list[str]:
        target = self._target_baseline
        if (
            target is None
            or target.user_id != user_id
            or target.status != "booked"
            or str(target.id) != request["target_id"]
            or not request["previous_at"]
            or target.start_at != _moment_datetime(request["previous_at"])
            or target.start_at < asked_at
        ):
            raise _bad_evidence()
        return target.service_ids

    def _apply_services(
        self, request: dict, mutation: BookingMutationDict, evidence: dict, turn_id: str,
        user_id: str, asked_at: datetime, baseline: list[str] | None,
    ) -> None:
        action = mutation["service_action"]
        refs = mutation["service_refs"]
        if bool(refs) != (action in ("set", "add")):
            raise _Rejected("invalid_booking_outcome")
        request["service_wanted"] = mutation["service_wanted"]
        if action == "keep":
            return
        if action == "clear":
            request["service_ids"] = []
            return

        ids = [_resolve(ref, "svc", evidence, turn_id).get("service_id") for ref in refs]
        if not all(_text(value) for value in ids):
            raise _bad_evidence()
        existing = []
        if action == "add":
            existing = request["service_ids"]
            if request["kind"] == "move" and not existing:
                existing = baseline if baseline is not None else self._persisted_target_services(
                    request, user_id, asked_at,
                )
        request["service_ids"] = list(dict.fromkeys([*existing, *ids]))

    def commit(
        self, intent: dict | None, outcome: TurnOutcomeDict, evidence: dict, *, user_id: str,
        thread_id: str, turn_id: str, asked_at: datetime, pending_id: str | None,
    ) -> dict:
        asked_at = ensure_aware(asked_at)
        refreshed = start_turn(intent, asked_at)
        before = intent if refreshed is not None else None

        try:
            decision = _OUTCOME.validate_python(outcome, strict=True)["booking"]
        except ValidationError:
            return _patch(before, "rejected", code="invalid_booking_outcome")

        if decision["action"] == "keep":
            return _patch(refreshed, "noop_keep")
        if decision["action"] == "clear":
            return _patch(None, "cleared", clear_reason=decision["clear_reason"])
        if pending_id is not None:
            return _patch(before, "rejected", code="must_decide_pending")

        mutations = decision["mutations"]
        allowed_first = {"open"} if refreshed is None else {"continue", "replace"}
        if mutations[0]["transition"] not in allowed_first:
            return _patch(before, "rejected", code="invalid_booking_outcome")

        requests: list[dict] = []
        used_holds: set[str] = set()
        try:
            for ordinal, mutation in enumerate(mutations):
                transition = mutation["transition"]
                kind = mutation["kind"]
                if transition == "continue":
                    if refreshed["kind"] != kind:
                        raise _Rejected("invalid_booking_outcome")
                    request = refreshed
                else:
                    request = _blank_request(
                        kind, user_id=user_id, thread_id=thread_id, turn_id=turn_id, ordinal=ordinal,
                    )
                baseline = _appointment_fields(
                    request, mutation["appointment_refs"], evidence, turn_id, used_holds,
                )
                self._apply_services(request, mutation, evidence, turn_id, user_id, asked_at, baseline)
                request.update(
                    asks=missing(request),
                    progress_turn_id=turn_id,
                    expires_at=(asked_at + _TTL).isoformat(),
                )
                requests.append(request)
        except _Rejected as exc:
            return _patch(before, "rejected", code=str(exc))

        current, *queued = requests
        current.update(
            next_requests=[*current.get("next_requests", []), *queued],
            status="collecting",
            blocked_by_proposal_id=None,
        )
        return _patch(current, "committed")
