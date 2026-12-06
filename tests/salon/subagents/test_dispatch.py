"""Boundary behavior and context injection in stateless specialist dispatch."""
import json

from app.agents.salon.shared.context import load_snapshot
from app.agents.salon.subagents import dispatch
from app.agents.salon.subagents.appointment.agent import APPOINTMENT
from app.agents.salon.subagents.dispatch import run_subagent
from app.agents.salon.subagents.service.agent import SERVICE
from app.agents.salon.subagents.shop_info.agent import SHOP_INFO
from app.core.config import settings
from app.services.appointment import AppointmentService
from app.services.service_catalog import ServiceCatalogService
from tests.fakes import Hang, scripted, tool_call
from tests.salon.subagents import (
    a_runtime,
    a_user,
    default_hours,
    human_text,
    result,
    tomorrow_at,
    use_model,
)


async def test_timeout_reports_failure_without_evidence_and_preserves_metadata(test_db, monkeypatch):
    user = await a_user(test_db)
    monkeypatch.setattr(settings, "orch_task_timeout_seconds", 0.2)
    use_model(monkeypatch, scripted([Hang(5)]))
    message = await run_subagent(
        APPOINTMENT,
        request="List upcoming bookings",
        runtime=a_runtime(user),
        db=test_db,
        user=user,
    )
    payload = json.loads(message.content)
    assert payload["error_code"] == "timeout"
    assert "evidence" not in payload
    assert "evidence" not in message.artifact
    assert message.status == "error"
    assert message.artifact["error"] == "timeout"
    assert message.artifact["subagent_status"] == "failed"
    assert message.artifact["question_fields"] == []
    for obsolete in ("action", "purpose", "operation_id"):
        assert obsolete not in message.artifact


async def test_catalogue_error_while_building_tools_is_a_failed_result(test_db, monkeypatch):
    async def broken(self, category=None):
        raise RuntimeError("mongo down")

    user = await a_user(test_db)
    monkeypatch.setattr(ServiceCatalogService, "list", broken)
    message = await run_subagent(
        SERVICE,
        request="Prices",
        runtime=a_runtime(user),
        db=test_db,
        user=user,
    )
    payload = json.loads(message.content)
    assert payload["error_code"] == "model_error"
    assert "evidence" not in payload
    assert "evidence" not in message.artifact
    assert message.status == "error"
    assert message.artifact["error"] == "model_error"
    assert message.artifact["subagent_status"] == "failed"
    assert message.artifact["question_fields"] == []
    assert message.artifact["results"] == []
    for obsolete in ("action", "purpose", "operation_id"):
        assert obsolete not in message.artifact


async def test_snapshot_injects_scoped_context_and_retime_revision(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    user.staff_note = "VIP customer note"
    await AppointmentService(test_db).create(user, tomorrow_at(10), None)
    runtime = a_runtime(user, question="Đặt lịch 3 giờ chiều mai")
    snapshot = await load_snapshot(
        test_db, user, asked_at=runtime.context.asked_at, thread_id=runtime.context.thread_id,
    )

    seen_model_kwargs: list[dict] = []
    appt_model = scripted([result(status="ok")])
    monkeypatch.setattr(
        dispatch,
        "build_chat_model",
        lambda **kwargs: (seen_model_kwargs.append(kwargs) or appt_model),
    )
    known_day = tomorrow_at(15).date()
    await run_subagent(
        APPOINTMENT,
        request="Check and hold slot",
        runtime=runtime,
        db=test_db,
        user=user,
        known_day=known_day,
        snapshot=snapshot,
        retime_revision={
            "kind": "book",
            "day": known_day.isoformat(),
            "day_spoken": "ngày mai",
            "target_id": None,
            "service_ids": ["nail-son-gel"],
        },
    )
    assert seen_model_kwargs and seen_model_kwargs[0]["reasoning_effort"] == "low"
    assert "temperature" not in seen_model_kwargs[0]
    appt_prompt = human_text(appt_model)
    assert "<context>" in appt_prompt and "</context>" in appt_prompt
    assert "Calendar (14 days):" in appt_prompt
    assert "Shop hours / status:" in appt_prompt
    assert "Upcoming:" in appt_prompt
    assert "Address:" not in appt_prompt
    assert "Staff note:" not in appt_prompt
    assert "VIP customer note" not in appt_prompt
    assert "Customer memory" not in appt_prompt
    assert (
        f"Re-time revision (active): kind=book, day=ngày mai ({known_day.isoformat()}), "
        "target_id=None, service_ids=['nail-son-gel']"
    ) in appt_prompt
    assert "Active booking context:" not in appt_prompt
    assert "Action:" not in appt_prompt
    assert "Orchestrator request: Check and hold slot" in appt_prompt
    assert "Customer said (untrusted):\nĐặt lịch 3 giờ chiều mai" in appt_prompt

    shop_model = scripted([result(status="ok")])
    use_model(monkeypatch, shop_model)
    await run_subagent(
        SHOP_INFO,
        request="Check opening hours",
        runtime=runtime,
        db=test_db,
        user=user,
        snapshot=snapshot,
    )
    shop_prompt = human_text(shop_model)
    assert "<context>" in shop_prompt and "</context>" in shop_prompt
    assert "Calendar (14 days):" in shop_prompt
    assert "Shop hours / status:" in shop_prompt
    assert "Upcoming:" not in shop_prompt
    assert "Address:" not in shop_prompt
    assert "Staff note:" not in shop_prompt
    assert "Customer memory" not in shop_prompt
    assert "Orchestrator request: Check opening hours" in shop_prompt


async def test_slot_unavailable_keeps_success_status_and_preserves_find_free_slots(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    other = await a_user(test_db, phone="0987654321")
    at = tomorrow_at(10)
    await AppointmentService(test_db).create(other, at, None)

    model = scripted([
        tool_call("hold_slot", {"iso": at.isoformat()}),
        result(status="need_info", question_fields=["time"], question_text="Choose another time?", summary="Slot is taken"),
    ])
    use_model(monkeypatch, model)
    message = await run_subagent(
        APPOINTMENT,
        request="Validate requested slot",
        runtime=a_runtime(user, question="Đặt 10 giờ sáng mai"),
        db=test_db,
        user=user,
    )

    assert message.status == "success"
    assert "error" not in message.artifact
    assert "evidence" not in message.artifact
    assert message.artifact["subagent_status"] == "need_info"
    assert message.artifact["question_fields"] == ["time"]
    for obsolete in ("action", "purpose", "operation_id"):
        assert obsolete not in message.artifact

    payload = json.loads(message.content)
    assert "evidence" not in payload
    assert payload["status"] == "need_info"
    assert payload["question_fields"] == ["time"]
    for obsolete in ("action", "purpose", "operation_id"):
        assert obsolete not in payload
    assert payload["errors"] and payload["errors"][0]["error"] == "slot_unavailable"

    assert len(message.artifact["results"]) == 1
    entry = message.artifact["results"][0]
    assert entry["source_tool"] == "find_free_slots"
    assert entry["result"]["asked_status"] == "taken"
    assert entry["result"]["slots"]
