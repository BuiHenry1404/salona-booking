# Bug 2 Implementation Plan: Azure AI Foundry `content_filter` Observability & Safe Subagent Recovery

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Preserve Azure AI Foundry completion filter results on non-streaming `AzureChatOpenAI`, eliminate `content_filter` diagnostic blind spots across all 4 interactive LLM surfaces (`subagents`, `orchestrator`, `summary`, `verifier`), and add a strictly fail-closed 1x recovery retry inside `run_subagent()` for verified benign Foundry false positives.

**Architecture:** Subclass `AzureChatOpenAI` in `app/agents/llm.py` (`_SalonAzureChatOpenAI._create_chat_result`) so Azure's `content_filter_results` survive `langchain_openai`'s `ValueError`; add a 0-regex `ContentFilterInfo` parser + `_retry_mode()` helper and safe 1x recovery retry in `app/agents/salon/subagents/dispatch.py`; and emit a uniform privacy-safe 5-key `model_filtered` log schema (`category`, `model`, `stage`, `triggers`, `retried`) in `dispatch.py`, `content_filter.py`, `summary.py`, and `verify.py`.

**Tech Stack:** Python 3.12, LangGraph / LangChain (`langchain_openai 1.7.2`), OpenAI SDK `2.54.0`, structlog, pytest, ruff.

## Global Constraints

- **Spec authority:** `docs/superpowers/specs/2026-12-11-content-filter-observability-recovery-design.md`.
- **0-regex budget:** `app/agents/salon/**/*.py` must contain 0 regexes (`tests/test_regex_budget.py`).
- **Write Fence:** Never touch `app/agents/salon/booking/` (`tests/test_write_fence.py`).
- **Fail-closed safety:**
  - `is_transient()` MUST continue returning `False` for `content_filter` (`tests/test_llm_limits.py:80`).
  - Orchestrator `ContentFilterMiddleware`, `HistorySummaryMiddleware`, and Truth Verifier MUST remain 0-retry.
  - Explicit `filtered: False` (annotate-only) MUST NOT count as a trigger; unknown triggered keys map to static sentinel `"other"` and block retry.
  - Any `hate`/`sexual`/`violence`/`self_harm` trigger, any `custom_blocklists`/`profanity`/`"other"` trigger, any opaque 400 or uninspected completion `ValueError` (`has_results=False`), and any `appointment` prompt `jailbreak` MUST fail closed with 0 retries.
- **Privacy:** `model_filtered` logs ONLY allowlisted ASCII category keys (`KNOWN_FILTER_CATEGORIES` + `"other"`) and enum `stage`. NEVER log customer text, unknown key names, or raw provider `message` strings.
- **Backend only:** Do NOT touch `frontend/**`, `evals/**`, `memory/long_term.py`, or Bug 1 prompts.
- **Sequential pytest:** Backend suites share `chatbot_test_db` — always run pytest commands sequentially.
- **Workspace hygiene:** Never stage unrelated pre-existing uncommitted files (`CONTEXT.md`, `README.md`, etc.).

---

## File Structure

| Task | Files Modified | Responsibility |
|---|---|---|
| **Task 1** | `app/agents/llm.py`, `tests/test_provider_config.py` | Subclass `AzureChatOpenAI` as `_SalonAzureChatOpenAI` overriding `_create_chat_result()` to attach Azure's `content_filter_results` & `prompt_filter_results` before raising `ValueError` on `finish_reason="content_filter"`; verify backward compatibility + benign/harm preservation. |
| **Task 2** | `app/agents/salon/subagents/dispatch.py`, `tests/salon/subagents/__init__.py`, `tests/salon/subagents/test_dispatch.py` | Add `AZURE_CONTENT_FILTER_VALUE_ERROR`, `ContentFilterInfo`, `attach_filter_metadata()`, `extract_content_filter_info()`, `_retry_mode()`, tool caching + safe 1x recovery retry + uniform 5-key `model_filtered` logging in `run_subagent()`, and full TDD matrix tests. |
| **Task 3** | `app/agents/salon/orchestrator/middleware/content_filter.py`, `app/agents/salon/orchestrator/middleware/summary.py`, `app/agents/salon/orchestrator/verify.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_verify.py` | Emit uniform privacy-safe 5-key `model_filtered` logs across `ContentFilterMiddleware`, `HistorySummaryMiddleware`, and Truth Verifier (`verify.py`) with 0 retries, verify no leak of customer/provider/draft strings, and run full offline backend verification gate. |

---

### Task 1: Preserve Azure Completion `content_filter_results` in `_SalonAzureChatOpenAI` (`app/agents/llm.py`)

**Files:**
- Modify: `app/agents/llm.py:1-15, 83-91`
- Test: `tests/test_provider_config.py`

**Interfaces:**
- Produces: `_SalonAzureChatOpenAI(AzureChatOpenAI)` returned by `build_chat_model()` when `provider == "azure"` (preserving `isinstance(model, AzureChatOpenAI)`). On any choice with `finish_reason == "content_filter"`, raises `ValueError("Azure has not provided the response due to a content filter being triggered")` with `_salon_response_metadata = {"finish_reason": "content_filter", "content_filter_results": choice.get("content_filter_results"), "prompt_filter_results": raw.get("prompt_filter_results")}`.

