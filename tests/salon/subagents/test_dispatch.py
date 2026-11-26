"""Failure paths at the stateless specialist boundary."""
import json

from app.agents.salon.subagents.appointment.agent import APPOINTMENT
from app.agents.salon.subagents.dispatch import run_subagent
from app.agents.salon.subagents.service.agent import SERVICE
from app.core.config import settings
from app.services.service_catalog import ServiceCatalogService
from tests.fakes import Hang, scripted
from tests.salon.subagents import a_runtime, a_user, use_model


async def test_timeout_reports_failure_without_evidence(test_db, monkeypatch):
    user = await a_user(test_db)
    monkeypatch.setattr(settings, "orch_task_timeout_seconds", 0.2)
    use_model(monkeypatch, scripted([Hang(5)]))
    message = await run_subagent(APPOINTMENT, request="List upcoming bookings",
                                 runtime=a_runtime(user), db=test_db, user=user)
    assert json.loads(message.content)["error_code"] == "timeout"
    assert message.status == "error"
    assert message.artifact["evidence"] == {}


async def test_catalogue_error_while_building_tools_is_a_failed_result(test_db, monkeypatch):
    async def broken(self, category=None):
        raise RuntimeError("mongo down")

    user = await a_user(test_db)
    monkeypatch.setattr(ServiceCatalogService, "list", broken)
    message = await run_subagent(SERVICE, request="Prices", runtime=a_runtime(user),
                                 db=test_db, user=user)
    assert json.loads(message.content)["error_code"] == "model_error"
    assert message.status == "error"
    assert message.artifact["results"] == []
