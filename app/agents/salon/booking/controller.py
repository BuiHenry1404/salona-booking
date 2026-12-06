"""Validate and commit current-turn booking state as one checkpoint patch."""

import json
from collections import defaultdict
from collections.abc import Sequence
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5

from pydantic import TypeAdapter, ValidationError

from app.agents.salon.booking.contracts import BookingMutationDict, TurnOutcomeDict
from app.agents.salon.shared.schemas import PendingOutcome
from app.core.clock import TZ, ensure_aware, to_local
from app.core.vi_format import format_vi_datetime
from app.models.appointment import Appointment
from app.models.proposal import Proposal

_OUTCOME = TypeAdapter(TurnOutcomeDict)
_TTL = timedelta(minutes=30)
_SERVICE_SCOPE = {"cancel_target": "resolve_cancel", "move_target": "validate_move"}
_TAINT_STATUSES = frozenset({"needs_confirmation", "ambiguous", "incomplete"})
_VALID_DOMAINS = frozenset({"appointment", "service", "shop_info"})


class _Rejected(ValueError):
    pass


def _bad_evidence() -> _Rejected:
    return _Rejected("invalid_booking_evidence")


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _db_moment(at: datetime) -> dict:
    return {"iso": to_local(at).isoformat(), "spoken": format_vi_datetime(at)}


def _day_moment(day_str: str) -> dict:
    parsed = date.fromisoformat(day_str)
    noon = datetime(parsed.year, parsed.month, parsed.day, 12, 0, tzinfo=TZ)
    return {
        "iso": day_str,
        "spoken": format_vi_datetime(noon).split(", ", 1)[0],
    }


def _parse_aware_iso(value: object) -> datetime:
    if not _text(value):
        raise _bad_evidence()
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise _bad_evidence() from exc
    if parsed.utcoffset() is None:
        raise _bad_evidence()
    return parsed


def _try_parse_aware_iso(value: object) -> datetime | None:
    if not _text(value):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed


def _utc_key(value: object) -> str:
    return _parse_aware_iso(value).astimezone(timezone.utc).isoformat()


def _try_utc_key(value: object) -> str | None:
    parsed = _try_parse_aware_iso(value)
    return parsed.astimezone(timezone.utc).isoformat() if parsed is not None else None


def _valid_day_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return value if value == parsed.isoformat() else None


def _valid_artifact(artifact: object, turn_id: str) -> bool:
    return (
        isinstance(artifact, dict)
        and artifact.get("turn_id") == turn_id
        and not artifact.get("stale")
        and not artifact.get("error")
        and artifact.get("status", "success") == "success"
        and artifact.get("domain") in _VALID_DOMAINS
    )


def _valid_entries(artifact: dict) -> list[dict]:
    entries = artifact.get("results")
    if not isinstance(entries, list):
        return []
    valid = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        data = entry.get("result")
        if (
            not isinstance(data, dict)
            or data.get("error")
            or data.get("stale")
            or entry.get("stale")
            or entry.get("error")
            or entry.get("status", "success") != "success"
        ):
            continue
        valid.append(entry)
    return valid