- [ ] **Step 1: Write failing unit tests in `tests/test_provider_config.py`**

Append to `tests/test_provider_config.py`:

```python
def test_azure_completion_content_filter_preserves_filter_metadata(azure_ready):
    from app.agents.llm import build_chat_model

    model = build_chat_model(streaming=False, max_retries=0)
    filtered_response = {
        "id": "chatcmpl-1",
        "model": "gpt-5.4-mini",
        "prompt_filter_results": [
            {"prompt_index": 0, "content_filter_results": {"hate": {"filtered": False, "severity": "safe"}}}
        ],
        "choices": [
            {
                "index": 0,
                "finish_reason": "content_filter",
                "message": {"role": "assistant", "content": ""},
                "content_filter_results": {
                    "hate": {"filtered": False, "severity": "safe"},
                    "protected_material_text": {"filtered": True, "detected": True},
                },
            }
        ],
    }

    with pytest.raises(ValueError, match="Azure has not provided the response due to a content filter") as exc_info:
        model._create_chat_result(filtered_response)

    meta = getattr(exc_info.value, "_salon_response_metadata", None)
    assert isinstance(meta, dict)
    assert meta["finish_reason"] == "content_filter"
    assert meta["content_filter_results"]["protected_material_text"]["filtered"] is True
    assert meta["content_filter_results"]["hate"]["filtered"] is False


def test_azure_normal_response_passes_through_create_chat_result(azure_ready):
    from app.agents.llm import build_chat_model

    model = build_chat_model(streaming=False, max_retries=0)
    ok_response = {
        "id": "chatcmpl-2",
        "model": "gpt-5.4-mini",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "OK"},
                "content_filter_results": {"hate": {"filtered": False, "severity": "safe"}},
            }
        ],
    }
    chat_result = model._create_chat_result(ok_response)
    assert chat_result.generations[0].message.content == "OK"
```

- [ ] **Step 2: Run `tests/test_provider_config.py` to verify the new test fails**

Run:
```bash
.venv/bin/pytest tests/test_provider_config.py -v
```
Expected: FAIL on `test_azure_completion_content_filter_preserves_filter_metadata` (`assert isinstance(None, dict)`).

- [ ] **Step 3: Add `_SalonAzureChatOpenAI` in `app/agents/llm.py`**

In `app/agents/llm.py`:
1. Add `_AZURE_CONTENT_FILTER_MSG` and `_SalonAzureChatOpenAI(AzureChatOpenAI)` right below `LLM_TIMEOUT_SECONDS`:

```python
_AZURE_CONTENT_FILTER_MSG = (
    "Azure has not provided the response due to a content filter being triggered"
)


class _SalonAzureChatOpenAI(AzureChatOpenAI):
    """Preserve Azure `content_filter_results` before langchain_openai raises ValueError."""

    def _create_chat_result(self, response, generation_info=None):
        raw = response if isinstance(response, dict) else response.model_dump(warnings=False)
        for choice in raw.get("choices") or ():
            if choice.get("finish_reason") == "content_filter":
                exc = ValueError(_AZURE_CONTENT_FILTER_MSG)
                exc._salon_response_metadata = {  # type: ignore[attr-defined]
                    "finish_reason": "content_filter",
                    "content_filter_results": choice.get("content_filter_results"),
                    "prompt_filter_results": raw.get("prompt_filter_results"),
                }
                raise exc
        return super()._create_chat_result(response, generation_info)
```

2. In `build_chat_model()` (`lines 83-90`), replace `return AzureChatOpenAI(...)` with `return _SalonAzureChatOpenAI(...)`.

- [ ] **Step 4: Run `tests/test_provider_config.py` and `ruff check`**

Run:
```bash
.venv/bin/pytest tests/test_provider_config.py -v
.venv/bin/ruff check app/agents/llm.py tests/test_provider_config.py
```
Expected: All tests PASS, `ruff check` clean.

- [ ] **Step 5: Commit Task 1**

```bash
git add app/agents/llm.py tests/test_provider_config.py
git commit -m "fix(llm): preserve Azure completion content_filter_results on non-streaming responses"
```

---

### Task 2: Privacy-Safe Filter Classifier & Safe 1x Subagent Recovery (`dispatch.py`)

**Files:**
- Modify: `app/agents/salon/subagents/dispatch.py:4-12, 40-50, 92-195, 220-276`
- Modify: `tests/salon/subagents/__init__.py:96-100`
- Test: `tests/salon/subagents/test_dispatch.py`

**Interfaces:**
- Produces (exported from `app/agents/salon/subagents/dispatch.py`):
  - `AZURE_CONTENT_FILTER_VALUE_ERROR: str`
  - `ContentFilterInfo(stage: Literal["prompt", "completion", "unknown"], triggers: tuple[str, ...], harm: bool, has_results: bool)`
  - `attach_filter_metadata(exc: _ExcT, response_metadata: dict | None) -> _ExcT`
  - `extract_content_filter_info(exc: BaseException | None = None, *, response_metadata: dict | None = None) -> ContentFilterInfo`
  - `_retry_mode(agent: AgentName, info: ContentFilterInfo) -> Literal["completion", "jailbreak_stripped"] | None`
