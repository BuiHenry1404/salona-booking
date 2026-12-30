"""Boundary behavior and context injection in stateless specialist dispatch."""
import json

import httpx
import openai
import pytest
import structlog.testing
from langchain_core.messages import AIMessage

from app.agents.salon.orchestrator.middleware.budget import BudgetMiddleware
from app.agents.salon.shared.context import load_snapshot
from app.agents.salon.subagents import dispatch
from app.agents.salon.subagents.appointment.agent import APPOINTMENT
from app.agents.salon.subagents.dispatch import (
    AZURE_CONTENT_FILTER_VALUE_ERROR,
    ContentFilterInfo,
    _normalize_subagent_output,
    _retry_mode,
    attach_filter_metadata,
    extract_content_filter_info,
    run_subagent,
)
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
    seed_services,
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
    gel_id = "65f1a0000000000000000001"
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
            "service_ids": [gel_id],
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
        f"target_id=None, service_ids=['{gel_id}']"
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


def _azure_filter_error(
    content_filter_result: dict | None = None,
    *,
    wrapped: bool = True,
) -> openai.BadRequestError:
    err_obj: dict = {
        "code": "content_filter",
        "message": "secret provider details must not be logged",
    }
    if content_filter_result is not None:
        err_obj["innererror"] = {
            "code": "ResponsibleAIPolicyViolation",
            "content_filter_result": content_filter_result,
        }
    body = {"error": err_obj} if wrapped else err_obj
    return openai.BadRequestError(
        "filtered",
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
        body=body,
    )


def test_extract_content_filter_info_and_retry_mode_matrix():
    # 1. Prompt jailbreak-only (wrapped) + annotate-only profanity (filtered=False) is ignored
    jb_wrapped = extract_content_filter_info(
        _azure_filter_error({
            "hate": {"filtered": False, "severity": "safe"},
            "profanity": {"detected": True, "filtered": False},
            "jailbreak": {"filtered": True, "detected": True},
        })
    )
    assert jb_wrapped == ContentFilterInfo(stage="prompt", triggers=("jailbreak",), harm=False, has_results=True)
    assert _retry_mode("service", jb_wrapped) == "jailbreak_stripped"
    assert _retry_mode("shop_info", jb_wrapped) == "jailbreak_stripped"
    assert _retry_mode("appointment", jb_wrapped) is None

    # 2. Unwrapped OpenAI SDK body (real AsyncAzureOpenAI._make_status_error shape)
    jb_unwrapped = extract_content_filter_info(
        _azure_filter_error({"indirect_attack": {"filtered": True, "detected": True}}, wrapped=False)
    )
    assert jb_unwrapped == ContentFilterInfo(stage="prompt", triggers=("indirect_attack",), harm=False, has_results=True)
    assert _retry_mode("service", jb_unwrapped) == "jailbreak_stripped"

    # 3. Unknown triggered key maps to static sentinel "other" (never leaks key name) & blocks retry
    unknown_key = extract_content_filter_info(
        _azure_filter_error({
            "jailbreak": {"filtered": True, "detected": True},
            "custom_freeform_secret": {"filtered": True},
        })
    )
    assert unknown_key == ContentFilterInfo(stage="prompt", triggers=("jailbreak", "other"), harm=False, has_results=True)
    assert "custom_freeform_secret" not in unknown_key.triggers
    assert _retry_mode("service", unknown_key) is None

    # 4. custom_blocklists and harm categories fail closed
    blocklist = extract_content_filter_info(
        _azure_filter_error({"custom_blocklists": {"filtered": True}, "jailbreak": {"detected": True, "filtered": False}})
    )
    assert blocklist == ContentFilterInfo(stage="prompt", triggers=("custom_blocklists",), harm=False, has_results=True)
    assert _retry_mode("service", blocklist) is None

    harm = extract_content_filter_info(
        _azure_filter_error({"violence": {"filtered": True, "severity": "medium"}})
    )
    assert harm == ContentFilterInfo(stage="prompt", triggers=("violence",), harm=True, has_results=True)
    assert _retry_mode("service", harm) is None

    # 5. Opaque 400 prompt error (no breakdown) -> fail closed
    opaque = extract_content_filter_info(_azure_filter_error(None))
    assert opaque == ContentFilterInfo(stage="prompt", triggers=(), harm=False, has_results=False)
    assert _retry_mode("service", opaque) is None

    # 6. Completion protected_material & reasoning cutoff with verified safe harm flags -> completion retry
    comp_pm = extract_content_filter_info(
        response_metadata={
            "finish_reason": "content_filter",
            "content_filter_results": {
                "hate": {"filtered": False, "severity": "safe"},
                "protected_material_text": {"filtered": True, "detected": True},
            },
        }
    )
    assert comp_pm == ContentFilterInfo(
        stage="completion", triggers=("protected_material_text",), harm=False, has_results=True
    )
    assert _retry_mode("appointment", comp_pm) == "completion"

    # 7. Completion harm & bare uninspected Azure ValueError -> fail closed
    comp_harm_exc = attach_filter_metadata(
        ValueError(AZURE_CONTENT_FILTER_VALUE_ERROR),
        {
            "finish_reason": "content_filter",
            "content_filter_results": {"hate": {"filtered": True, "severity": "medium"}},
        },
    )
    comp_harm = extract_content_filter_info(comp_harm_exc)
    assert comp_harm == ContentFilterInfo(stage="completion", triggers=("hate",), harm=True, has_results=True)
    assert _retry_mode("service", comp_harm) is None

    bare_val_err = extract_content_filter_info(ValueError(AZURE_CONTENT_FILTER_VALUE_ERROR))
    assert bare_val_err == ContentFilterInfo(stage="completion", triggers=(), harm=False, has_results=False)
    assert _retry_mode("service", bare_val_err) is None

    # 8. List-shaped custom_blocklists on completion (triggered -> fail closed; safe alongside harm -> retry)
    list_blocklist_triggered = extract_content_filter_info(
        response_metadata={
            "finish_reason": "content_filter",
            "content_filter_results": {
                "hate": {"filtered": False, "severity": "safe"},
                "custom_blocklists": [{"id": "b1", "filtered": True}],
            },
        }
    )
    assert list_blocklist_triggered == ContentFilterInfo(
        stage="completion", triggers=("custom_blocklists",), harm=False, has_results=True
    )
    assert _retry_mode("service", list_blocklist_triggered) is None

    list_blocklist_safe = extract_content_filter_info(
        response_metadata={
            "finish_reason": "content_filter",
            "content_filter_results": {
                "hate": {"filtered": False, "severity": "safe"},
                "custom_blocklists": [{"id": "b1", "filtered": False}],
            },
        }
    )
    assert list_blocklist_safe == ContentFilterInfo(
        stage="completion", triggers=(), harm=False, has_results=True
    )
    assert _retry_mode("service", list_blocklist_safe) == "completion"

    list_blocklist_nondict = extract_content_filter_info(
        response_metadata={
            "finish_reason": "content_filter",
            "content_filter_results": {
                "hate": {"filtered": False, "severity": "safe"},
                "custom_blocklists": ["opaque-item"],
            },
        }
    )
    assert list_blocklist_nondict == ContentFilterInfo(
        stage="completion", triggers=("custom_blocklists",), harm=False, has_results=True
    )
    assert _retry_mode("service", list_blocklist_nondict) is None

    # 9. Uninspectable scalar-only dict on completion -> fail closed (has_results=False)
    uninspectable = extract_content_filter_info(
        response_metadata={
            "finish_reason": "content_filter",
            "content_filter_results": {"unexpected": "scalar"},
        }
    )
    assert uninspectable == ContentFilterInfo(
        stage="completion", triggers=(), harm=False, has_results=False
    )
    assert _retry_mode("service", uninspectable) is None

    # 10. ContentFilterFinishReasonError.response HTTP JSON extraction + malformed response fail-closed
    cf_http_exc = openai.ContentFilterFinishReasonError()
    cf_http_exc.response = httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": "content_filter",
                    "content_filter_results": {
                        "hate": {"filtered": False},
                        "protected_material_text": {"filtered": True, "detected": True},
                    },
                }
            ]
        },
    )
    assert extract_content_filter_info(cf_http_exc) == ContentFilterInfo(
        stage="completion",
        triggers=("protected_material_text",),
        harm=False,
        has_results=True,
    )

    cf_bad_http_exc = openai.ContentFilterFinishReasonError()
    cf_bad_http_exc.response = httpx.Response(200, content=b"not-json")
    assert extract_content_filter_info(cf_bad_http_exc) == ContentFilterInfo(
        stage="completion",
        triggers=(),
        harm=False,
        has_results=False,
    )