class _TurnFacts:
    """Server-side grounded facts indexed from current-turn specialist artifacts."""

    def __init__(self, artifacts: Sequence[dict], turn_id: str, failed_calls: Sequence[dict] = ()):
        self.services: dict[str, dict] = {}
        self.days: set[str] = set()
        self.holds_by_kind: dict[str, dict[str, list[dict]]] = {
            "book": defaultdict(list),
            "move": defaultdict(list),
        }
        self.targets_by_kind: dict[str, dict[str, dict]] = {"cancel": {}, "move": {}}

        turn_artifacts = [art for art in artifacts if _valid_artifact(art, turn_id)]
        service_arts = [art for art in turn_artifacts if art["domain"] == "service"]
        appt_arts = [art for art in turn_artifacts if art["domain"] == "appointment"]

        scope_service_lookup_seen: dict[tuple[str, str], bool] = defaultdict(bool)
        scope_identified_services: dict[tuple[str, str], set[str]] = defaultdict(set)

        # Pass 1: service catalog and target-service lookup scopes (including failed_calls)
        for call in failed_calls:
            if not isinstance(call, dict):
                continue
            if "turn_id" in call and call["turn_id"] != turn_id:
                continue
            purpose = call.get("purpose")
            if call.get("domain") == "service" and purpose in _SERVICE_SCOPE:
                op_id = call.get("operation_id") or "op1"
                scope_service_lookup_seen[(_SERVICE_SCOPE[purpose], op_id)] = True

        for art in service_arts:
            purpose = art.get("purpose")
            op_id = art.get("operation_id") or "op1"
            scope_key = (_SERVICE_SCOPE[purpose], op_id) if purpose in _SERVICE_SCOPE else None
            if scope_key is not None:
                scope_service_lookup_seen[scope_key] = True
            for entry in _valid_entries(art):
                tool = entry.get("source_tool")
                data = entry["result"]
                if tool == "get_service":
                    svc = data.get("service")
                    if isinstance(svc, dict) and _text(svc.get("id")):
                        sid = svc["id"]
                        self.services[sid] = svc
                        if scope_key is not None:
                            scope_identified_services[scope_key].add(sid)
                elif tool in {"search_services", "list_services"}:
                    rows = data.get("services")
                    if not isinstance(rows, list):
                        continue
                    valid_rows = [row for row in rows if isinstance(row, dict) and _text(row.get("id"))]
                    for row in valid_rows:
                        self.services[row["id"]] = row
                    if tool == "search_services" and scope_key is not None and len(rows) == 1 and len(valid_rows) == 1:
                        scope_identified_services[scope_key].add(valid_rows[0]["id"])

        # Pass 2: turn-wide booking taint and per-(action, operation_id) target criteria/failures/taint
        scope_tainted_booking_days: dict[str, set[str]] = defaultdict(set)
        scope_tainted_booking_any: dict[str, bool] = defaultdict(bool)

        scope_target_times: dict[tuple[str, str], set[str]] = defaultdict(set)
        scope_criteria_seen: dict[tuple[str, str], bool] = defaultdict(bool)
        scope_filter_failed: dict[tuple[str, str], bool] = defaultdict(bool)
        scope_tainted_target_days: dict[tuple[str, str], set[str]] = defaultdict(set)
        scope_tainted_target_any: dict[tuple[str, str], bool] = defaultdict(bool)

        for key, seen in scope_service_lookup_seen.items():
            if seen:
                scope_criteria_seen[key] = True
                if not scope_identified_services[key]:
                    scope_filter_failed[key] = True

        for art in appt_arts:
            action = art.get("action")
            op_id = art.get("operation_id") or "op1"
            entries = _valid_entries(art)

            if action in {"validate_book", "validate_move"}:
                for entry in entries:
                    if entry.get("source_tool") != "parse_time":
                        continue
                    data = entry["result"]
                    if data.get("purpose") == "booking_slot" and data.get("status") in _TAINT_STATUSES:
                        day_str = _valid_day_str(data.get("date"))
                        if day_str is not None:
                            scope_tainted_booking_days[action].add(day_str)
                        else:
                            scope_tainted_booking_any[action] = True

            if action in {"resolve_cancel", "validate_move"}:
                key = (action, op_id)
                for entry in entries:
                    tool = entry.get("source_tool")
                    data = entry["result"]
                    if tool == "parse_time" and data.get("purpose") == "target_booking":
                        scope_criteria_seen[key] = True
                        status = data.get("status")
                        if status == "valid":
                            utc = _try_utc_key(data.get("iso"))
                            if utc is not None:
                                scope_target_times[key].add(utc)
                            else:
                                scope_filter_failed[key] = True
                        elif status == "invalid":
                            scope_filter_failed[key] = True
                        elif status in _TAINT_STATUSES:
                            day_str = _valid_day_str(data.get("date"))
                            if day_str is not None:
                                scope_tainted_target_days[key].add(day_str)
                            else:
                                scope_tainted_target_any[key] = True
                    elif tool == "resolve_target":
                        applied = data.get("applied_filters")
                        if isinstance(applied, list) and applied:
                            scope_criteria_seen[key] = True
                            candidates = data.get("candidates")
                            if not isinstance(candidates, list) or len(candidates) == 0:
                                scope_filter_failed[key] = True

        turn_any_target_criteria_seen = any(scope_criteria_seen.values())
        turn_any_target_filter_failed = any(scope_filter_failed.values())

        # Pass 3: per-appointment artifact extraction for days, holds_by_kind, and targets_by_kind
        for art in appt_arts:
            action = art.get("action")
            op_id = art.get("operation_id") or "op1"
            entries = _valid_entries(art)

            if action in {"validate_book", "validate_move"}:
                kind = "book" if action == "validate_book" else "move"
                art_booking_times: set[str] = set()
                for entry in entries:
                    if entry.get("source_tool") != "parse_time":
                        continue
                    data = entry["result"]
                    if data.get("purpose") != "booking_slot":
                        continue
                    status = data.get("status")
                    if status != "invalid":
                        day_str = _valid_day_str(data.get("date"))
                        if day_str is not None:
                            self.days.add(day_str)
                    if status == "valid":
                        utc = _try_utc_key(data.get("iso"))
                        if utc is not None:
                            art_booking_times.add(utc)

                for entry in entries:
                    if entry.get("source_tool") != "hold_slot":
                        continue
                    held = entry["result"].get("held")
                    if not isinstance(held, dict):
                        continue
                    if not (_text(held.get("iso")) and _text(held.get("spoken"))):
                        continue
                    dt = _try_parse_aware_iso(held["iso"])
                    if dt is None:
                        continue
                    replaces = held.get("replaces_appointment_id")
                    if replaces is not None and not _text(replaces):
                        continue
                    utc = dt.astimezone(timezone.utc).isoformat()
                    local_day = to_local(dt).date().isoformat()
                    if (
                        utc in art_booking_times
                        and not scope_tainted_booking_any[action]
                        and local_day not in scope_tainted_booking_days[action]
                    ):
                        self.holds_by_kind[kind][utc].append({
                            "iso": held["iso"],
                            "spoken": held["spoken"],
                            "replaces_appointment_id": replaces,
                        })

            if action in {"resolve_cancel", "validate_move"}:
                kind = "cancel" if action == "resolve_cancel" else "move"
                key = (action, op_id)
                art_target_times: set[str] = set()
                for entry in entries:
                    if entry.get("source_tool") != "parse_time":
                        continue
                    data = entry["result"]
                    if data.get("purpose") == "target_booking" and data.get("status") == "valid":
                        utc = _try_utc_key(data.get("iso"))
                        if utc is not None:
                            art_target_times.add(utc)

                if scope_filter_failed[key] or scope_tainted_target_any[key]:
                    continue

                for entry in entries:
                    if entry.get("source_tool") != "resolve_target":
                        continue
                    data = entry["result"]
                    target = data.get("target")
                    candidates = data.get("candidates")
                    all_upcoming = data.get("all_upcoming")
                    applied = data.get("applied_filters")
                    selected_by = data.get("selected_by")
                    selected_service_id = data.get("selected_service_id")

                    if (
                        not isinstance(candidates, list)
                        or len(candidates) != 1
                        or not isinstance(candidates[0], dict)
                        or not isinstance(target, dict)
                        or not isinstance(applied, list)
                        or target.get("status") != "booked"
                        or not _text(target.get("appointment_id"))
                        or candidates[0].get("appointment_id") != target["appointment_id"]
                    ):
                        continue
                    ids = target.get("service_ids")
                    prev = target.get("previous_at")
                    if (
                        not isinstance(ids, list)
                        or not all(_text(v) for v in ids)
                        or not isinstance(prev, dict)
                        or not (_text(prev.get("iso")) and _text(prev.get("spoken")))
                    ):
                        continue
                    prev_dt = _try_parse_aware_iso(prev["iso"])
                    if prev_dt is None:
                        continue
                    prev_utc = prev_dt.astimezone(timezone.utc).isoformat()
                    prev_local_day = to_local(prev_dt).date().isoformat()
                    if prev_local_day in scope_tainted_target_days[key]:
                        continue

                    if not turn_any_target_criteria_seen and not turn_any_target_filter_failed:
                        if not (
                            applied == []
                            and selected_by == "unique"
                            and isinstance(all_upcoming, list)
                            and len(all_upcoming) == 1
                        ):
                            continue
                    elif scope_criteria_seen[key]:
                        if not applied or not set(applied) <= {"iso", "service"}:
                            continue
                        if scope_target_times[key]:
                            if "iso" not in applied or prev_utc not in art_target_times:
                                continue
                        if scope_service_lookup_seen[key]:
                            if (
                                "service" not in applied
                                or not _text(selected_service_id)
                                or selected_service_id not in scope_identified_services[key]
                                or selected_service_id not in ids
                            ):
                                continue
                        if "iso" in applied and prev_utc not in art_target_times:
                            continue
                        if "service" in applied and (
                            not _text(selected_service_id)
                            or selected_service_id not in scope_identified_services[key]
                            or selected_service_id not in ids
                        ):
                            continue
                    else:
                        continue

                    self.targets_by_kind[kind][target["appointment_id"]] = target