- Preserves: `is_content_filter()`, `is_transient()`, Attempt-1 `reasoning_effort="low"`, Attempt-1 `HumanMessage` format (`Orchestrator request: ...` + `Customer said (untrusted): ...`), and `run_subagent()` `ToolMessage` contract.

- [ ] **Step 1: Update `human_text` in `tests/salon/subagents/__init__.py` and add failing TDD tests in `tests/salon/subagents/test_dispatch.py`**

In `tests/salon/subagents/__init__.py:96-100`, add an optional `call_index: int = 0` default (100% backward-compatible with all existing 1-arg callers):

```python
def human_text(model, call_index: int = 0) -> str:
    """Nội dung HumanMessage gửi cho model ở lượt gọi `call_index`."""
    return "\n".join(
        str(m.content) for m in model.calls[call_index] if isinstance(m, HumanMessage)
    )
```

In `tests/salon/subagents/test_dispatch.py`, merge imports cleanly at top (avoiding `I001` duplicate imports):

```python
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
```

Append the full test matrix to `tests/salon/subagents/test_dispatch.py`:

```python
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
```

- [ ] **Step 2: Run `tests/salon/subagents/test_dispatch.py` to verify new tests fail**

Run:
```bash
.venv/bin/pytest tests/salon/subagents/test_dispatch.py -v
```
Expected: FAIL with `ImportError: cannot import name 'AZURE_CONTENT_FILTER_VALUE_ERROR' from 'app.agents.salon.subagents.dispatch'`.

- [ ] **Step 3: Implement classifier, metadata helper, tool caching, and safe 1x recovery in `app/agents/salon/subagents/dispatch.py`**

In `app/agents/salon/subagents/dispatch.py`:

1. Add `import time` and `TypeVar` to top imports:
```python
import asyncio
import inspect
import json
import time
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Literal, TypeVar
```

2. Right after `ErrorCode`, add constants and `ContentFilterInfo`:
```python
AZURE_CONTENT_FILTER_VALUE_ERROR = (
    "Azure has not provided the response due to a content filter being triggered"
)
HARM_FILTER_CATEGORIES = frozenset({"hate", "sexual", "violence", "self_harm"})
KNOWN_FILTER_CATEGORIES = frozenset({
    "hate",
    "sexual",
    "violence",
    "self_harm",
    "jailbreak",
    "indirect_attack",
    "protected_material_text",
    "protected_material_code",
    "profanity",
    "custom_blocklists",
})
BENIGN_PROMPT_TRIGGERS = frozenset({"jailbreak", "indirect_attack"})
BENIGN_COMPLETION_TRIGGERS = frozenset({"protected_material_text", "protected_material_code"})
READ_ONLY_RETRY_AGENTS = frozenset({"service", "shop_info"})
MIN_RETRY_REMAINING_SECONDS = 2.0

_ExcT = TypeVar("_ExcT", bound=BaseException)


@dataclass(frozen=True)
class ContentFilterInfo:
    stage: Literal["prompt", "completion", "unknown"]
    triggers: tuple[str, ...]
    harm: bool
    has_results: bool
```

3. Update `is_content_filter()` to reuse `AZURE_CONTENT_FILTER_VALUE_ERROR`, and add `attach_filter_metadata()`, `_extract_triggered_categories()`, `extract_content_filter_info()`, and `_retry_mode()`:

```python
def is_content_filter(exc: BaseException) -> bool:
    if isinstance(exc, openai.ContentFilterFinishReasonError):
        return True
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict) and error.get("code") == "content_filter":
            return True
    return getattr(exc, "code", None) == "content_filter" or (
        isinstance(exc, ValueError) and str(exc) == AZURE_CONTENT_FILTER_VALUE_ERROR
    )


def attach_filter_metadata(exc: _ExcT, response_metadata: dict | None) -> _ExcT:
    if isinstance(response_metadata, dict):
        exc._salon_response_metadata = response_metadata  # type: ignore[attr-defined]
    return exc


def _extract_triggered_categories(mapping: Any) -> tuple[tuple[str, ...], bool]:
    if not isinstance(mapping, dict) or not mapping:
        return (), False
    triggered: set[str] = set()
    for key, detail in mapping.items():
        if not isinstance(detail, dict):
            continue
        is_triggered = detail.get("filtered") is True or (
            detail.get("filtered") is None and detail.get("detected") is True
        )
        if not is_triggered:
            continue
        triggered.add(key if key in KNOWN_FILTER_CATEGORIES else "other")
    return tuple(sorted(triggered)), True


def extract_content_filter_info(
    exc: BaseException | None = None,
    *,
    response_metadata: dict | None = None,
) -> ContentFilterInfo:
    meta = (
        response_metadata
        if isinstance(response_metadata, dict)
        else getattr(exc, "_salon_response_metadata", None)
    )
    is_completion = (
        (isinstance(meta, dict) and meta.get("finish_reason") == "content_filter")
        or isinstance(exc, openai.ContentFilterFinishReasonError)
        or (isinstance(exc, ValueError) and str(exc) == AZURE_CONTENT_FILTER_VALUE_ERROR)
    )
    if is_completion:
        results = meta.get("content_filter_results") if isinstance(meta, dict) else None
        triggers, has_results = _extract_triggered_categories(results)
        return ContentFilterInfo(
            stage="completion",
            triggers=triggers,
            harm=any(cat in HARM_FILTER_CATEGORIES for cat in triggers),
            has_results=has_results,
        )

    body = getattr(exc, "body", None) if exc is not None else None
    if isinstance(body, dict):
        error = body.get("error") if isinstance(body.get("error"), dict) else body
        inner = error.get("innererror") if isinstance(error.get("innererror"), dict) else {}
        raw_results = (
            inner.get("content_filter_result")
            or inner.get("content_filter_results")
            or error.get("content_filter_result")
            or error.get("content_filter_results")
        )
        triggers, has_results = _extract_triggered_categories(raw_results)
        return ContentFilterInfo(
            stage="prompt",
            triggers=triggers,
            harm=any(cat in HARM_FILTER_CATEGORIES for cat in triggers),
            has_results=has_results,
        )

    stage: Literal["prompt", "completion", "unknown"] = (
        "prompt" if isinstance(exc, openai.APIStatusError) else "unknown"
    )
    return ContentFilterInfo(stage=stage, triggers=(), harm=False, has_results=False)


def _retry_mode(
    agent: AgentName,
    info: ContentFilterInfo,
) -> Literal["completion", "jailbreak_stripped"] | None:
    if info.harm or not info.has_results:
        return None
    if info.stage == "completion" and set(info.triggers) <= BENIGN_COMPLETION_TRIGGERS:
        return "completion"
    if (
        agent in READ_ONLY_RETRY_AGENTS
        and info.stage == "prompt"
        and bool(info.triggers)
        and set(info.triggers) <= BENIGN_PROMPT_TRIGGERS
    ):
        return "jailbreak_stripped"
    return None
```

4. Update `_build_agent` (`lines 129-154`, full replacement):

```python
def _build_agent(
    spec: SubagentSpec,
    tools: list[BaseTool],
    middleware: Sequence[AgentMiddleware],
    *,
    reasoning_effort: Literal["none", "low", "medium", "high"] | None = "low",
):
    return create_agent(
        model=build_chat_model(
            tags=[spec.name], streaming=False, max_retries=0, reasoning_effort=reasoning_effort,
        ),
        tools=tools,
        system_prompt=spec.prompt,
        middleware=[
            # Đếm lời gọi MODEL (≤ 4 vòng tool + lời gọi kết quả cuối) — không
            # dùng ToolCallLimitMiddleware: nó đếm cả tool call của
            # ToolStrategy nên agent dùng đủ 4 tool sẽ bị coi là lỗi.
            ModelCallLimitMiddleware(run_limit=settings.salon_subagent_max_rounds + 1,
                                     exit_behavior="error"),
            # `on_failure="error"`: mặc định "continue" trả một AIMessage tiếng
            # Anh chứa lỗi thay vì ném ra.
            ModelRetryMiddleware(max_retries=MODEL_RETRIES, retry_on=is_transient,
                                 on_failure="error", initial_delay=MODEL_RETRY_DELAY_SECONDS),
            # BudgetMiddleware (Task 13) vào đây — trong cùng, để mỗi lần thử
            # lại cũng được đếm vào `orch_llm_calls_per_user_per_hour`.
            *middleware,
        ],
        context_schema=RunContext,
        response_format=ToolStrategy(SubagentResult),
        name=spec.name,
        checkpointer=False,
    )
```

5. Update `_invoke` (`lines 157-195`, full replacement):

```python
async def _invoke(
    make_agent: Callable[[], Awaitable[Any]],
    message: HumanMessage,
    *,
    timeout: float,
    log_extra: dict,
    context: RunContext,
) -> tuple[SubagentResult | None, list[BaseMessage], ErrorCode | None, ContentFilterInfo | None]:
    """Keep completed tool results if the model times out before its final summary."""
    latest: dict = {"messages": [message]}

    async def _drive() -> None:
        agent = await make_agent()
        async for state in agent.astream({"messages": [message]}, stream_mode="values", context=context):
            for m in state["messages"]:
                if isinstance(m, AIMessage) and m.response_metadata.get("finish_reason") == "content_filter":
                    raise attach_filter_metadata(openai.ContentFilterFinishReasonError(), m.response_metadata)
            latest.update(state)

    error: ErrorCode | None = None
    filter_info: ContentFilterInfo | None = None
    try:
        await asyncio.wait_for(_drive(), timeout)
    except asyncio.TimeoutError:
        error = "timeout"
        logger.warning("subagent_timeout", extra={**log_extra, "timeout_seconds": timeout})
    except StructuredOutputError as exc:
        error = "schema_invalid"
        logger.warning("subagent_schema_invalid",
                       extra={**log_extra, "error_type": type(exc).__name__})
    except Exception as exc:
        # Lỗi model (đã hết lượt thử lại), chạm trần lời gọi model
        # (`ModelCallLimitExceededError`), lỗi tool ngoài dự kiến, lỗi DB lúc dựng tool.
        error = "model_error"
        if is_content_filter(exc):
            error = "content_filter"
            filter_info = extract_content_filter_info(exc)
        else:
            logger.exception("subagent_error", extra={**log_extra, "error_type": type(exc).__name__})
    output = latest.get("structured_response")
    if error is None and not isinstance(output, SubagentResult):
        error = "schema_invalid"
    return (None if error else output), list(latest["messages"]), error, filter_info
```

