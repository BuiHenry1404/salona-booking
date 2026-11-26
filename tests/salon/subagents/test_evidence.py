import asyncio
import json
from datetime import timedelta

import pytest
from langchain_core.messages import HumanMessage

from app.agents.salon.subagents import dispatch
from app.agents.salon.subagents.appointment.agent import APPOINTMENT
from app.agents.salon.subagents.dispatch import run_subagent
from app.agents.salon.subagents.service.agent import SERVICE
from app.services.appointment import AppointmentService
from tests.fakes import scripted, tool_call
from tests.salon.subagents import (
    a_runtime,
    a_user,
    default_hours,
    result,
    seed_services,
    tomorrow_at,
    use_model,
)


async def invoke(db, user, spec, request, model, monkeypatch, question=""):
    use_model(monkeypatch, model)
    message = await run_subagent(spec, request=request, runtime=a_runtime(user, question=question), db=db, user=user)
    assert len([m for m in model.calls[0] if isinstance(m, HumanMessage)]) == 1
    assert set(message.artifact["evidence"]) <= set(json.loads(message.content)["evidence"])
    return message


async def test_parallel_results_are_independent(test_db, monkeypatch):
    await seed_services(test_db)
    user = await a_user(test_db)
    models = [scripted([tool_call("list_services", {}), result(status="ok", summary="invented-id")])
              for _ in range(2)]
    pending = iter(models)
    monkeypatch.setattr(dispatch, "build_chat_model", lambda **kw: next(pending))
    first, second = await asyncio.gather(*(
        run_subagent(SERVICE, request="List services", runtime=a_runtime(user), db=test_db, user=user)
        for _ in models))
    for model in models:
        assert len([m for m in model.calls[0] if isinstance(m, HumanMessage)]) == 1
    for message in (first, second):
        refs = message.artifact["evidence"]
        assert len(refs) == 4
        assert set(refs) == set(json.loads(message.content)["evidence"])
        assert all(r.startswith("svc_") for r in refs)
        assert "invented-id" not in json.dumps(message.artifact)
    assert first.artifact["evidence"].keys().isdisjoint(second.artifact["evidence"])


@pytest.mark.parametrize("request_text,expected", [
    ("Check availability only", 0), ("Check or hold an exact requested slot", 0),
    ("HOLD exact requested slot", 1),
])
async def test_only_successful_hold_has_ref(test_db, monkeypatch, request_text, expected):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(10)
    model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, request_text, model, monkeypatch)
    assert len(msg.artifact["evidence"]) == expected
    if expected:
        [record] = msg.artifact["evidence"].values()
        assert record["item"]["iso"] == at.isoformat()
        await AppointmentService(test_db).create(user, at, None)
        model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
        busy = await invoke(test_db, user, APPOINTMENT, request_text, model, monkeypatch)
        assert busy.artifact["evidence"] == {}


async def test_cancel_candidates(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    other = await a_user(test_db, phone="0987654321")
    appointments = AppointmentService(test_db)
    foreign = await appointments.create(other, tomorrow_at(8), None)

    async def resolve(question="Hủy lịch giúp chị", **args):
        model = scripted([tool_call("resolve_target", args), result(status="ok")])
        return (await invoke(test_db, user, APPOINTMENT, "Resolve cancellation target",
                             model, monkeypatch, question=question)).artifact

    historical = await appointments.create(user, tomorrow_at(16), None)
    await test_db.appointments.update_one({"_id": historical.id},
                                          {"$set": {"start_at": tomorrow_at(16) - timedelta(days=4)}})
    assert (await resolve())["evidence"] == {}
    first = await appointments.create(user, tomorrow_at(10), None)
    [single] = (await resolve())["evidence"].values()
    assert single["source_tool"] == "resolve_target"
    assert single["item"]["appointment_id"] == str(first.id)
    await appointments.create(user, tomorrow_at(13), None)
    assert (await resolve())["evidence"] == {}
    assert not (await resolve(selected_iso=tomorrow_at(10).isoformat()))["evidence"]
    assert (await resolve("Lịch 10 giờ sáng", selected_iso=tomorrow_at(10).isoformat()))["evidence"]
    assert (await resolve("Lịch 8 giờ sáng", selected_iso=foreign.start_at.isoformat()))["evidence"] == {}
    await appointments.cancel(user, str(first.id))
    assert (await resolve("Lịch 10 giờ sáng", selected_iso=tomorrow_at(10).isoformat()))["evidence"] == {}
    listing = await invoke(test_db, user, APPOINTMENT, "List my appointments; read only",
                           scripted([tool_call("list_my_appointments", {}), result(status="ok")]),
                           monkeypatch)
    assert listing.artifact["evidence"] == {}
    assert len(listing.artifact["results"][0]["result"]["appointments"]) == 1

async def test_partial_day_and_failed_lookup(test_db, monkeypatch):
    user = await a_user(test_db)
    model = scripted([tool_call("parse_time", {"day_offset": 1}), result(status="need_info",
                      question_fields=["time"], question_text="Which time?")])
    msg = await invoke(test_db, user, APPOINTMENT, "Parse tomorrow", model, monkeypatch)
    [record] = msg.artifact["evidence"].values()
    assert record["item"]["iso"] == tomorrow_at(9).date().isoformat()
    assert record["source_tool"] == "parse_time"
    model = scripted([tool_call("search_services", {"query": "missing"}),
                      result(status="ok", summary="svc_invented")])
    msg = await invoke(test_db, user, SERVICE, "Search catalog", model, monkeypatch)
    assert msg.artifact["evidence"] == {}
    assert json.loads(msg.content)["summary"] == "svc_invented"
