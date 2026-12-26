"""Lightweight turn-artifact readers shared across context, booking, turn, and verify_reply."""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence

from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage

from app.agents.salon.shared.schemas import (
    Moment,
    ProposalFact,
    ServiceFact,
    TimeFact,
    TurnFact,
)

VERIFY_HINT_MARK = "salon_verify_hint"
BUTTON_MARK = "salon_button"
SUMMARY_SOURCE = "summarization"
_PROPOSE_TOOL_NAMES = frozenset({"propose_book", "propose_move", "propose_cancel"})


def is_verify_hint(message: BaseMessage) -> bool:
    return isinstance(message, HumanMessage) and VERIFY_HINT_MARK in message.additional_kwargs


def is_summary(message: BaseMessage) -> bool:
    return (
        isinstance(message, HumanMessage)
        and message.additional_kwargs.get("lc_source") == SUMMARY_SOURCE
    )


def opens_turn(message: BaseMessage) -> bool:
    return isinstance(message, HumanMessage) and not is_verify_hint(message) and not is_summary(message)


def turn_openers(messages: Sequence[BaseMessage]) -> list[int]:
    return [i for i, message in enumerate(messages) if opens_turn(message)]


def _valid_artifact(message: BaseMessage) -> dict | None:
    if not isinstance(message, ToolMessage) or message.status != "success":
        return None
    artifact = message.artifact
    if (
        not isinstance(artifact, dict)
        or artifact.get("stale")
        or artifact.get("error")
        or artifact.get("status") == "error"
    ):
        return None
    domain = artifact.get("domain")
    if domain in {"appointment", "service", "shop_info"}:
        return artifact if message.name == f"{domain}_task" else None
    if domain == "proposal":
        if message.name in _PROPOSE_TOOL_NAMES and artifact.get("status") in {"proposed", "queued", "refused"}:
            return artifact
    return None


def current_artifacts(messages: Sequence[BaseMessage], turn_id: str) -> Iterator[dict]:
    """Read only valid specialist and proposal ToolMessages stamped by this server turn."""
    for message in messages:
        artifact = _valid_artifact(message)
        if artifact is not None and artifact.get("turn_id") == turn_id:
            yield artifact


def recent_artifacts(messages: Sequence[BaseMessage], turn_id: str, *, turns: int = 3) -> list[dict]:
    """Read valid specialist and proposal artifacts from this turn and the previous (turns - 1) turns."""
    openers = turn_openers(messages)
    window = messages[openers[-turns:][0]:] if openers else messages
    out: list[dict] = []
    for message in window:
        artifact = _valid_artifact(message)
        if artifact is not None:
            out.append(artifact)
    return out


def grounded_service_rows(artifact: dict) -> list[dict]:
    """Return service rows uniquely grounded by a valid service subagent artifact."""
    if artifact.get("domain") != "service":
        return []
    rows_out: list[dict] = []
    for entry in artifact.get("results", []):
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("result"), dict)
            or entry.get("error")
            or entry.get("stale")
            or entry.get("status", "success") != "success"
        ):
            continue
        res = entry["result"]
        if res.get("error") or res.get("stale"):
            continue
        st = entry.get("source_tool")
        if st == "get_service" and isinstance(res.get("service"), dict) and res["service"].get("id"):
            rows_out.append(res["service"])
        elif st == "search_services":
            rows = res.get("services") or []
            if (
                len(rows) == 1
                and isinstance(rows[0], dict)
                and rows[0].get("id")
                and rows[0].get("match_type", "full") == "full"
            ):
                rows_out.append(rows[0])
    return rows_out


def artifact_facts(artifacts: Iterable[dict]) -> list[TurnFact]:
    """Project typed tool results into TurnFact entries (specialist summaries carry no facts)."""
    facts: list[TurnFact] = []
    for artifact in artifacts:
        domain = artifact.get("domain")
        if domain == "proposal":
            status = artifact.get("status")
            at = artifact.get("at")
            if status == "proposed" and isinstance(at, dict) and at.get("iso") and at.get("spoken"):
                facts.append(ProposalFact(
                    proposal_id=str(artifact["proposal_id"]),
                    proposal_kind=artifact["kind"],
                    at=Moment(iso=at["iso"], spoken=at["spoken"]),
                    service_ids=list(artifact.get("service_ids") or []),
                ))
            elif status == "refused":
                for slot in artifact.get("nearest") or []:
                    if isinstance(slot, dict) and slot.get("iso") and slot.get("spoken"):
                        facts.append(TimeFact(role="free", moment=Moment(iso=slot["iso"], spoken=slot["spoken"])))
            continue

        for entry in artifact.get("results", []):
            data = entry.get("result") or {}
            if (
                data.get("error")
                or data.get("stale")
                or entry.get("stale")
                or entry.get("error")
                or entry.get("status") == "error"
            ):
                continue
            tool = entry.get("source_tool")
            moments: list[tuple[str, dict]] = []
            if domain == "service" and tool in {"search_services", "list_services", "get_service"}:
                rows = [data["service"]] if tool == "get_service" else data.get("services", [])
                asked_price = tool != "list_services"
                facts.extend(ServiceFact(service_id=row["id"], asked_price=asked_price, **row) for row in rows)
            elif tool == "parse_time" and data.get("iso") and data.get("spoken"):
                moments.append(("asked", {"iso": data["iso"], "spoken": data["spoken"]}))
            elif domain == "appointment":
                if tool == "hold_slot" and "held" in data:
                    moments.append(("held", data["held"]))
                elif tool == "resolve_target":
                    rows = data.get("all_upcoming") or data.get("candidates", [])
                    moments.extend(("appointment", row["previous_at"]) for row in rows)
                elif tool == "list_my_appointments":
                    moments.extend(("appointment", row["at"]) for row in data.get("appointments", []))
                elif tool == "find_free_slots":
                    moments.extend(("free", slot) for slot in data.get("slots", []))
                    role = "taken" if data.get("asked_status") == "taken" else "asked"
                    if data.get("asked"):
                        moments.append((role, data["asked"]))
            elif domain == "shop_info":
                for key, role in (("open", "shop_open"), ("close", "shop_close"),
                                  ("busy_until", "busy_until"), ("at", "at")):
                    if isinstance(data.get(key), dict):
                        moments.append((role, data[key]))
            facts.extend(TimeFact(role=role, moment=value) for role, value in moments)
    return facts