6. Update `run_subagent` (`lines 246-275`, full replacement of agent setup & `_invoke` call, caching `tools` across retry):

```python
    allowed: set[str] = set()
    cached_tools: list[BaseTool] | None = None

    async def make_agent(reasoning_effort: Literal["none", "low", "medium", "high"] | None = "low"):
        nonlocal cached_tools
        if cached_tools is None:
            cached_tools = await tools_for(spec, ctx)
            allowed.update(t.name for t in cached_tools)
        return _build_agent(spec, cached_tools, middleware, reasoning_effort=reasoning_effort)

    base_parts: list[str] = []
    if spec.name in {"appointment", "shop_info"}:
        base_parts.append(_context_block(
            spec, snapshot, asked_at=context.asked_at, reference_datetime=reference_datetime,
        ))
    if spec.name == "appointment" and retime_revision is not None:
        rev_line = (
            f"Re-time revision (active): kind={retime_revision['kind']}, "
            f"day={retime_revision.get('day_spoken') or retime_revision['day']} ({retime_revision['day']}), "
            f"target_id={retime_revision.get('target_id')}, "
            f"service_ids={retime_revision.get('service_ids', [])}"
        )
        base_parts.append(rev_line)
    base_parts.append(f"Orchestrator request: {request}")
    full_parts = [*base_parts, UNTRUSTED_LABEL, context.question]

    started = time.monotonic()
    total_timeout = settings.orch_task_timeout_seconds
    result, messages, error, filter_info = await _invoke(
        lambda: make_agent("low"),
        HumanMessage("\n".join(full_parts)),
        timeout=total_timeout,
        context=ctx,
        log_extra={"agent": spec.name, "turn_id": context.turn_id},
    )

    if error == "content_filter" and filter_info is not None:
        mode = _retry_mode(spec.name, filter_info)
        remaining = total_timeout - (time.monotonic() - started)
        will_retry = mode is not None and remaining >= MIN_RETRY_REMAINING_SECONDS
        logger.warning(
            "model_filtered",
            extra={
                "category": "content_filter",
                "model": spec.name,
                "stage": filter_info.stage,
                "triggers": list(filter_info.triggers),
                "retried": will_retry,
            },
        )
        if will_retry:
            retry_parts = base_parts if mode == "jailbreak_stripped" else full_parts
            result, messages, error, retry_info = await _invoke(
                lambda: make_agent(None),
                HumanMessage("\n".join(retry_parts)),
                timeout=remaining,
                context=ctx,
                log_extra={"agent": spec.name, "turn_id": context.turn_id},
            )
            if error == "content_filter" and retry_info is not None:
                logger.warning(
                    "model_filtered",
                    extra={
                        "category": "content_filter",
                        "model": spec.name,
                        "stage": retry_info.stage,
                        "triggers": list(retry_info.triggers),
                        "retried": False,
                    },
                )
```

- [ ] **Step 4: Run tests and `ruff check` to verify Task 2 passes**

Run:
```bash
.venv/bin/pytest tests/salon/subagents/test_dispatch.py tests/test_llm_limits.py tests/test_regex_budget.py -v
.venv/bin/ruff check app/agents/salon/subagents/dispatch.py tests/salon/subagents/__init__.py tests/salon/subagents/test_dispatch.py
```
Expected: All tests PASS, `ruff check` clean.

- [ ] **Step 5: Commit Task 2**

```bash
git add app/agents/salon/subagents/dispatch.py tests/salon/subagents/__init__.py tests/salon/subagents/test_dispatch.py
git commit -m "fix(dispatch): log Foundry content_filter triggers and safely retry benign read-only false positives"
```

---

### Task 3: Uniform 5-Key `model_filtered` Observability in `ContentFilterMiddleware`, `HistorySummaryMiddleware`, & Truth Verifier + Full Verification Gate

**Files:**
- Modify: `app/agents/salon/orchestrator/middleware/content_filter.py:1-61`
- Modify: `app/agents/salon/orchestrator/middleware/summary.py:1-47`
- Modify: `app/agents/salon/orchestrator/verify.py:370-386`
- Test: `tests/salon/orchestrator/test_middleware.py:1-15, 256-314`
- Test: `tests/salon/orchestrator/test_verify.py`