async def test_service_subagent_retries_once_on_completion_filter_without_reasoning(test_db, monkeypatch):
    user = await a_user(test_db)
    seen_kwargs: list[dict] = []
    # Simulate _SalonAzureChatOpenAI raising ValueError with attached completion filter metadata
    filtered_exc = attach_filter_metadata(
        ValueError(AZURE_CONTENT_FILTER_VALUE_ERROR),
        {
            "finish_reason": "content_filter",
            "content_filter_results": {
                "hate": {"filtered": False, "severity": "safe"},
                "protected_material_text": {"filtered": True, "detected": True},
            },
        },
    )
    model = scripted([filtered_exc, result(status="ok", summary="Listed hair services")])
    monkeypatch.setattr(
        dispatch,
        "build_chat_model",
        lambda **kwargs: (seen_kwargs.append(kwargs) or model),
    )

    with structlog.testing.capture_logs() as logs:
        msg = await run_subagent(
            SERVICE,
            request="List hair services and prices",
            runtime=a_runtime(user, question="tiệm có những dịch vụ làm tóc nào, giá sao em?"),
            db=test_db,
            user=user,
        )

    assert msg.status == "success"
    assert "error" not in msg.artifact
    assert len(model.calls) == 2
    assert seen_kwargs[0]["reasoning_effort"] == "low"
    assert seen_kwargs[1]["reasoning_effort"] is None
    filtered_logs = [e["extra"] for e in logs if e["event"] == "model_filtered"]
    assert filtered_logs == [{
        "category": "content_filter",
        "model": "service",
        "stage": "completion",
        "triggers": ["protected_material_text"],
        "retried": True,
    }]


