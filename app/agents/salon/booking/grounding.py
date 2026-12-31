"""Truth-grounding checks, collision checks, and tool payload builders for proposal submission.

Every check here is purely deterministic (zero regexes, zero LLM calls) and validates
`propose_book` / `propose_move` / `propose_cancel` arguments against verified tool
artifacts from recent turns plus live MongoDB records.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from langchain_core.messages import BaseMessage, ToolMessage

from app.agents.salon.shared.artifacts import grounded_service_rows, turn_openers
from app.core.clock import ensure_aware, to_local
from app.core.errors import AppError
from app.core.slots import booking_slot_keys, quantize
from app.core.vi_format import format_vi_datetime
from app.models.proposal import Proposal
from app.models.service import canonical_service_id
from app.models.user import User
from app.services.appointment import AppointmentService


def utc_iso(value: str | datetime) -> str:
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    return ensure_aware(dt).astimezone(timezone.utc).isoformat()


def is_valid_start_iso(value: str | None) -> datetime | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return to_local(dt) if dt.utcoffset() is not None else None


def slot_keys_safe(dt: datetime | None) -> set[str]:
    if dt is None:
        return set()
    try:
        return set(booking_slot_keys(dt))
    except AppError:
        return set()


def recent_turn_artifacts(messages: Sequence[BaseMessage], turns: int = 3) -> list[dict]:
    """Return non-error, non-stale tool artifacts from the last `turns` customer turns."""
    openers = turn_openers(messages)
    start = openers[-min(turns, len(openers))] if openers else 0
    return [
        m.artifact
        for m in messages[start:]
        if isinstance(m, ToolMessage)
        and m.status == "success"
        and isinstance(m.artifact, dict)
        and not m.artifact.get("error")
        and not m.artifact.get("stale")
    ]


def valid_entries(artifact: dict) -> list[dict]:
    return [
        entry
        for entry in artifact.get("results", [])
        if isinstance(entry, dict)
        and isinstance(entry.get("result"), dict)
        and not entry.get("error")
        and not entry.get("stale")
        and entry.get("status", "success") == "success"
        and not entry["result"].get("error")
    ]


# ---------------------------------------------------------------------------
# Tool response & artifact builders
# ---------------------------------------------------------------------------


def refusal(
    turn_id: str,
    kind: str,
    error: str,
    *,
    hint: str | None = None,
    at: dict | None = None,
    nearest: list[dict] | None = None,
    target_id: str | None = None,
    question_fields: Sequence[str] | None = None,
    extra: dict | None = None,
) -> tuple[dict, dict]:
    """Build a structured refusal without an `error` key on artifact so verifier retains hints."""
    content: dict[str, Any] = {"error": error}
    if hint:
        content["hint"] = hint
    if nearest is not None:
        content["nearest"] = nearest
    if extra:
        content.update(extra)
    artifact: dict[str, Any] = {
        "turn_id": turn_id,
        "domain": "proposal",
        "status": "refused",
        "kind": kind,
        "reason": error,
        "at": at,
        "target_id": target_id,
        "nearest": nearest or [],
    }
    if question_fields:
        artifact["question_fields"] = list(question_fields)
    return content, artifact


def proposed_response(
    *,
    turn_id: str,
    proposal: Proposal,
    svc_names: list[str],
    inherited_summary: list[dict],
) -> tuple[dict, dict]:
    local_start = to_local(proposal.start_at)
    spoken = format_vi_datetime(local_start)
    return {
        "status": "proposed",
        "proposal_id": str(proposal.id),
        "kind": proposal.kind,
        "when": spoken,
        "services": svc_names,
        "inherited_queue": inherited_summary,
    }, {
        "turn_id": turn_id,
        "domain": "proposal",
        "status": "proposed",
        "proposal_id": str(proposal.id),
        "kind": proposal.kind,
        "at": {"iso": local_start.isoformat(), "spoken": spoken},
        "service_ids": list(proposal.service_ids or []),
        "target_id": proposal.appointment_id,
    }


def queued_response(
    *,
    turn_id: str,
    after_proposal_id: str,
    position: int,
    kind: str,
    at: dict | None,
    when: str,
    svc_names: list[str],
    service_ids: list[str],
    target_id: str | None,
    depends_on: str | None,
) -> tuple[dict, dict]:
    out_content: dict[str, Any] = {
        "status": "queued",
        "position": position,
        "after_proposal_id": after_proposal_id,
        "kind": kind,
        "when": when,
        "services": svc_names,
    }
    if depends_on:
        out_content["depends_on"] = depends_on
    return out_content, {
        "turn_id": turn_id,
        "domain": "proposal",
        "status": "queued",
        "after_proposal_id": after_proposal_id,
        "kind": kind,
        "at": at,
        "service_ids": service_ids,
        "target_id": target_id,
    }


# ---------------------------------------------------------------------------
# Evidence grounding & collision checks
# ---------------------------------------------------------------------------


def time_grounded(recent: Sequence[dict], parsed_at: datetime) -> tuple[bool, str | None]:
    want_utc = utc_iso(parsed_at)
    want_hm = (parsed_at.date().isoformat(), parsed_at.strftime("%H:%M"))
    valid_isos: set[str] = set()
    latest_status_by_hm: dict[tuple[str, str], str] = {}
    for art in recent:
        if art.get("domain") != "appointment":
            continue
        for entry in valid_entries(art):
            if entry.get("source_tool") != "parse_time":
                continue
            res = entry["result"]
            st = res.get("status")
            if res.get("date") and res.get("time") and isinstance(st, str):
                latest_status_by_hm[(res["date"], res["time"])] = st
            if st == "valid" and res.get("iso"):
                valid_isos.add(utc_iso(res["iso"]))
    if latest_status_by_hm.get(want_hm) == "needs_confirmation":
        return False, "Time was approximate (needs_confirmation); ask the customer to confirm an exact time before proposing."
    if want_utc not in valid_isos:
        return False, "Validate the exact slot with appointment_task before proposing."
    return True, None


def target_grounded(
    recent: Sequence[dict],
    current_only: Sequence[dict],
    target_id: str,
    active_rev: dict | None,
) -> bool:
    if active_rev and active_rev.get("target_id") == target_id:
        return True
    turn_rt = [
        entry["result"]
        for art in current_only
        if art.get("domain") == "appointment"
        for entry in valid_entries(art)
        if entry.get("source_tool") == "resolve_target"
    ]
    pool = turn_rt if turn_rt else [
        entry["result"]
        for art in recent
        if art.get("domain") == "appointment"
        for entry in valid_entries(art)
        if entry.get("source_tool") == "resolve_target"
    ]
    grounded_targets = {
        (r["target"]["appointment_id"] if isinstance(r.get("target"), dict) else r.get("target"))
        for r in pool
        if r.get("target")
    }
    return target_id in grounded_targets


def services_grounded(
    recent: Sequence[dict],
    sids: Sequence[str],
    target_appt,
    active_rev: dict | None,
) -> bool:
    grounded_sids: set[str] = set()
    if target_appt is not None:
        grounded_sids.update(canonical_service_id(s) for s in target_appt.service_ids)
    if active_rev is not None:
        grounded_sids.update(canonical_service_id(s) for s in (active_rev.get("service_ids") or []))
    for art in recent:
        for row in grounded_service_rows(art):
            grounded_sids.add(canonical_service_id(row["id"]))
    return all(canonical_service_id(sid) in grounded_sids for sid in sids)


def is_swap_conflict(
    own_id: str,
    target_appt,
    turn_committed_items: Sequence[dict],
    current_only: Sequence[dict],
) -> bool:
    if target_appt is None:
        return False
    target_keys = slot_keys_safe(quantize(target_appt.start_at))
    if not target_keys:
        return False
    for it in turn_committed_items:
        if it.get("kind") == "move" and it.get("target_id") == own_id and isinstance(it.get("held"), dict):
            dt = is_valid_start_iso(it["held"].get("iso"))
            if dt is not None and (slot_keys_safe(quantize(dt)) & target_keys):
                return True
    for art in current_only:
        if (
            art.get("domain") == "proposal"
            and art.get("status") == "refused"
            and art.get("kind") == "move"
            and art.get("target_id") == own_id
            and isinstance(art.get("at"), dict)
        ):
            dt = is_valid_start_iso(art["at"].get("iso"))
            if dt is not None and (slot_keys_safe(quantize(dt)) & target_keys):
                return True
    return False


async def check_target_grounding(
    appts: AppointmentService,
    user: User,
    *,
    turn_id: str,
    kind: str,
    target_id: str | None,
    parsed_at: datetime | None,
    moment: dict | None,
    asked_at: datetime,
    recent: Sequence[dict],
    current_only: Sequence[dict],
    active_rev: dict | None,
) -> tuple[Any, dict | None, tuple[dict, dict] | None]:
    """Validate ownership, upcoming status, grounding, and non-identical time for move/cancel."""
    if kind not in {"move", "cancel"}:
        return None, None, None
    if not target_id:
        return None, None, refusal(
            turn_id, kind, "unverified_target", at=moment, target_id=target_id,
            hint="Resolve the exact appointment with appointment_task before proposing.",
        )
    target_appt = await appts.get_by_id(target_id)
    if (
        target_appt is None
        or target_appt.user_id != str(user.id)
        or target_appt.status != "booked"
        or ensure_aware(target_appt.start_at) <= ensure_aware(asked_at)
    ):
        return None, None, refusal(
            turn_id, kind, "unverified_target", at=moment, target_id=target_id,
            hint="Target appointment is not an upcoming booked appointment.",
        )
    if not target_grounded(recent, current_only, target_id, active_rev):
        return None, None, refusal(
            turn_id, kind, "unverified_target", at=moment, target_id=target_id,
            hint="Resolve the exact appointment with appointment_task before proposing.",
        )
    prev_local = to_local(target_appt.start_at)
    prev_moment = {"iso": prev_local.isoformat(), "spoken": format_vi_datetime(prev_local)}
    if kind == "move" and parsed_at is not None and utc_iso(parsed_at) == utc_iso(prev_local):
        return None, None, refusal(
            turn_id, kind, "same_time", at=moment, target_id=target_id,
            hint="New time is identical to the existing appointment's time.",
        )
    return target_appt, prev_moment, None


async def check_service_grounding(
    appts: AppointmentService,
    *,
    turn_id: str,
    kind: str,
    sids: Sequence[str],
    moment: dict | None,
    target_id: str | None,
    target_appt,
    active_rev: dict | None,
    recent: Sequence[dict],
    current_only: Sequence[dict],
    messages: Sequence[BaseMessage],
) -> tuple[dict, dict] | None:
    """Validate active catalog ids, grounding, and unresolved/failed service lookups."""
    if sids:
        catalog_map = await appts.catalog.find_by_ids(sids)
        if any(sid not in catalog_map or not catalog_map[sid].active for sid in sids):
            return refusal(
                turn_id, kind, "unknown_service", at=moment, target_id=target_id,
                hint="One or more service_ids are invalid or inactive.",
            )
        if not services_grounded(recent, sids, target_appt, active_rev):
            return refusal(
                turn_id, kind, "unverified_service", at=moment, target_id=target_id,
                hint="Look up services with service_task before proposing.",
            )
        return None

    if kind not in {"book", "move"}:
        return None

    want_purpose = "book" if kind == "book" else "change_service"
    for art in current_only:
        if art.get("domain") != "service":
            continue
        art_purpose = art.get("purpose")
        is_need_info_service = (
            art.get("subagent_status") == "need_info"
            and "service" in (art.get("question_fields") or [])
        )
        if (
            art_purpose == want_purpose
            and (is_need_info_service or not grounded_service_rows(art))
        ) or (art_purpose is None and is_need_info_service):
            return refusal(
                turn_id, kind, "service_needs_clarification",
                at=moment, target_id=target_id, question_fields=["service"],
                hint=(
                    "The customer named a service that has not been uniquely identified yet. "
                    "Ask the customer which specific service they want before calling "
                    "propose_book or propose_move."
                ),
            )
    if any(
        isinstance(msg, ToolMessage)
        and msg.name == "service_task"
        and isinstance(msg.artifact, dict)
        and msg.artifact.get("turn_id") == turn_id
        and msg.artifact.get("domain") == "service"
        and msg.artifact.get("purpose") == want_purpose
        and not msg.artifact.get("stale")
        and (msg.status == "error" or bool(msg.artifact.get("error")))
        for msg in messages
    ):
        return refusal(
            turn_id, kind, "service_lookup_failed",
            at=moment, target_id=target_id,
            hint=(
                "The service lookup failed this turn; do not create a booking or move "
                "without the customer's service. Retry service_task or ask the customer "
                "to clarify."
            ),
        )
    return None


def check_collisions(
    collision_items: Sequence[dict],
    *,
    turn_id: str,
    kind: str,
    target_id: str | None,
    parsed_at: datetime | None,
    moment: dict | None,
) -> tuple[dict, dict] | None:
    """Reject duplicate targets or overlapping 60-minute slot frames in the pending queue."""
    if target_id and any(it.get("target_id") == target_id for it in collision_items):
        return refusal(turn_id, kind, "duplicate_target", at=moment, target_id=target_id)
    if parsed_at is not None:
        new_keys = slot_keys_safe(parsed_at)
        if new_keys:
            for it in collision_items:
                if it.get("kind") in {"book", "move"} and isinstance(it.get("held"), dict) and it["held"].get("iso"):
                    old_keys = slot_keys_safe(is_valid_start_iso(it["held"]["iso"]))
                    if new_keys & old_keys:
                        return refusal(turn_id, kind, "duplicate_slot", at=moment, target_id=target_id)
    return None


async def service_names(
    appts: AppointmentService,
    service_ids: list[str] | None,
    target_appt=None,
    *,
    target_id: str | None = None,
) -> list[str]:
    ids = [canonical_service_id(s) for s in service_ids] if service_ids else []
    if not ids:
        if target_appt is not None:
            ids = [canonical_service_id(s) for s in target_appt.service_ids]
        elif target_id:
            appt = await appts.get_by_id(target_id)
            if appt is not None:
                ids = [canonical_service_id(s) for s in appt.service_ids]
    if not ids:
        return []
    found = await appts.catalog.lookup_by_ids(ids)
    return [found[sid].name for sid in ids if sid in found]


async def queue_summary(appts: AppointmentService, items: Sequence[dict]) -> list[dict]:
    out = []
    for q in items:
        when = (q.get("held") or q.get("previous_at") or {}).get("spoken")
        names = await service_names(appts, q.get("service_ids"), target_id=q.get("target_id"))
        out.append({"kind": q.get("kind"), "when": when, "services": names})
    return out