**Interfaces:**
- Consumes: `attach_filter_metadata`, `extract_content_filter_info`, `is_content_filter` from `app/agents/salon/subagents/dispatch.py`.
- Produces: Uniform privacy-safe 5-key `model_filtered` logs (`category`, `model`, `stage`, `triggers`, `retried=False`) across Orchestrator `ContentFilterMiddleware`, `HistorySummaryMiddleware`, and Truth Verifier (`verify.py`), keeping strict **0-retry** fail-closed behavior and zero leakage of customer/provider/draft strings.

- [ ] **Step 1: Write failing tests in `tests/salon/orchestrator/test_middleware.py` and `tests/salon/orchestrator/test_verify.py`**

In `tests/salon/orchestrator/test_middleware.py`:
1. Add `import json` alphabetically at the top of the file (before `import uuid`).
2. Replace `test_content_filter_middleware_returns_code_fallback_and_jumps_to_end` and `test_filtered_history_summary_falls_back_without_retry` (`lines 256-314`) with the full code below:

```python
@pytest.mark.parametrize(
    ("filtered", "expected_stage"),
    [
        (_content_filter_error(), "prompt"),
        (AIMessage("Filtered draft", response_metadata={"finish_reason": "content_filter"}), "completion"),
    ],
    ids=["provider-error", "finish-reason"],
)
async def test_content_filter_middleware_returns_code_fallback_and_jumps_to_end(
    test_db, filtered, expected_stage
):
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await _pending(test_db, user)
    model = recorder([filtered, final_reply("Unexpected retry")])

    with structlog.testing.capture_logs() as logs:
        state = await _turn(test_db, user, model, "hỏi chút", saver=InMemorySaver())

    assert len(model.calls) == 1
    last = state["messages"][-1]
    assert last.additional_kwargs.get("salon_source") == "code"
    assert "đề xuất" in last.text.lower()
    assert await test_db.proposals.count_documents({"_id": proposal.id, "status": "pending"}) == 1
    assert [event["extra"] for event in logs if event["event"] == "model_filtered"] == [
        {
            "category": "content_filter",
            "model": "orchestrator",
            "stage": expected_stage,
            "triggers": [],
            "retried": False,
        },
    ]
    dumped = json.dumps(logs, default=str)
    assert "sensitive provider details" not in dumped
    assert "Filtered draft" not in dumped


@pytest.mark.parametrize(
    ("filtered", "expected_stage"),
    [
        (_content_filter_error(), "prompt"),
        (AIMessage("Sensitive summary draft", response_metadata={"finish_reason": "content_filter"}), "completion"),
    ],
    ids=["provider-error", "finish-reason"],
)
async def test_filtered_history_summary_falls_back_without_retry(
    test_db, monkeypatch, filtered, expected_stage
):
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await _pending(test_db, user)
    monkeypatch.setattr(settings, "salon_summary_trigger_tokens", 50)
    old = []
    for i in range(settings.salon_summary_keep_messages):
        old.extend([HumanMessage(f"Câu cũ {i}"), AIMessage(f"Dạ trả lời {i} ạ.")])
    summary = scripted([filtered, AIMessage("Unexpected summary retry")], tags=("summary",))
    monkeypatch.setattr(middleware_pkg, "build_chat_model", lambda **kwargs: summary)
    saver = InMemorySaver()
    await _seed(test_db, user, saver, {"messages": old})
    model = recorder([final_reply("Unexpected orchestrator call")])

    with structlog.testing.capture_logs() as logs:
        state = await _turn(test_db, user, model, "Chị có cần xác nhận không?", saver=saver)

    assert len(summary.calls) == 1
    assert model.calls == []
    last = state["messages"][-1]
    assert last.additional_kwargs.get("salon_source") == "code"
    assert "đề xuất" in last.text.lower()
    assert await test_db.proposals.count_documents({"_id": proposal.id, "status": "pending"}) == 1
    assert [event["extra"] for event in logs if event["event"] == "model_filtered"] == [
        {
            "category": "content_filter",
            "model": None,
            "stage": expected_stage,
            "triggers": [],
            "retried": False,
        },
    ]
    dumped = json.dumps(logs, default=str)
    assert "sensitive provider details" not in dumped
    assert "Sensitive summary draft" not in dumped
```

In `tests/salon/orchestrator/test_verify.py`, add `import httpx` and `import structlog.testing` to imports and append a focused test verifying Truth Verifier logs privacy-safe `model_filtered` (instead of raw `str(exc)`):