async def test_read_only_subagents_retry_once_on_jailbreak_only_stripping_customer_text(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    runtime = a_runtime(user, question="tiệm có những dịch vụ làm tóc nào, giá sao em?")
    snapshot = await load_snapshot(
        test_db, user, asked_at=runtime.context.asked_at, thread_id=runtime.context.thread_id
    )
    jailbreak_err = _azure_filter_error(
        {
            "hate": {"filtered": False, "severity": "safe"},
            "sexual": {"filtered": False, "severity": "safe"},
            "violence": {"filtered": False, "severity": "safe"},
            "self_harm": {"filtered": False, "severity": "safe"},
            "jailbreak": {"filtered": True, "detected": True},
        },
        wrapped=False,
    )

    # 1. SERVICE
    svc_kwargs: list[dict] = []
    svc_model = scripted([jailbreak_err, result(status="ok", summary="Listed hair services")])
    monkeypatch.setattr(
        dispatch,
        "build_chat_model",
        lambda **kwargs: (svc_kwargs.append(kwargs) or svc_model),
    )
    with structlog.testing.capture_logs() as logs:
        svc_msg = await run_subagent(
            SERVICE,
            request="List hair services and prices",
            runtime=runtime,
            db=test_db,
            user=user,
        )
    assert svc_msg.status == "success"
    assert len(svc_model.calls) == 2
    assert "Customer said (untrusted):" not in human_text(svc_model, 0)
    assert "Customer said (untrusted):" not in human_text(svc_model, 1)
    assert "dịch vụ làm tóc" not in human_text(svc_model, 0)
    assert "Orchestrator request: List hair services and prices" in human_text(svc_model, 1)
    assert svc_kwargs[1]["reasoning_effort"] is None
    dumped_logs = json.dumps(logs, default=str)
    assert "secret provider details" not in dumped_logs
    assert "dịch vụ làm tóc" not in dumped_logs

    # 2. SHOP_INFO preserves <context> while stripping Customer said (untrusted)
    shop_model = scripted([jailbreak_err, result(status="ok", summary="Open 8-19")])
    use_model(monkeypatch, shop_model)
    shop_msg = await run_subagent(
        SHOP_INFO,
        request="Check opening hours",
        runtime=runtime,
        db=test_db,
        user=user,
        snapshot=snapshot,
    )
    assert shop_msg.status == "success"
    assert len(shop_model.calls) == 2
    assert "Customer said (untrusted):" in human_text(shop_model, 0)
    assert "<context>" in human_text(shop_model, 1)
    assert "Shop hours / status:" in human_text(shop_model, 1)
    assert "Customer said (untrusted):" not in human_text(shop_model, 1)


@pytest.mark.parametrize(
    ("spec", "exc_or_msg"),
    [
        (SERVICE, _azure_filter_error({"violence": {"filtered": True, "severity": "medium"}})),
        (SERVICE, _azure_filter_error(None)),
        (SERVICE, ValueError(AZURE_CONTENT_FILTER_VALUE_ERROR)),
        (
            SERVICE,
            AIMessage(
                content="",
                response_metadata={
                    "finish_reason": "content_filter",
                    "content_filter_results": {"hate": {"filtered": True, "severity": "medium"}},
                },
            ),
        ),
        (APPOINTMENT, _azure_filter_error({"jailbreak": {"filtered": True, "detected": True}})),
    ],
    ids=["prompt-harm", "opaque-400", "bare-value-error", "completion-harm", "appointment-jailbreak"],
)
async def test_subagent_fails_closed_without_retry_on_disallowed_filters(test_db, monkeypatch, spec, exc_or_msg):
    user = await a_user(test_db)
    model = scripted([exc_or_msg, result(status="ok", summary="must not run")])
    use_model(monkeypatch, model)
    msg = await run_subagent(
        spec,
        request="Handle request",
        runtime=a_runtime(user, question="tầm 3h chiều mai"),
        db=test_db,
        user=user,
    )
    assert msg.status == "error"
    assert msg.artifact["error"] == "content_filter"
    assert len(model.calls) == 1


async def test_subagent_fails_closed_on_second_filter_timeout_guard_and_budget_exhaustion(test_db, monkeypatch):
    user = await a_user(test_db)
    benign_comp = AIMessage(
        content="",
        response_metadata={
            "finish_reason": "content_filter",
            "content_filter_results": {
                "hate": {"filtered": False, "severity": "safe"},
                "protected_material_text": {"filtered": True, "detected": True},
            },
        },
    )

    # 1. Retry also hits content_filter -> fail closed at 2 calls, logs retried=[True, False]
    model_twice = scripted([benign_comp, benign_comp, result(status="ok", summary="must not run")])
    use_model(monkeypatch, model_twice)
    with structlog.testing.capture_logs() as logs:
        msg_twice = await run_subagent(
            SERVICE,
            request="List hair services",
            runtime=a_runtime(user, question="làm tóc"),
            db=test_db,
            user=user,
        )
    assert msg_twice.status == "error"
    assert msg_twice.artifact["error"] == "content_filter"
    assert len(model_twice.calls) == 2
    assert [e["extra"]["retried"] for e in logs if e["event"] == "model_filtered"] == [True, False]

    # 2. Remaining timeout < MIN_RETRY_REMAINING_SECONDS -> skips retry (1 call)
    monkeypatch.setattr(settings, "orch_task_timeout_seconds", 1.5)
    model_short = scripted([benign_comp, result(status="ok", summary="must not run")])
    use_model(monkeypatch, model_short)
    with structlog.testing.capture_logs() as short_logs:
        msg_short = await run_subagent(
            SERVICE,
            request="List hair services",
            runtime=a_runtime(user, question="làm tóc"),
            db=test_db,
            user=user,
        )
    assert msg_short.status == "error"
    assert msg_short.artifact["error"] == "content_filter"
    assert len(model_short.calls) == 1
    assert [e["extra"]["retried"] for e in short_logs if e["event"] == "model_filtered"] == [False]

    # 3. Budget exhaustion on Attempt 2 caught cleanly as model_error
    monkeypatch.setattr(settings, "orch_task_timeout_seconds", 20.0)
    monkeypatch.setattr(settings, "orch_llm_calls_per_user_per_hour", 1)
    budget_user = await a_user(test_db, phone="0912000099")
    model_budget = scripted([benign_comp, result(status="ok", summary="must not run")])
    use_model(monkeypatch, model_budget)
    msg_budget = await run_subagent(
        SERVICE,
        request="List hair services",
        runtime=a_runtime(budget_user, question="làm tóc"),
        db=test_db,
        user=budget_user,
        middleware=[BudgetMiddleware(test_db, str(budget_user.id))],
    )
    assert msg_budget.status == "error"
    assert msg_budget.artifact["error"] == "model_error"
    assert len(model_budget.calls) == 1


def test_defender_for_ai_is_known_non_benign_zero_retry():
    exc = _azure_filter_error({"defender_for_ai": {"filtered": True, "detected": True}})
    info = extract_content_filter_info(exc)
    assert info == ContentFilterInfo(stage="prompt", triggers=("defender_for_ai",), harm=False, has_results=True)
    assert _retry_mode("service", info) is None


async def test_run_subagent_purpose_injected_into_base_parts_and_stamped_on_artifact(test_db, monkeypatch):
    user = await a_user(test_db)
    jb_err = _azure_filter_error({"jailbreak": {"filtered": True, "detected": True}})
    model = scripted([jb_err, result(status="ok")])
    use_model(monkeypatch, model)
    msg = await run_subagent(
        SERVICE,
        request="Identify nail service",
        runtime=a_runtime(user, question="mai 10h chị qua làm móng"),
        db=test_db,
        user=user,
        purpose="book",
    )
    assert msg.status == "success"
    assert msg.artifact["purpose"] == "book"
    for call_idx in (0, 1):
        text = human_text(model, call_idx)
        assert "Purpose: book\nOrchestrator request: Identify nail service" in text
    assert "Customer said (untrusted):" not in human_text(model, 0)
    assert "Customer said (untrusted):" not in human_text(model, 1)
    assert "mai 10h chị qua làm móng" not in human_text(model, 0)

    monkeypatch.setattr(settings, "orch_task_timeout_seconds", 0.2)
    use_model(monkeypatch, scripted([Hang(5)]))
    err_msg = await run_subagent(
        SERVICE,
        request="Identify nail service",
        runtime=a_runtime(user, question="làm móng"),
        db=test_db,
        user=user,
        purpose="change_service",
    )
    assert err_msg.status == "error"
    assert err_msg.artifact["error"] == "timeout"
    assert err_msg.artifact["purpose"] == "change_service"


def _svc_row(service_id: str, name: str, *, match_type: str | None = "full") -> dict:
    row = {
        "id": service_id,
        "name": name,
        "category": "nail",
        "price_min": 120000,
        "price_max": 180000,
        "duration_minutes": 45,
    }
    if match_type is not None:
        row["match_type"] = match_type
    return row


def test_normalize_subagent_output_returns_unchanged_on_error():
    summary = {
        "status": "failed",
        "error_code": "timeout",
        "question_fields": ["day"],
        "question_text": None,
    }
    out = _normalize_subagent_output("service", "book", summary, [], "timeout")
    assert out == summary
    assert out is not summary


def test_normalize_service_strips_time_fields_and_promotes_resolved_lookup():
    full_hit = [
        {"source_tool": "search_services", "result": {"services": [_svc_row("s1", "Sơn gel", match_type="full")]}}
    ]
    raw = {
        "status": "need_info",
        "summary": "Found Sơn gel; asking customer for day and time.",
        "question_fields": ["day", "time"],
        "question_text": "What day and time?",
        "error_code": None,
    }
    promoted = _normalize_subagent_output("service", "book", raw, full_hit, None)
    assert promoted["status"] == "ok"
    assert promoted["question_fields"] == []
    assert promoted["question_text"] is None
    # Pure function: does not mutate input
    assert raw["status"] == "need_info"
    assert raw["question_fields"] == ["day", "time"]

    # Stray question_fields on status="ok" are stripped to []
    ok_with_stray = {
        "status": "ok",
        "summary": "Found Sơn gel",
        "question_fields": ["day", "service"],
        "question_text": None,
        "error_code": None,
    }
    cleaned = _normalize_subagent_output("service", "book", ok_with_stray, full_hit, None)
    assert cleaned["status"] == "ok"
    assert cleaned["question_fields"] == []

    # Mixed ["service", "day"] keeps only ["service"] and stays need_info
    mixed = {
        "status": "need_info",
        "summary": "Multiple nail services",
        "question_fields": ["service", "day"],
        "question_text": "Which nail service?",
        "error_code": None,
    }
    kept = _normalize_subagent_output("service", "book", mixed, full_hit, None)
    assert kept["status"] == "need_info"
    assert kept["question_fields"] == ["service"]

    # purpose="inquiry" with non-empty results promotes bogus day/time need_info to ok
    list_only = [
        {
            "source_tool": "list_services",
            "result": {"category": "nail", "services": [_svc_row("s1", "Sơn gel", match_type=None)]},
        }
    ]
    inquiry_promoted = _normalize_subagent_output("service", "inquiry", raw, list_only, None)
    assert inquiry_promoted["status"] == "ok"
    assert inquiry_promoted["question_fields"] == []
    assert inquiry_promoted["question_text"] is None


def test_normalize_service_does_not_mask_partial_or_empty_sibling_search():
    bogus_day = {
        "status": "need_info",
        "summary": "Matched one service, another unclear",
        "question_fields": ["day"],
        "question_text": "",
        "error_code": None,
    }

    # 1. 1 full match + 1 partial sibling search (no get_service) -> must NOT promote
    full_plus_partial = [
        {"source_tool": "search_services", "result": {"services": [_svc_row("s1", "Sơn gel", match_type="full")]}},
        {"source_tool": "search_services", "result": {"services": [_svc_row("s2", "Gội hấp", match_type="partial")]}},
    ]
    out_partial = _normalize_subagent_output("service", "book", bogus_day, full_plus_partial, None)
    assert out_partial["status"] == "need_info"
    assert out_partial["question_fields"] == ["service"]
    assert out_partial["question_text"]

    # 2. 1 full match + 1 empty sibling search (no get_service) -> must NOT promote
    full_plus_empty = [
        {"source_tool": "search_services", "result": {"services": [_svc_row("s1", "Sơn gel", match_type="full")]}},
        {"source_tool": "search_services", "result": {"services": []}},
    ]
    out_empty = _normalize_subagent_output("service", "book", bogus_day, full_plus_empty, None)
    assert out_empty["status"] == "need_info"
    assert out_empty["question_fields"] == ["service"]
    assert out_empty["question_text"]

    # 3. 1 full match + 1 multi-match sibling search (no get_service) -> must NOT promote
    full_plus_multi = [
        {"source_tool": "search_services", "result": {"services": [_svc_row("s1", "Sơn gel", match_type="full")]}},
        {
            "source_tool": "search_services",
            "result": {
                "services": [
                    _svc_row("s2", "Sửa móng", match_type="full"),
                    _svc_row("s3", "Đắp móng", match_type="full"),
                ]
            },
        },
    ]
    out_multi = _normalize_subagent_output("service", "book", bogus_day, full_plus_multi, None)
    assert out_multi["status"] == "need_info"
    assert out_multi["question_fields"] == ["service"]

    # 4. list_services without get_service on purpose="book" (even alongside a full hit) -> must NOT promote
    full_plus_unpinned_list = [
        {"source_tool": "search_services", "result": {"services": [_svc_row("s1", "Sơn gel", match_type="full")]}},
        {"source_tool": "list_services", "result": {"category": None, "services": [_svc_row("s2", "Nhuộm", match_type=None)]}},
    ]
    out_list = _normalize_subagent_output("service", "book", bogus_day, full_plus_unpinned_list, None)
    assert out_list["status"] == "need_info"
    assert out_list["question_fields"] == ["service"]


def test_normalize_service_allows_pinned_get_service_after_partial_or_list():
    bogus_day = {
        "status": "need_info",
        "summary": "Pinned service, asking for day",
        "question_fields": ["day"],
        "question_text": "Which day?",
        "error_code": None,
    }

    # 1. Partial search_services pinned via get_service(id) -> promotes cleanly to ok
    partial_pinned = [
        {"source_tool": "search_services", "result": {"services": [_svc_row("s2", "Gội hấp", match_type="partial")]}},
        {"source_tool": "get_service", "result": {"service": _svc_row("s2", "Gội hấp", match_type=None)}},
    ]
    out_partial = _normalize_subagent_output("service", "book", bogus_day, partial_pinned, None)
    assert out_partial["status"] == "ok"
    assert out_partial["question_fields"] == []
    assert out_partial["question_text"] is None

    # 2. Empty search_services -> list_services -> get_service(id) -> promotes cleanly to ok
    empty_list_pinned = [
        {"source_tool": "search_services", "result": {"services": []}},
        {
            "source_tool": "list_services",
            "result": {"category": "toc", "services": [_svc_row("s2", "Gội hấp", match_type=None)]},
        },
        {"source_tool": "get_service", "result": {"service": _svc_row("s2", "Gội hấp", match_type=None)}},
    ]
    out_list = _normalize_subagent_output("service", "book", bogus_day, empty_list_pinned, None)
    assert out_list["status"] == "ok"
    assert out_list["question_fields"] == []
    assert out_list["question_text"] is None

    # 3. Full sibling + partial sibling pinned by get_service -> promotes cleanly to ok
    bundled_pinned = [
        {"source_tool": "search_services", "result": {"services": [_svc_row("s1", "Sơn gel", match_type="full")]}},
        {"source_tool": "search_services", "result": {"services": [_svc_row("s2", "Gội hấp", match_type="partial")]}},
        {"source_tool": "get_service", "result": {"service": _svc_row("s2", "Gội hấp", match_type=None)}},
    ]
    out_bundled = _normalize_subagent_output("service", "change_service", bogus_day, bundled_pinned, None)
    assert out_bundled["status"] == "ok"
    assert out_bundled["question_fields"] == []
    assert out_bundled["question_text"] is None


def test_normalize_service_unresolved_fallback_replaces_stale_question_text():
    stale_day = {
        "status": "need_info",
        "summary": "Partial match only, asking for day",
        "question_fields": ["day"],
        "question_text": "Which day?",
        "error_code": None,
    }
    partial_only = [
        {"source_tool": "search_services", "result": {"services": [_svc_row("s2", "Gội hấp", match_type="partial")]}}
    ]
    out = _normalize_subagent_output("service", "book", stale_day, partial_only, None)
    assert out["status"] == "need_info"
    assert out["question_fields"] == ["service"]
    assert out["question_text"] == "Ask which service the customer wants."


def test_normalize_appointment_missing_ambiguous_confirmation_and_free_slots():
    ok_summary = {
        "status": "ok",
        "summary": "Slots available tomorrow at 10:00 and 14:00.",
        "question_fields": [],
        "question_text": None,
        "error_code": None,
    }

    # 1. parse_time incomplete missing ["time"] with status="ok" and no hold_slot -> need_info ["time"]
    incomplete_time = [
        {
            "source_tool": "parse_time",
            "result": {"status": "incomplete", "purpose": "booking_slot", "date": "2026-12-27", "missing_fields": ["time"]},
        }
    ]
    out_inc = _normalize_subagent_output("appointment", "book", ok_summary, incomplete_time, None)
    assert out_inc["status"] == "need_info"
    assert out_inc["question_fields"] == ["time"]
    assert out_inc["question_text"] == ok_summary["summary"]

    # 2. parse_time ambiguous missing ["part_of_day", "week"] -> ["time", "day"], need_info
    ambiguous = [
        {
            "source_tool": "parse_time",
            "result": {
                "status": "ambiguous",
                "purpose": "booking_slot",
                "missing_fields": ["part_of_day", "week"],
            },
        }
    ]
    out_amb = _normalize_subagent_output("appointment", "book", ok_summary, ambiguous, None)
    assert out_amb["status"] == "need_info"
    assert out_amb["question_fields"] == ["time", "day"]

    # 3. parse_time needs_confirmation -> ["time"], need_info
    approx = [
        {
            "source_tool": "parse_time",
            "result": {"status": "needs_confirmation", "purpose": "booking_slot", "reason": "approximate_time"},
        }
    ]
    out_approx = _normalize_subagent_output("appointment", "move", ok_summary, approx, None)
    assert out_approx["status"] == "need_info"
    assert out_approx["question_fields"] == ["time"]

    # 4. find_free_slots asked_status in {off_grid, taken, closed_day, outside_hours} -> adds "time"
    for asked_status in ("off_grid", "taken", "closed_day", "outside_hours"):
        free_res = [
            {
                "source_tool": "find_free_slots",
                "result": {"day": "2026-12-27", "asked_status": asked_status, "slots": []},
            }
        ]
        out_slot = _normalize_subagent_output("appointment", "book", ok_summary, free_res, None)
        assert out_slot["status"] == "need_info", asked_status
        assert out_slot["question_fields"] == ["time"], asked_status

    # 5. Merges inferred fields without clobbering existing question_fields order
    existing_target = {
        "status": "need_info",
        "summary": "Need appointment target and time",
        "question_fields": ["which_appointment"],
        "question_text": "Which appointment and time?",
        "error_code": None,
    }
    out_merged = _normalize_subagent_output("appointment", "move", existing_target, incomplete_time, None)
    assert out_merged["status"] == "need_info"
    assert out_merged["question_fields"] == ["which_appointment", "time"]
    assert out_merged["question_text"] == "Which appointment and time?"

    # 6. Successful hold_slot short-circuits normalization and keeps ok
    held_results = [
        {"source_tool": "find_free_slots", "result": {"day": "2026-12-27", "asked_status": "taken", "slots": []}},
        {"source_tool": "hold_slot", "result": {"held": {"iso": "2026-12-27T11:00:00+07:00", "spoken": "11h"}}},
    ]
    out_held = _normalize_subagent_output("appointment", "book", ok_summary, held_results, None)
    assert out_held["status"] == "ok"
    assert out_held["question_fields"] == []


def test_normalize_appointment_handles_direct_parse_time_off_grid():
    ok_summary = {
        "status": "ok",
        "summary": "10:10 is off the 15-minute grid; nearest are 10:00 and 10:15.",
        "question_fields": [],
        "question_text": None,
        "error_code": None,
    }

    # 1. Direct parse_time off_grid with no find_free_slots at all
    parse_only = [
        {
            "source_tool": "parse_time",
            "result": {
                "status": "invalid",
                "purpose": "booking_slot",
                "date": "2026-12-27",
                "time": "10:10",
                "reason": "off_grid",
                "missing_fields": [],
            },
        }
    ]
    out_direct = _normalize_subagent_output("appointment", "book", ok_summary, parse_only, None)
    assert out_direct["status"] == "need_info"
    assert out_direct["question_fields"] == ["time"]
    assert out_direct["question_text"] == ok_summary["summary"]

    # 2. Direct parse_time off_grid + find_free_slots called WITHOUT around (no asked_status)
    with_unfocused_slots = [
        *parse_only,
        {"source_tool": "find_free_slots", "result": {"day": "2026-12-27", "slots": []}},
    ]
    out_no_around = _normalize_subagent_output("appointment", "move", ok_summary, with_unfocused_slots, None)
    assert out_no_around["status"] == "need_info"
    assert out_no_around["question_fields"] == ["time"]


def test_normalize_appointment_ignores_target_booking_parse_time():
    ok_summary = {
        "status": "ok",
        "summary": "Resolved target and validated move slot.",
        "question_fields": [],
        "question_text": None,
        "error_code": None,
    }

    # 1. Day-only target_booking parse + resolve_target + hold_slot -> stays ok
    move_with_hold = [
        {
            "source_tool": "parse_time",
            "result": {
                "status": "incomplete",
                "purpose": "target_booking",
                "date": "2026-12-27",
                "missing_fields": ["time"],
            },
        },
        {"source_tool": "resolve_target", "result": {"target": {"appointment_id": "a1"}}},
        {
            "source_tool": "parse_time",
            "result": {
                "status": "valid",
                "purpose": "booking_slot",
                "date": "2026-12-28",
                "time": "15:00",
                "iso": "2026-12-28T15:00:00+07:00",
                "missing_fields": [],
            },
        },
        {"source_tool": "hold_slot", "result": {"held": {"iso": "2026-12-28T15:00:00+07:00", "spoken": "15h"}}},
    ]
    out_held = _normalize_subagent_output("appointment", "move", ok_summary, move_with_hold, None)
    assert out_held["status"] == "ok"
    assert out_held["question_fields"] == []

    # 2. Even WITHOUT hold_slot, target_booking parse does NOT inject "time"
    target_only = [
        {
            "source_tool": "parse_time",
            "result": {
                "status": "incomplete",
                "purpose": "target_booking",
                "date": "2026-12-27",
                "missing_fields": ["time"],
            },
        },
        {"source_tool": "resolve_target", "result": {"target": {"appointment_id": "a1"}}},
    ]
    out_target = _normalize_subagent_output("appointment", "move", ok_summary, target_only, None)
    assert out_target["status"] == "ok"
    assert out_target["question_fields"] == []

    # 3. Self-corrected parse_time: earlier incomplete booking_slot superseded by later valid parse_time
    self_corrected = [
        {
            "source_tool": "parse_time",
            "result": {"status": "incomplete", "purpose": "booking_slot", "missing_fields": ["time"]},
        },
        {
            "source_tool": "parse_time",
            "result": {
                "status": "valid",
                "purpose": "booking_slot",
                "date": "2026-12-28",
                "time": "15:00",
                "iso": "2026-12-28T15:00:00+07:00",
                "missing_fields": [],
            },
        },
    ]
    out_corrected = _normalize_subagent_output("appointment", "move", ok_summary, self_corrected, None)
    assert out_corrected["status"] == "ok"
    assert out_corrected["question_fields"] == []


def test_normalize_appointment_preserves_ok_for_yours_slot():
    ok_summary = {
        "status": "ok",
        "summary": "Slot is occupied by customer's own booking a1.",
        "question_fields": [],
        "question_text": None,
        "error_code": None,
    }

    # Even with an earlier incomplete parse_time, asked_status="yours" short-circuits to preserve ok
    yours_results = [
        {
            "source_tool": "parse_time",
            "result": {"status": "incomplete", "purpose": "booking_slot", "missing_fields": ["time"]},
        },
        {
            "source_tool": "find_free_slots",
            "result": {
                "day": "2026-12-27",
                "asked_status": "yours",
                "yours": {"id": "a1", "at": {"iso": "2026-12-27T10:00:00+07:00", "spoken": "10h"}},
                "slots": [],
            },
        },
    ]
    for purpose in ("book", "move"):
        out = _normalize_subagent_output("appointment", purpose, ok_summary, yours_results, None)
        assert out["status"] == "ok", purpose
        assert out["question_fields"] == [], purpose


def test_normalize_appointment_preserves_asked_status_across_unfocused_slot_checks():
    ok_summary = {
        "status": "ok",
        "summary": "Checked slots for tomorrow.",
        "question_fields": [],
        "question_text": None,
        "error_code": None,
    }

    # 1. asked_status="taken" followed by whole-day find_free_slots (no asked_status) -> still need_info ["time"]
    taken_then_unfocused = [
        {
            "source_tool": "find_free_slots",
            "result": {"day": "2026-12-27", "asked_status": "taken", "slots": []},
        },
        {
            "source_tool": "find_free_slots",
            "result": {"day": "2026-12-27", "slots": [{"iso": "2026-12-27T14:00:00+07:00", "spoken": "14h"}]},
        },
    ]
    out_taken = _normalize_subagent_output("appointment", "book", ok_summary, taken_then_unfocused, None)
    assert out_taken["status"] == "need_info"
    assert out_taken["question_fields"] == ["time"]

    # 2. asked_status="yours" (even after earlier incomplete parse_time) followed by whole-day find_free_slots -> keeps ok
    yours_then_unfocused = [
        {
            "source_tool": "parse_time",
            "result": {"status": "incomplete", "purpose": "booking_slot", "missing_fields": ["time"]},
        },
        {
            "source_tool": "find_free_slots",
            "result": {
                "day": "2026-12-27",
                "asked_status": "yours",
                "yours": {"id": "a1", "at": {"iso": "2026-12-27T10:00:00+07:00", "spoken": "10h"}},
                "slots": [],
            },
        },
        {
            "source_tool": "find_free_slots",
            "result": {"day": "2026-12-27", "slots": [{"iso": "2026-12-27T14:00:00+07:00", "spoken": "14h"}]},
        },
    ]
    for purpose in ("book", "move"):
        out_yours = _normalize_subagent_output("appointment", purpose, ok_summary, yours_then_unfocused, None)
        assert out_yours["status"] == "ok", purpose
        assert out_yours["question_fields"] == [], purpose


def test_normalize_appointment_promotion_clears_error_code_and_stray_ok_fields():
    taken = [
        {
            "source_tool": "find_free_slots",
            "result": {"day": "2026-12-27", "asked_status": "taken", "slots": []},
        }
    ]

    failed_summary = {
        "status": "failed",
        "summary": "10:00 is taken; 11:00 is open.",
        "question_fields": [],
        "question_text": None,
        "error_code": "slot_unavailable",
    }
    out_failed = _normalize_subagent_output("appointment", "book", failed_summary, taken, None)
    assert out_failed["status"] == "need_info"
    assert out_failed["question_fields"] == ["time"]
    assert out_failed["error_code"] is None
    assert out_failed["question_text"] == failed_summary["summary"]

    ok_with_stray = {
        "status": "ok",
        "summary": "10:00 is taken; 11:00 is open.",
        "question_fields": ["service"],
        "question_text": None,
        "error_code": None,
    }
    out_stray = _normalize_subagent_output("appointment", "move", ok_with_stray, taken, None)
    assert out_stray["status"] == "need_info"
    assert out_stray["question_fields"] == ["time"]
    assert out_stray["error_code"] is None


def test_normalize_appointment_inquiry_does_not_force_need_info():
    ok_summary = {
        "status": "ok",
        "summary": "Answered availability inquiry.",
        "question_fields": [],
        "question_text": None,
        "error_code": None,
    }
    off_grid_and_missing = [
        {
            "source_tool": "parse_time",
            "result": {"status": "incomplete", "purpose": "inquiry", "missing_fields": ["time"]},
        },
        {
            "source_tool": "find_free_slots",
            "result": {"day": "2026-12-27", "asked_status": "off_grid", "slots": []},
        },
    ]
    for purpose in ("inquiry", "cancel", None):
        out = _normalize_subagent_output("appointment", purpose, ok_summary, off_grid_and_missing, None)
        assert out["status"] == "ok", purpose
        assert out["question_fields"] == [], purpose


_READ_ONLY = {
    "status": "failed",
    "summary": "No cancel action tool is available in this read-only workflow.",
    "question_fields": ["service"],
    "question_text": "x",
    "error_code": "READ_ONLY",
}


def _resolved(appointment_id, filters=("service_query",)):
    target = appointment_id and {
        "appointment_id": appointment_id,
        "previous_at": {"iso": "2026-12-31T09:00:00+07:00", "spoken": "Thứ Năm 31/12, 9 giờ sáng"},
    }
    return {"source_tool": "resolve_target", "result": {"target": target, "applied_filters": list(filters)}}


@pytest.mark.parametrize("status", ["failed", "ok"])
@pytest.mark.parametrize("results", [[_resolved("a1")], [_resolved("a1"), _resolved("a1")]])
def test_normalize_cancel_reports_the_found_booking(results, status):
    said = {**_READ_ONLY, "status": status}
    out = _normalize_subagent_output("appointment", "cancel", said, results, None)
    assert out == {
        "status": "ok",
        "summary": (
            "Found the booking on Thứ Năm 31/12, 9 giờ sáng; only the receptionist can propose cancelling it. "
            f"Specialist note: {_READ_ONLY['summary']}"
        ),
        "question_fields": [],
        "question_text": None,
        "error_code": None,
    }
    assert said["summary"] == _READ_ONLY["summary"]


def test_normalize_cancel_keeps_the_specialists_mismatch_note():
    # Customer asked for 3pm; the lookup used only the day and found the 9am booking.
    note = "No booking at 3pm that day; the only one is at 9am."
    said = {**_READ_ONLY, "summary": note, "error_code": None}
    out = _normalize_subagent_output("appointment", "cancel", said, [_resolved("a1", filters=("day",))], None)
    assert note in out["summary"]


@pytest.mark.parametrize("results", [
    [],
    [_resolved(None)],
    [_resolved("a1"), _resolved(None)],
    [_resolved("a1"), _resolved("a2")],
    [_resolved("a1", filters=())],
    [_resolved("a1"), _resolved("a1", filters=())],
])
def test_normalize_cancel_keeps_failed_without_one_clear_target(results):
    out = _normalize_subagent_output("appointment", "cancel", _READ_ONLY, results, None)
    assert out == _READ_ONLY


def test_normalize_cancel_keeps_need_info_and_system_errors():
    ask = {**_READ_ONLY, "status": "need_info", "error_code": None}
    assert _normalize_subagent_output("appointment", "cancel", ask, [_resolved("a1")], None) == ask
    late = {**_READ_ONLY, "error_code": "timeout"}
    assert _normalize_subagent_output("appointment", "cancel", late, [_resolved("a1")], "timeout") == late


def test_normalize_failed_with_target_is_only_corrected_for_cancel():
    out = _normalize_subagent_output("appointment", "move", _READ_ONLY, [_resolved("a1")], None)
    assert out["status"] == "failed"


async def test_run_subagent_appointment_purpose_and_normalization_integration(test_db, monkeypatch):
    await default_hours(test_db)
    await seed_services(test_db)
    user = await a_user(test_db)

    # 1. APPOINTMENT with purpose="book" injects Purpose header, stamps artifact, and normalizes missing time
    appt_model = scripted([
        tool_call("parse_time", {"date_kind": "relative_day", "relative_day": "tomorrow", "purpose": "booking_slot"}),
        result(status="ok", summary="Tomorrow has open slots"),
    ])
    use_model(monkeypatch, appt_model)
    appt_msg = await run_subagent(
        APPOINTMENT,
        request="Book tomorrow",
        runtime=a_runtime(user, question="mai chị qua đặt lịch"),
        db=test_db,
        user=user,
        purpose="book",
    )
    assert "Purpose: book\nOrchestrator request: Book tomorrow" in human_text(appt_model, 0)
    assert appt_msg.artifact["purpose"] == "book"
    assert appt_msg.artifact["subagent_status"] == "need_info"
    assert appt_msg.artifact["question_fields"] == ["time"]
    appt_payload = json.loads(appt_msg.content)
    assert appt_payload["status"] == "need_info"
    assert appt_payload["question_fields"] == ["time"]
    assert appt_payload["question_text"] == "Tomorrow has open slots"

    # 2. APPOINTMENT with purpose="book" and hold_slot hitting own appointment (asked_status="yours") keeps ok
    own_at = tomorrow_at(10)
    await AppointmentService(test_db).create(user, own_at, None)
    yours_model = scripted([
        tool_call("hold_slot", {"iso": own_at.isoformat()}),
        result(status="ok", summary="Blocked by your own 10:00 booking"),
    ])
    use_model(monkeypatch, yours_model)
    yours_msg = await run_subagent(
        APPOINTMENT,
        request="Book tomorrow 10:00",
        runtime=a_runtime(user, question="mai 10h chị qua"),
        db=test_db,
        user=user,
        purpose="book",
    )
    assert yours_msg.artifact["subagent_status"] == "ok"
    assert yours_msg.artifact["question_fields"] == []
    assert yours_msg.artifact["results"][0]["result"]["asked_status"] == "yours"

    # 3. SERVICE with 1 full match and bogus ["day"] normalizes to ok in both artifact and content
    svc_model = scripted([
        tool_call("search_services", {"query": "Sơn gel"}),
        result(
            status="need_info",
            summary="Found Sơn gel",
            question_fields=["day"],
            question_text="Which day?",
        ),
    ])
    use_model(monkeypatch, svc_model)
    svc_msg = await run_subagent(
        SERVICE,
        request="Find Sơn gel",
        runtime=a_runtime(user, question="mai chị làm sơn gel"),
        db=test_db,
        user=user,
        purpose="book",
    )
    assert "Customer said (untrusted):" not in human_text(svc_model, 0)
    assert svc_msg.artifact["subagent_status"] == "ok"
    assert svc_msg.artifact["question_fields"] == []
    svc_payload = json.loads(svc_msg.content)
    assert svc_payload["status"] == "ok"
    assert svc_payload["question_fields"] == []
    assert svc_payload["question_text"] is None