def _apply_appointment_fields(
    request: dict,
    mutation: BookingMutationDict,
    facts: _TurnFacts,
    used_holds: set[str],
    used_targets: set[str],
) -> list[str] | None:
    baseline = None
    target_id = mutation["target_id"]
    if target_id is not None:
        if request["kind"] == "book" or target_id in used_targets:
            raise _bad_evidence()
        target = facts.targets_by_kind[request["kind"]].get(target_id)
        if target is None:
            raise _bad_evidence()
        used_targets.add(target_id)
        baseline = list(target["service_ids"])
        if request["target_id"] != target["appointment_id"] and "service" in request.get("asks", []):
            request["asks"].remove("service")
        request["target_id"] = target["appointment_id"]
        request["previous_at"] = {
            "iso": target["previous_at"]["iso"],
            "spoken": target["previous_at"]["spoken"],
        }
    elif request.get("target_id"):
        if request["target_id"] in used_targets:
            raise _bad_evidence()
        used_targets.add(request["target_id"])

    time_action = mutation["time_action"]
    day = mutation["day"]
    start_at = mutation["start_at"]

    if time_action == "clear":
        request["held"] = None

    if day is not None:
        day_str = _valid_day_str(day)
        if day_str is None:
            raise _bad_evidence()
        if time_action != "set":
            if day_str not in facts.days:
                raise _bad_evidence()
            if (request["day"] or {}).get("iso") != day_str:
                request["held"] = None
            request["day"] = _day_moment(day_str)

    if time_action == "set":
        dt = _parse_aware_iso(start_at)
        key = dt.astimezone(timezone.utc).isoformat()
        if key in used_holds:
            raise _bad_evidence()
        candidates = facts.holds_by_kind[request["kind"]].get(key, [])
        hold = next(
            (h for h in candidates if h.get("replaces_appointment_id") in (None, request["target_id"])),
            None,
        )
        if hold is None:
            raise _bad_evidence()
        local = to_local(_parse_aware_iso(hold["iso"]))
        local_day = local.date().isoformat()
        if day is not None and day != local_day:
            raise _bad_evidence()
        used_holds.add(key)
        request["held"] = {"iso": hold["iso"], "spoken": hold["spoken"]}
        request["day"] = _day_moment(local_day)
    elif isinstance(request.get("held"), dict) and request["held"].get("iso"):
        held_key = _utc_key(request["held"]["iso"])
        if held_key in used_holds:
            raise _bad_evidence()
        used_holds.add(held_key)

    if (
        request["kind"] == "move"
        and request.get("previous_at") is not None
        and request.get("held") is not None
        and _utc_key(request["held"]["iso"]) == _utc_key(request["previous_at"]["iso"])
    ):
        raise _bad_evidence()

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