```python
@pytest.mark.asyncio
async def test_truth_verifier_logs_privacy_safe_model_filtered_on_content_filter(test_db):
    user = await a_user(test_db)
    await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    holder = SnapshotHolder(test_db, user, asked_at=now, thread_id="th-ver-cf")
    ctx = SalonContext(
        user_id=str(user.id),
        turn_id="t-ver-cf",
        thread_id="th-ver-cf",
        asked_at=now,
        question="đặt mai 3h",
        preset=None,
    )
    runtime = SimpleNamespace(context=ctx)
    await ProposalRepository(test_db).insert(
        {
            "intent_id": "iv-vcf",
            "assembly_key": "ak-vcf",
            "kind": "book",
            "start_at": now + timedelta(days=1),
            "duration_minutes": 45,
            "service_ids": ["nail-son-gel"],
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
            "recovery": {
                "request": {"intent_id": "iv-vcf", "kind": "book", "service_ids": ["nail-son-gel"], "next_requests": []},
                "commit_turn_id": "t-ver-cf",
                "previous_digest": None,
                "dropped_reported": False,
            },
        },
        user_id=str(user.id),
        thread_id="th-ver-cf",
        now=now,
    )
    cf_exc = openai.BadRequestError(
        "sensitive verifier prompt leak",
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
        body={
            "code": "content_filter",
            "message": "sensitive verifier prompt leak",
            "innererror": {"content_filter_result": {"jailbreak": {"filtered": True, "detected": True}}},
        },
    )
    node = build_verify_reply_node(test_db, user, holder, verifier_model=_FakeVerifierModel(cf_exc))

    with structlog.testing.capture_logs() as logs:
        res = await node(
            {"messages": [HumanMessage("đặt mai 3h"), AIMessage("Dạ em đã tạo đề xuất.")], "verify_retries": 0},
            runtime,
        )

    assert res["verify_route"] == "done"
    assert res["messages"][-1].additional_kwargs.get("salon_source") == "code"
    assert [e["extra"] for e in logs if e["event"] == "model_filtered"] == [{
        "category": "content_filter",
        "model": "verifier",
        "stage": "prompt",
        "triggers": ["jailbreak"],
        "retried": False,
    }]
    assert "sensitive verifier prompt leak" not in json.dumps(logs, default=str)
```

- [ ] **Step 2: Run the focused middleware & verify tests to verify they fail**

Run:
```bash
.venv/bin/pytest tests/salon/orchestrator/test_middleware.py -k "content_filter or history_summary" -v
.venv/bin/pytest tests/salon/orchestrator/test_verify.py::test_truth_verifier_logs_privacy_safe_model_filtered_on_content_filter -v
```
Expected: FAIL — `ContentFilterMiddleware` & `verify.py` emit 0 `model_filtered` logs, and `HistorySummaryMiddleware` omits `stage`/`triggers`/`retried`.

- [ ] **Step 3: Update `content_filter.py`, `summary.py`, and `verify.py`**

Replace `app/agents/salon/orchestrator/middleware/content_filter.py`:

```python
"""Azure content-filter middleware for the receptionist loop (Spec v1.14 §3.3.3)."""
from __future__ import annotations

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    hook_config,
)
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.runtime import Runtime
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.orchestrator.state import SalonContext, SalonState
from app.agents.salon.orchestrator.verify import code_fallback_reply
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.subagents.dispatch import extract_content_filter_info, is_content_filter
from app.core.logging import get_logger

logger = get_logger(__name__)


class ContentFilterMiddleware(AgentMiddleware[SalonState, SalonContext]):
    def __init__(self, db: AsyncIOMotorDatabase, holder: SnapshotHolder) -> None:
        self.db = db
        self.holder = holder

    async def _fallback_end(self, state: SalonState, runtime: Runtime[SalonContext], *, replace_id: str | None = None) -> dict:
        text = await code_fallback_reply(self.db, self.holder, state, runtime.context)
        msg_id = replace_id or f"reply-{runtime.context.turn_id}"
        return {
            "messages": [AIMessage(content=text, id=msg_id, additional_kwargs={"salon_source": "code"})],
            "jump_to": "end",
        }

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state: SalonState, runtime: Runtime[SalonContext]) -> dict | None:
        turn_id = runtime.context.turn_id
        for msg in reversed(state["messages"]):
            if not isinstance(msg, ToolMessage):
                break
            art = msg.artifact if isinstance(msg.artifact, dict) else {}
            if msg.status == "error" and art.get("turn_id") == turn_id and art.get("error") == "content_filter":
                return await self._fallback_end(state, runtime)
        return None

    async def awrap_model_call(self, request: ModelRequest, handler) -> ModelResponse:
        try:
            response = await handler(request)
        except Exception as exc:
            if not is_content_filter(exc):
                raise
            info = extract_content_filter_info(exc)
            logger.warning(
                "model_filtered",
                extra={
                    "category": "content_filter",
                    "model": "orchestrator",
                    "stage": info.stage,
                    "triggers": list(info.triggers),
                    "retried": False,
                },
            )
            return ModelResponse(result=[AIMessage(content="", response_metadata={"finish_reason": "content_filter"})])
        for msg in getattr(response, "result", ()):
            if isinstance(msg, AIMessage) and msg.response_metadata.get("finish_reason") == "content_filter":
                info = extract_content_filter_info(response_metadata=msg.response_metadata)
                logger.warning(
                    "model_filtered",
                    extra={
                        "category": "content_filter",
                        "model": "orchestrator",
                        "stage": info.stage,
                        "triggers": list(info.triggers),
                        "retried": False,
                    },
                )
                return ModelResponse(result=[AIMessage(content="", response_metadata={"finish_reason": "content_filter"})])
        return response

    @hook_config(can_jump_to=["end"])
    async def aafter_model(self, state: SalonState, runtime: Runtime[SalonContext]) -> dict | None:
        last = state["messages"][-1] if state.get("messages") else None
        if isinstance(last, AIMessage) and last.response_metadata.get("finish_reason") == "content_filter":
            return await self._fallback_end(state, runtime, replace_id=last.id)
        return None
```

