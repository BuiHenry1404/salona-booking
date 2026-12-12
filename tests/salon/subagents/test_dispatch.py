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
    assert "Customer said (untrusted):" in human_text(svc_model, 0)
    assert "Customer said (untrusted):" not in human_text(svc_model, 1)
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
    assert "Customer said (untrusted):" in human_text(model, 0)
    assert "Customer said (untrusted):" not in human_text(model, 1)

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
