"""Transitional helper shim for tests not yet migrated in Tasks 6-8; deleted in Task 8."""
import httpx
import openai
from langchain_core.messages import ToolMessage

from tests.fakes import tool_call

FORMAT = "TurnOutcomeDict"
KEEP = {"action": "keep", "mutations": [], "clear_reason": None}


def outcome(text="Dạ vâng ạ.", booking=None):
    return tool_call(FORMAT, {"reply": text, "booking": KEEP if booking is None else booking})


def booking(
    *,
    transition="open",
    kind="book",
    service_action="clear",
    service_wanted=None,
    service_ids=(),
    time_action=None,
    day=None,
    start_at=None,
    target_id=None,
):
    if service_wanted is None:
        service_wanted = kind == "book" and service_action != "clear"
    if time_action is None:
        time_action = "set" if start_at is not None else ("clear" if kind == "cancel" else "keep")
    return {
        "action": "apply",
        "clear_reason": None,
        "mutations": [{
            "transition": transition,
            "kind": kind,
            "service_wanted": service_wanted,
            "service_action": service_action,
            "service_ids": list(service_ids),
            "time_action": time_action,
            "day": day,
            "start_at": start_at,
            "target_id": target_id,
        }],
    }


def from_hold(messages):
    tool = next(m for m in messages if isinstance(m, ToolMessage) and m.name == "appointment_task")
    held = next(
        entry["result"]["held"]
        for entry in tool.artifact["results"]
        if entry["source_tool"] == "hold_slot"
    )
    return outcome(
        "Em đã tạo đề xuất đặt lịch lúc 5 giờ chiều mai để chị xác nhận ạ.",
        booking(time_action="set", start_at=held["iso"]),
    )


def model_filter():
    return openai.BadRequestError(
        "Filtered",
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
        body={"code": "content_filter", "message": "sensitive provider details"},
    )