def build_retime_revision(
    proposal: Proposal,
    queue: list[dict],
    *,
    expires_at: datetime,
) -> dict:
    """Build a standalone re-time revision context carrying any queued requests."""
    local = to_local(proposal.start_at)
    day_iso = local.date().isoformat()
    prev = (
        {
            "iso": to_local(proposal.target_snapshot.start_at).isoformat(),
            "spoken": format_vi_datetime(proposal.target_snapshot.start_at),
        }
        if proposal.target_snapshot is not None
        else None
    )
    return {
        "kind": proposal.kind,
        "day": day_iso,
        "day_spoken": _day_moment(day_iso)["spoken"],
        "service_ids": list(proposal.service_ids or []),
        "target_id": proposal.appointment_id,
        "previous_at": prev,
        "next_requests": deepcopy(queue),
        "source_proposal_id": str(proposal.id),
        "expires_at": ensure_aware(expires_at).isoformat(),
    }


class BookingIntentController:
    """Resolve current-turn tool facts and atomically apply booking decisions.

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
        patch: dict = {
            "booking_intent": intent,
            "pending_outcome": raw,
            "booking_control_result": {"status": outcome.outcome, "decision": raw},
        }
        status = proposal.status
        if outcome.proposal_id != str(proposal.id):
            raise ValueError("Decision refers to a different proposal")
        if outcome.outcome in {"kept", "clarify"} and status == "pending":
            return patch
        expired = status == "expired" and outcome.reason == "expired"
        if status != outcome.outcome and not expired:
            return {"booking_intent": intent, "booking_control_result": {"status": "stale"}}

        queue = (
            deepcopy(intent["next_requests"])
            if intent is not None
            else (
                deepcopy(proposal.recovery.request.get("next_requests") or [])
                if proposal.recovery is not None
                else []
            )
        )
        patch["proposal_interrupt_payload"] = None
        patch["booking_intent"] = None
        patch["retime_revision"] = None
        deadline = ensure_aware(asked_at or proposal.updated_at) + _TTL
        promote_status = status in {"approved", "rejected"} or (
            status == "failed" and outcome.reason != "slot_taken"
        )
        if promote_status and queue:
            head, *tail = queue
            patch["booking_intent"] = {
                **head,
                "asks": missing(head),
                "next_requests": tail,
                "expires_at": deadline.isoformat(),
                "status": "collecting",
                "blocked_by_proposal_id": None,
            }
            return patch

        changing = status == "superseded"
        retry_slot = status == "failed" and outcome.reason == "slot_taken"
        if not (changing or retry_slot) or proposal.kind == "cancel":
            return patch
        patch["retime_revision"] = build_retime_revision(proposal, queue, expires_at=deadline)
        return patch

    def _persisted_target_services(self, request: dict, user_id: str, asked_at: datetime) -> list[str]:
        target = self._target_baseline
        if (
            target is None
            or target.user_id != user_id
            or target.status != "booked"
            or str(target.id) != request["target_id"]
            or not request["previous_at"]
            or target.start_at != _parse_aware_iso(request["previous_at"]["iso"])
            or target.start_at < asked_at
        ):
            raise _bad_evidence()
        return target.service_ids

    def _apply_services(
        self, request: dict, mutation: BookingMutationDict, facts: _TurnFacts,
        user_id: str, asked_at: datetime, baseline: list[str] | None,
    ) -> None:
        action = mutation["service_action"]
        ids = mutation["service_ids"]
        if bool(ids) != (action in ("set", "add")):
            raise _Rejected("invalid_booking_outcome")
        request["service_wanted"] = mutation["service_wanted"]
        if action == "keep":
            return
        if action == "clear":
            request["service_ids"] = []
            return

        if not all(_text(value) and value in facts.services for value in ids):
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
        self, intent: dict | None, outcome: TurnOutcomeDict, artifacts: Sequence[dict], *,
        failed_calls: Sequence[dict] = (), user_id: str, thread_id: str, turn_id: str,
        asked_at: datetime, pending_id: str | None,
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
        used_targets: set[str] = set()
        facts = _TurnFacts(artifacts, turn_id, failed_calls=failed_calls)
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
                baseline = _apply_appointment_fields(
                    request, mutation, facts, used_holds, used_targets,
                )
                self._apply_services(request, mutation, facts, user_id, asked_at, baseline)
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
