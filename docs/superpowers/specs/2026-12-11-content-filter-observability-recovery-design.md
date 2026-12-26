# Bug 2 Design Spec: Azure AI Foundry `content_filter` Observability & Safe Subagent Recovery

- **Date:** 2026-12-11
- **Status:** Reviewed & Ready for Implementation
- **Baseline:** `henry/develop` @ `c42fd5f` (Post-v1.14 Backend/Evals Polish)
- **Evidence Source:** Live 20-scenario acceptance run on Azure AI Foundry (`gpt-5.4-mini`, `eastus2`) — `price-list-no-raw-digits#T1` (`"tiệm có những dịch vụ làm tóc nào, giá sao em?"`) hit a probabilistic `content_filter` false positive on the `service` subagent before `list_services` ran, and `dispatch.py:188` logged only `{'category': 'content_filter', 'model': 'service'}` without Azure's filter trigger details.

---

## 1. Problem Statement & Goals

When running on Azure AI Foundry deployments using `DefaultV2` guardrails (especially when the operator cannot edit portal content-filter policies), three gaps degrade reliability and debuggability:

1. **`langchain_openai` drops completion filter results on non-streaming Azure calls:** All salon LLMs pass `streaming=False`. In `langchain_openai.chat_models.azure.AzureChatOpenAI._create_chat_result()`, an HTTP 200 response with `finish_reason == "content_filter"` raises `ValueError("Azure has not provided the response due to a content filter being triggered")` **before** reading `choices[0]["content_filter_results"]`, erasing whether a benign filter (`protected_material_*` / reasoning cutoff) or a real harm category (`hate` / `sexual` / `violence` / `self_harm`) fired.
2. **Observability blind spot:** `dispatch.py:188` and `summary.py:40` log `model_filtered` with only `category` and `model`; `ContentFilterMiddleware` does not log `model_filtered` at all; and `verify.py:381` logs raw `str(exc)` on verifier exceptions.
3. **Brittle single-shot abort on benign subagent false positives:** A probabilistic Azure Foundry completion filter (`finish_reason="content_filter"` with verified safe harm categories) or a Prompt Shields `jailbreak` false positive on a read-only subagent (`service`, `shop_info` — whose input customer message already passed Azure's input filter cleanly in the Orchestrator) aborts the entire customer turn into a generic fallback (*"Dạ anh chị nói lại giúp em được không ạ?"*).

### Goals
- Preserve Azure's `content_filter_results` / `prompt_filter_results` metadata in `_SalonAzureChatOpenAI._create_chat_result()` (`app/agents/llm.py`) before raising `ValueError`.
- Emit a uniform, privacy-safe 5-key `model_filtered` log schema (`category`, `model`, `stage`, `triggers`, `retried`) across all 4 interactive LLM surfaces (`dispatch.py`, `ContentFilterMiddleware`, `HistorySummaryMiddleware`, and `verify.py` Truth Verifier) — **never logging customer text, unknown category key names, or raw provider `message` strings**.
- Allow **at most 1 safe recovery retry** inside `run_subagent()` strictly when Azure metadata positively proves a benign Foundry false positive, while keeping **100% fail-closed behavior** for all 4 harm categories, `custom_blocklists`, unknown `"other"` triggers, opaque/uninspected blocks, `appointment` prompt blocks, Orchestrator `ContentFilterMiddleware`, `HistorySummaryMiddleware`, and Truth Verifier.

---

## 2. Non-Goals & Hard Invariants

- **Non-Goals:**
  - Do NOT change `is_transient()` (`content_filter` remains non-retryable in `ModelRetryMiddleware` — `tests/test_llm_limits.py:80`).
  - Do NOT add retries to Orchestrator `ContentFilterMiddleware`, `HistorySummaryMiddleware`, or Truth Verifier (`tests/salon/orchestrator/test_middleware.py:272, 304`).
  - Do NOT alter the normal Attempt-1 prompt format or `reasoning_effort="low"` in `run_subagent()` (`tests/salon/subagents/test_dispatch.py:108, 126`).
  - Out of scope: background cross-day `app/agents/salon/memory/long_term.py` consolidation (not on the interactive turn path), Bug 1 (`vague-service-asks`), `evals/`, and `frontend/**`.
- **Hard Invariants:**
  - **0-regex budget** in `app/agents/salon/**/*.py` (`tests/test_regex_budget.py`).
  - **Write Fence** (`tests/test_write_fence.py`).
  - **Privacy invariant:** `model_filtered` logs only allowlisted ASCII category keys (`KNOWN_FILTER_CATEGORIES` + static sentinel `"other"`) and enum `stage` (`"prompt" | "completion" | "unknown"`) — zero customer wording, zero unknown provider keys, zero raw provider `message` strings.
  - **Fail-closed safety invariant:** Explicit `filtered: False` (annotate-only) is NEVER treated as a trigger; any unknown triggered key becomes `"other"` and blocks retry; any opaque prompt 400 or uninspected completion `ValueError` (`has_results=False`) blocks retry.
  - **Budget & timeout invariant:** Subagent retry runs through the same `BudgetMiddleware` (counts toward hourly user limit) and skips retry if remaining `orch_task_timeout_seconds < 2.0s`.

---

## 3. Component Design

### 3.1 Preserve Completion Filter Metadata in `_SalonAzureChatOpenAI` (`app/agents/llm.py`)

Subclass `AzureChatOpenAI` as `_SalonAzureChatOpenAI(AzureChatOpenAI)` (preserving `isinstance(model, AzureChatOpenAI)` for `tests/test_provider_config.py:52`) and override `_create_chat_result`:
- Dump `raw = response if isinstance(response, dict) else response.model_dump(warnings=False)`.
- If any choice in `raw.get("choices")` has `finish_reason == "content_filter"`, construct `ValueError(AZURE_CONTENT_FILTER_VALUE_ERROR)`, attach `_salon_response_metadata = {"finish_reason": "content_filter", "content_filter_results": choice.get("content_filter_results"), "prompt_filter_results": raw.get("prompt_filter_results")}`, and raise immediately (exact same exception type & message as `AzureChatOpenAI`, now carrying `content_filter_results`).
- Otherwise delegate to `super()._create_chat_result(response, generation_info)`.

### 3.2 Privacy-Safe Content-Filter Classifier (`app/agents/salon/subagents/dispatch.py`)

Constants & frozen dataclass `ContentFilterInfo` (0 regexes):
- `AZURE_CONTENT_FILTER_VALUE_ERROR = "Azure has not provided the response due to a content filter being triggered"`
- `HARM_FILTER_CATEGORIES = frozenset({"hate", "sexual", "violence", "self_harm"})`
- `KNOWN_FILTER_CATEGORIES = frozenset({"hate", "sexual", "violence", "self_harm", "jailbreak", "indirect_attack", "protected_material_text", "protected_material_code", "profanity", "custom_blocklists"})`
- `BENIGN_PROMPT_TRIGGERS = frozenset({"jailbreak", "indirect_attack"})`
- `BENIGN_COMPLETION_TRIGGERS = frozenset({"protected_material_text", "protected_material_code"})`
- `READ_ONLY_RETRY_AGENTS = frozenset({"service", "shop_info"})`
- `MIN_RETRY_REMAINING_SECONDS = 2.0`
- `ContentFilterInfo(stage: Literal["prompt", "completion", "unknown"], triggers: tuple[str, ...], harm: bool, has_results: bool)`

Trigger extraction (`_extract_triggered_categories(mapping)`):
- Returns `(triggers: tuple[str, ...], has_results: bool)`.
- `has_results = isinstance(mapping, dict) and bool(mapping)` (True only when Azure provided a non-empty structured filter dictionary).
- For each `key, detail` in `mapping.items()` where `isinstance(detail, dict)`:
  - `is_triggered = detail.get("filtered") is True or (detail.get("filtered") is None and detail.get("detected") is True)` (strictly ignores annotate-only `{"detected": True, "filtered": False}`).
  - If `is_triggered`: add `key` if `key in KNOWN_FILTER_CATEGORIES` else add static sentinel `"other"` (never leaking unknown provider key names, while still forcing fail-closed!).

Extraction precedence in `extract_content_filter_info(exc, *, response_metadata=None)`:
1. Completion path (`response_metadata` has `finish_reason == "content_filter"`, or `exc` is `ContentFilterFinishReasonError`, or `exc` is `ValueError(AZURE_CONTENT_FILTER_VALUE_ERROR)`):
   - `stage = "completion"`, inspect `meta.get("content_filter_results")` (where `meta` comes from explicit `response_metadata` or `getattr(exc, "_salon_response_metadata", None)`).
2. Prompt/API-error path (`exc.body` is a dict):
   - Supports BOTH wrapped (`body["error"]["innererror"]["content_filter_result"]`) and OpenAI-SDK-unwrapped (`body["innererror"]["content_filter_result"]` / `body["content_filter_result"]`) shapes.
   - `stage = "prompt"`.
3. Fallback: `stage = "prompt"` if `isinstance(exc, openai.APIStatusError)` else `"unknown"`, `triggers = ()`, `harm = False`, `has_results = False`.

### 3.3 Safe 1x Subagent Recovery Matrix (`app/agents/salon/subagents/dispatch.py`)

Helper `_retry_mode(agent: AgentName, info: ContentFilterInfo) -> Literal["completion", "jailbreak_stripped"] | None`:

| Attempt-1 Filter Signal | `harm` | `has_results` | Agent | Retry Allowed? | Attempt-2 Strategy |
|---|---|---|---|---|---|
| Any `hate` / `sexual` / `violence` / `self_harm` | `True` | Any | Any | **NO** | Fail-closed |
| `stage == "completion"`, `set(triggers) <= BENIGN_COMPLETION_TRIGGERS` (e.g. `protected_material_*` or all 4 harm flags verified `filtered: False`) | `False` | `True` | `service`, `shop_info`, `appointment` | **YES (1x)** | Same message, `reasoning_effort=None`, cached tools |
| `stage == "completion"` with `"other"` / `"custom_blocklists"` / `"profanity"` OR bare uninspected `ValueError` | `False` | `False` or non-benign | Any | **NO** | Fail-closed |
| `stage == "prompt"` & non-empty `set(triggers) <= BENIGN_PROMPT_TRIGGERS` (`jailbreak` / `indirect_attack` only) | `False` | `True` | `service`, `shop_info` ONLY | **YES (1x)** | Omit `UNTRUSTED_LABEL` + `context.question` (keep `<context>` if `shop_info` + `Orchestrator request: ...`), `reasoning_effort=None`, cached tools |
| `stage == "prompt"` `jailbreak` on `appointment` | `False` | `True` | `appointment` | **NO** | Fail-closed (`appointment` reads raw customer text for approx time) |
| `stage == "prompt"` opaque 400 (`triggers == ()`) or `"other"` / `"custom_blocklists"` | `False` | Any | Any | **NO** | Fail-closed |

- Remaining timeout check: skip retry if `remaining < MIN_RETRY_REMAINING_SECONDS` (`2.0s`).
- Cache `tools` inside `run_subagent`'s `make_agent` closure after Attempt 1 succeeds in building tools, avoiding a redundant MongoDB query on Attempt 2 while keeping Attempt 1 tool-build error handling identical (`test_dispatch.py:48-71`).

### 3.4 Uniform 5-Key `model_filtered` Observability Across All 4 Interactive Surfaces

All 4 surfaces emit:
```python
logger.warning(
    "model_filtered",
    extra={
        "category": "content_filter",
        "model": ...,         # "service"|"shop_info"|"appointment"|"orchestrator"|"verifier"|summary model_name
        "stage": info.stage,
        "triggers": list(info.triggers),
        "retried": ...,       # bool (True only on subagent Attempt 1 when retry is executed; False otherwise)
    },
)
```
- `app/agents/salon/subagents/dispatch.py`: Attempt 1 (`retried=will_retry`) + Attempt 2 if still filtered (`retried=False`).
- `app/agents/salon/orchestrator/middleware/content_filter.py`: `awrap_model_call` logs `model="orchestrator", retried=False` on both exception and `finish_reason="content_filter"` paths (0 retries).
- `app/agents/salon/orchestrator/middleware/summary.py`: `_checked_summary` calls `attach_filter_metadata(...)`, `abefore_model` logs `stage`, `triggers`, `retried=False` (0 retries).
- `app/agents/salon/orchestrator/verify.py`: `_llm_truth_check` checks `if is_content_filter(exc):` and logs privacy-safe `model_filtered` (`model="verifier", retried=False`) instead of raw `str(exc)` (0 retries, fail-closed).

---

## 4. Verification Plan

1. `tests/test_provider_config.py`: verify `_SalonAzureChatOpenAI` is `isinstance(..., AzureChatOpenAI)` and `_create_chat_result()` preserves `content_filter_results` for both benign and harm completion filters while passing normal responses through.
2. `tests/salon/subagents/test_dispatch.py`: full matrix tests for `extract_content_filter_info` (wrapped & unwrapped SDK bodies, annotate-only `detected=True, filtered=False`, unknown key -> `"other"`), `_retry_mode`, `SERVICE` completion & `jailbreak` 1x retry, `SHOP_INFO` `jailbreak` retry preserving `<context>`, fail-closed on harm (prompt & completion), opaque 400, bare `ValueError`, `appointment` `jailbreak`, second-attempt filter, timeout guard `< 2.0s`, `BudgetMiddleware` `LlmBudgetExceeded` on Attempt 2, and privacy assertions verifying neither customer text nor provider message leaks into logs.
3. `tests/salon/orchestrator/test_middleware.py` & `tests/salon/orchestrator/test_verify.py`: verify uniform 5-key `model_filtered` logs, 0 retries, and zero leak of sensitive provider/draft strings across `ContentFilterMiddleware`, `HistorySummaryMiddleware`, and Truth Verifier.
4. Full sequential offline backend gate (`test_regex_budget.py`, `test_write_fence.py`, `test_llm_limits.py`, `test_provider_config.py`, `tests/salon/`, `tests/test_socketio_chat.py`, `ruff check`).