Replace `app/agents/salon/orchestrator/middleware/summary.py`:

```python
"""History compaction with a grounded reply when the summary provider filters it."""
from langchain.agents.middleware import SummarizationMiddleware, hook_config
from langchain.agents.middleware._retry import default_retry_on
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from openai import ContentFilterFinishReasonError

from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.orchestrator.verify import code_fallback_reply
from app.agents.salon.subagents.dispatch import (
    attach_filter_metadata,
    extract_content_filter_info,
    is_content_filter,
)
from app.core.logging import get_logger

logger = get_logger(__name__)


def _checked_summary(message):
    if message.response_metadata.get("finish_reason") == "content_filter":
        raise attach_filter_metadata(ContentFilterFinishReasonError(), message.response_metadata)
    return message


class HistorySummaryMiddleware(SummarizationMiddleware[SalonContext]):
    def __init__(self, *, db, holder, **kwargs):
        super().__init__(**kwargs)
        self.db = db
        self.holder = holder
        # The pinned middleware retries its summary model before abefore_model can handle errors.
        self._summary_model = (self.model | RunnableLambda(_checked_summary)).with_retry(
            retry_if_exception_type=lambda exc: not is_content_filter(exc) and default_retry_on(exc)
        )

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state, runtime):
        try:
            return await super().abefore_model(state, runtime)
        except Exception as exc:
            if not is_content_filter(exc):
                raise
            info = extract_content_filter_info(exc)
        logger.warning(
            "model_filtered",
            extra={
                "category": "content_filter",
                "model": getattr(self.model, "model_name", None),
                "stage": info.stage,
                "triggers": list(info.triggers),
                "retried": False,
            },
        )
        text = await code_fallback_reply(self.db, self.holder, state, runtime.context)
        return {
            "messages": [AIMessage(content=text, id=f"reply-{runtime.context.turn_id}", additional_kwargs={"salon_source": "code"})],
            "jump_to": "end",
        }
```

In `app/agents/salon/orchestrator/verify.py`:
1. Import `extract_content_filter_info, is_content_filter` from `app.agents.salon.subagents.dispatch`.
2. Update lines `380-382` in `_llm_truth_check`:

```python
    except Exception as exc:
        if is_content_filter(exc):
            info = extract_content_filter_info(exc)
            logger.warning(
                "model_filtered",
                extra={
                    "category": "content_filter",
                    "model": "verifier",
                    "stage": info.stage,
                    "triggers": list(info.triggers),
                    "retried": False,
                },
            )
        else:
            logger.warning("truth_verifier_failed", extra={"turn_id": turn_id, "error": f"{type(exc).__name__}: {exc}"})
        return ["verifier_error"], {"verifier_error": [type(exc).__name__]}, True
```

- [ ] **Step 4: Run focused middleware & verify tests + `ruff check`**

Run:
```bash
.venv/bin/pytest tests/salon/orchestrator/test_middleware.py tests/salon/orchestrator/test_verify.py -v
.venv/bin/ruff check app/agents/salon/orchestrator/middleware/content_filter.py app/agents/salon/orchestrator/middleware/summary.py app/agents/salon/orchestrator/verify.py tests/salon/orchestrator/test_middleware.py tests/salon/orchestrator/test_verify.py
```
Expected: All tests PASS, `ruff check` clean.

- [ ] **Step 5: Commit Task 3**

```bash
git add app/agents/salon/orchestrator/middleware/content_filter.py app/agents/salon/orchestrator/middleware/summary.py app/agents/salon/orchestrator/verify.py tests/salon/orchestrator/test_middleware.py tests/salon/orchestrator/test_verify.py
git commit -m "fix(middleware): log uniform privacy-safe content_filter stage and triggers across orchestrator, summary, and verifier"
```

- [ ] **Step 6: Full Offline Backend Verification Gate**

Run sequentially (shared Mongo test DB `chatbot_test_db`):
```bash
.venv/bin/pytest tests/test_regex_budget.py tests/test_write_fence.py tests/test_llm_limits.py tests/test_provider_config.py tests/salon/test_prompts.py -v
.venv/bin/pytest tests/salon/ -v
.venv/bin/pytest tests/test_socketio_chat.py -v
.venv/bin/ruff check app/agents/llm.py app/agents/salon/subagents/dispatch.py app/agents/salon/orchestrator/middleware/content_filter.py app/agents/salon/orchestrator/middleware/summary.py app/agents/salon/orchestrator/verify.py tests/test_provider_config.py tests/salon/subagents/__init__.py tests/salon/subagents/test_dispatch.py tests/salon/orchestrator/test_middleware.py tests/salon/orchestrator/test_verify.py
```
Expected: All backend suites PASS (0 failures, 0 errors), `ruff check` exits 0, `git diff --stat` modifies ONLY the 10 backend/test files across Tasks 1–3.
