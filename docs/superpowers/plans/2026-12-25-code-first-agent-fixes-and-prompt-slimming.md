# Code-First Agent Fixes, Prompt Slimming & Orthogonal Judge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix all 4 live agent failure modes from `golden-reg-v1` via typed tool/dispatch contracts instead of prompt bloat, cut all 3 salon prompts by 22–32% below strict length ceilings, and isolate the 4 Langfuse Managed Judge axes so calibration is clean and orthogonal.

**Architecture:** `app/agents/salon/subagents/dispatch.py` isolates `service` from raw `Customer said (untrusted)` and normalizes domain-scoped `question_fields` deterministically in code (guarding against `service` asking for day/time and ensuring `appointment` surfaces missing/off-grid time fields on `book`/`move`). `app/agents/salon/orchestrator/tools.py` adds a required `purpose: Literal["book", "move", "cancel", "inquiry"]` parameter to `appointment_task` matching `service_task`. `app/agents/salon/orchestrator/middleware/context.py` renames `"Verified prices"` to `"Prices"` to stop English leakage. With those guarantees in code, all 3 prompts shrink significantly while retaining every safety/grounding rule, and `evals/evaluators.py` adds explicit 1-sentence axis-isolation boundaries across the 4 Managed Evaluators.

**Tech Stack:** Python 3.12, Pydantic v2, LangChain / LangGraph, pytest.

**Spec:** [docs/superpowers/specs/2026-12-25-code-first-agent-fixes-and-prompt-slimming-design.md](../specs/2026-12-25-code-first-agent-fixes-and-prompt-slimming-design.md)

## Global Constraints

- Preserve all architecture fences: `tests/test_regex_budget.py` (0 regex in `app/agents/salon/`), `tests/test_write_fence.py`, `tests/salon/test_architecture_fence.py`, `tests/salon/test_prompts.py`.
- Keep `get_service` intact in `app/agents/salon/subagents/service/tools.py` (required by `grounded_service_rows` for pinning selections from `list_services` / partial matches).
- Keep `service` in `READ_ONLY_RETRY_AGENTS` so benign content-filter false positives still retry cleanly with `reasoning_effort=None`.
- Prompt character caps (strictly enforced in `tests/salon/test_prompts.py`):
  - `len(ORCHESTRATOR_PROMPT) <= 6500` (down from 8,438)
  - `len(APPOINTMENT_PROMPT) <= 3500` (down from 4,818)
  - `len(SERVICE_PROMPT) <= 700` (down from 1,040)
- Prompts remain pure English (zero Vietnamese diacritics, zero forbidden words `con`/`cô`/`chú`/`bác`, Trap 18).
- Do NOT modify `evals/data/holdout/*` or soften `evals/data/regression/*`.
- Never execute live Azure or Langfuse calls during implementation or unit testing (Decision 7).

## Review Focus

1. **Mixed bundled `service_task` vs. pinned `get_service` fallback:** If a single `service` call runs two `search_services` queries where one hits `match_type="full"` and the other returns empty/partial/multiple matches without being pinned by `get_service` (or calls `list_services` without pinning via `get_service`), `_normalize_subagent_output` must NOT promote `need_info` to `ok`. Conversely, if a partial `search_services` or `list_services` fallback WAS pinned by `get_service` (so every lookup is resolved), bogus `["day"]` is stripped cleanly and `ok` is preserved. → Pinned in Task 1 (`test_normalize_service_does_not_mask_partial_or_empty_sibling_search`, `test_normalize_service_allows_pinned_get_service_after_partial_or_list`).
2. **`move` with day-only `target_booking` parse + valid `booking_slot`:** `_normalize_subagent_output` must ignore `parse_time` entries with `purpose="target_booking"` and inspect only the latest non-`target_booking` `parse_time`, so a valid move targeting a day-only appointment (or a self-corrected `parse_time`) never falsely triggers `need_info`. → Pinned in Task 1 (`test_normalize_appointment_ignores_target_booking_parse_time`).
3. **`asked_status == "yours"` (`cancel_first`) & direct `parse_time` `off_grid`:** When the latest `find_free_slots` / `hold_slot` reports `asked_status="yours"`, `_normalize_subagent_output` must short-circuit and preserve `status="ok"` (even if an earlier self-corrected `parse_time` was incomplete); meanwhile, `parse_time(status="invalid", reason="off_grid")` must still normalize to `question_fields=["time"]` even if `find_free_slots` was omitted or called without `around`. → Pinned in Task 1 (`test_normalize_appointment_preserves_ok_for_yours_slot`, `test_normalize_appointment_handles_direct_parse_time_off_grid`).
4. **Strict `ToolRulesMiddleware` validation on `appointment_task(request, purpose)`:** Missing `purpose` or invalid value (`"check_availability"`) must return `bad_args` before invoking `APPOINTMENT`. → Pinned in Task 2 (`test_tool_rules.py`).
5. **Prompt length ceilings & removal of `"Verified prices"` priming:** All 3 prompts stay under `700 / 3500 / 6500` chars with all safety/grounding invariants intact, and `<verified_db_state>` renders `- Prices (ONLY quote these VND ranges):`. → Pinned in Tasks 2 & 3.

---

## File Structure

| File | Action | Responsibility |
|---|---|---|
| `app/agents/salon/subagents/dispatch.py` | Modify | Omit `Customer said (untrusted)` for `service`; add pure `_normalize_subagent_output(...)` enforcing domain-scoped `question_fields` for `service` and `appointment`. |
| `tests/salon/subagents/test_dispatch.py` | Modify | Update `SERVICE` attempt-0 assertions (never receives `Customer said`) + comprehensive unit tests for `_normalize_subagent_output`. |
| `app/agents/salon/orchestrator/tools.py` | Modify | Add `AppointmentPurpose = Literal["book", "move", "cancel", "inquiry"]` required param on `appointment_task(request, purpose, runtime)` and pass `purpose=purpose` to `run_subagent`. |
| `app/agents/salon/orchestrator/middleware/context.py` | Modify | Rename `- Verified prices (...)` → `- Prices (...)` in `_render_verified_db_state`. |
| `tests/salon/orchestrator/test_tool_rules.py`, `test_middleware.py`, `test_graph.py`, `tests/salon/turn/test_run.py`, `test_native_booking_flows.py`, `tests/test_socketio_chat.py` | Modify | Pass required `purpose` on all `appointment_task` calls, test invalid/missing `purpose` → `bad_args`, update `"Prices ("` assertion. |
| `app/agents/salon/subagents/service/prompt.py` | Modify | Slim `SERVICE_PROMPT` to `<= 700` chars (no `get_service` after 1 `match_type="full"`). |
| `app/agents/salon/subagents/appointment/prompt.py` | Modify | Slim `APPOINTMENT_PROMPT` to `<= 3500` chars keyed cleanly on `Purpose: book|move|cancel|inquiry`. |
| `app/agents/salon/orchestrator/prompt.py` | Modify | Slim `ORCHESTRATOR_PROMPT` to `<= 6500` chars, update `appointment_task(request, purpose)`, cut redundant `"verified"` repetitions, forbid repeating internal labels like `"verified"`. |
| `tests/salon/test_prompts.py` | Modify | Update prompt assertions for `appointment_task(request, purpose)` and add strict character ceilings (`<= 700 / <= 3500 / <= 6500`). |
| `evals/evaluators.py` | Modify | Add explicit 1-sentence axis-isolation rules to `judge_factual_grounding`, `judge_answers_user`, and `judge_vietnamese_ux`. |
| `evals/calibration/judge_golden.json` | Modify | Update `cal-fault-fabricated-proposal` `"judge_answers_user"` from `1.0` to `0.0`. |
| `tests/evals/test_evaluators.py`, `tests/evals/test_scenarios.py` | Modify | Pin axis-isolation prompt rules and updated calibration expectation. |

---

### Task 1: Isolate `service_task` from `Customer said` & Add Domain-Scoped `_normalize_subagent_output`

**Files:**
- Modify: `app/agents/salon/subagents/dispatch.py`
- Test: `tests/salon/subagents/test_dispatch.py`

**Interfaces:**
- Consumes: `grounded_service_rows` (`app.agents.salon.shared.artifacts`), `AgentName`, `QuestionField` (`app.agents.salon.shared.schemas`).
- Produces (`app/agents/salon/subagents/dispatch.py`):
  - `_normalize_subagent_output(spec_name: AgentName, purpose: str | None, summary: dict[str, Any], results: list[dict[str, Any]], error: ErrorCode | None) -> dict[str, Any]`
  - `run_subagent(...)` omits `UNTRUSTED_LABEL + context.question` when `spec.name == "service"` and runs `_normalize_subagent_output` before building `artifact` and `content`.

- [ ] **Step 1: Write failing tests in `tests/salon/subagents/test_dispatch.py`**

Add tests pinning:
1. `SERVICE` never receives `Customer said (untrusted):` on attempt 0 or retry attempt 1 (update lines 479–480 and 631–632 so `SERVICE` asserts `"Customer said (untrusted):" not in human_text(..., 0)` while `SHOP_INFO` still tests stripping between attempt 0 and attempt 1).
2. `_normalize_subagent_output` for `service`:
   - Strips `"day"`/`"time"` when `search_services` hit 1 `match_type="full"` and promotes `need_info` → `ok` (`question_fields=[]`, `question_text=None`), and strips stray `question_fields` when `status="ok"`.
   - `test_normalize_service_does_not_mask_partial_or_empty_sibling_search` (Review Focus #1): 1 `match_type="full"` + 1 partial/empty `search_services` (without `get_service`) with bogus `["day"]` keeps `status="need_info"`, `question_fields=["service"]`.
   - `test_normalize_service_allows_pinned_get_service_after_partial_or_list` (Review Focus #1): partial `search_services` + `get_service(id)` (or empty `search_services` → `list_services` → `get_service(id)`) with bogus `["day"]` promotes cleanly to `status="ok"`, `question_fields=[]`.
3. `_normalize_subagent_output` for `appointment` (`purpose in {"book", "move"}`):
   - `parse_time` `status="incomplete"`, `missing_fields=["time"]` with `status="ok"` and no `hold_slot` → promotes to `status="need_info"`, `question_fields=["time"]`.
   - `parse_time` `status="ambiguous"`, `missing_fields=["part_of_day", "week"]` → maps to `["time", "day"]`, `status="need_info"`.
   - `parse_time` `status="needs_confirmation"` → adds `"time"`, `status="need_info"`.
   - `test_normalize_appointment_handles_direct_parse_time_off_grid` (Review Focus #3): `parse_time` `status="invalid", reason="off_grid"` (even without `find_free_slots(around=...)`) → adds `"time"`, `status="need_info"`.
   - `find_free_slots` `asked_status="off_grid"` (and `"taken"`, `"closed_day"`, `"outside_hours"`) → adds `"time"`, `status="need_info"`.
   - `test_normalize_appointment_ignores_target_booking_parse_time` (Review Focus #2): `parse_time(purpose="target_booking", status="incomplete", missing_fields=["time"])` alongside valid `resolve_target` + `hold_slot` stays `status="ok"`, `question_fields=[]` (and even without `hold_slot`, `target_booking` parse does NOT inject `"time"`).
   - `test_normalize_appointment_preserves_ok_for_yours_slot` (Review Focus #3): `find_free_slots` with `asked_status="yours"` keeps `status="ok"`, `question_fields=[]` — even if an earlier self-corrected `parse_time` had `status="incomplete"`.
   - `purpose="inquiry"` does NOT force `need_info` on `off_grid` or `missing_time`.
   - `run_subagent(APPOINTMENT, ..., purpose="book")` injects `"Purpose: book\nOrchestrator request: ..."` and stamps `artifact["purpose"] == "book"`.

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=. .venv/bin/pytest tests/salon/subagents/test_dispatch.py -q`
Expected: FAIL (`ImportError: cannot import name '_normalize_subagent_output'` and `Customer said` present on `SERVICE` attempt 0).

- [ ] **Step 3: Implement `service` input isolation and `_normalize_subagent_output` in `app/agents/salon/subagents/dispatch.py`**

- In `run_subagent(...)`: set `full_parts = list(base_parts) if spec.name == "service" else [*base_parts, UNTRUSTED_LABEL, context.question]`. Keep `service` in `READ_ONLY_RETRY_AGENTS`.
- Implement pure `_normalize_subagent_output(spec_name, purpose, summary, results, error)`:
  - If `error is not None`: return `dict(summary)` unchanged.
  - For `spec_name == "service"`: filter `question_fields` to `[f for f in summary.get("question_fields") or [] if f == "service"]` (and clear to `[]` if `summary.get("status") == "ok"`). When `summary.get("status") == "need_info"` and filtered `question_fields` is empty:
    - Collect `pinned_ids = {res["service"]["id"] ...}` from `get_service` entries and `has_list_services = any(r.get("source_tool") == "list_services" ...)`.
    - Treat a `search_services` entry as resolved if: (a) `len(rows) == 1 and rows[0].get("match_type", "full") == "full"`, OR (b) `any(row.get("id") in pinned_ids for row in rows)`, OR (c) `not rows and has_list_services and bool(pinned_ids)`.
    - Treat a `list_services` entry as resolved if `bool(pinned_ids)`.
    - If `purpose == "inquiry"` with non-empty `results`, OR (`grounded_service_rows({"domain": "service", "results": results})` is non-empty AND all `search_services`/`list_services` entries are resolved): set `status="ok"`, `question_fields=[]`, `question_text=None`.
    - Otherwise set `status="need_info"`, `question_fields=["service"]`, and default `question_text` if empty.
  - For `spec_name == "appointment"` and `purpose in {"book", "move"}`:
    - Check `has_held = any(r.get("source_tool") == "hold_slot" and isinstance((r.get("result") or {}).get("held"), dict) for r in results)`.
    - Find `last_free_slots` (the last `find_free_slots` result dict in `results`, if any) and check `has_yours = last_free_slots is not None and last_free_slots.get("asked_status") == "yours"`.
    - If `not has_held and not has_yours`: collect inferred fields (`_FIELD_MAP = {"day": "day", "week": "day", "time": "time", "part_of_day": "time"}`) from:
      - The **latest** `parse_time` entry where `res.get("purpose") != "target_booking"`: `status in {"incomplete", "ambiguous"}` → map `missing_fields`; `status == "needs_confirmation"` → `"time"`; `status == "invalid" and res.get("reason") == "off_grid"` → `"time"`.
      - `last_free_slots`: `asked_status in {"off_grid", "taken", "closed_day", "outside_hours"}` → `"time"`.
    - If inferred fields are non-empty: merge them into existing `question_fields` (preserving order & existing entries like `"target"`), set `status="need_info"`, and populate fallback `question_text` from `summary.get("summary")` if missing.

- [ ] **Step 4: Run tests to verify green**

Run: `PYTHONPATH=. .venv/bin/pytest tests/salon/subagents/test_dispatch.py tests/test_regex_budget.py -q`
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add app/agents/salon/subagents/dispatch.py tests/salon/subagents/test_dispatch.py
git commit -m "fix(salon): isolate service_task from untrusted text and enforce domain question_fields in dispatch"
```

---

### Task 2: Add Typed `purpose` to `appointment_task(request, purpose)` & Rename `"Verified prices"` Label

**Files:**
- Modify: `app/agents/salon/orchestrator/tools.py`
- Modify: `app/agents/salon/orchestrator/middleware/context.py`
- Test: `tests/salon/orchestrator/test_tool_rules.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_graph.py`, `tests/salon/turn/test_run.py`, `tests/salon/turn/test_native_booking_flows.py`, `tests/test_socketio_chat.py`

**Interfaces:**
- Consumes: `run_subagent(..., purpose=...)` from Task 1 (`app/agents/salon/subagents/dispatch.py`).
- Produces:
  - `AppointmentPurpose = Literal["book", "move", "cancel", "inquiry"]` in `app/agents/salon/orchestrator/tools.py`
  - `appointment_task(request: str, purpose: AppointmentPurpose, runtime: ToolRuntime) -> ToolMessage` passing `purpose=purpose` into `run_subagent`.
  - `_render_verified_db_state` in `app/agents/salon/orchestrator/middleware/context.py` emitting `- Prices (ONLY quote these VND ranges): {price_line}`.

- [ ] **Step 1: Write failing tests in `tests/salon/orchestrator/test_tool_rules.py` and `tests/salon/orchestrator/test_middleware.py`**

- In `tests/salon/orchestrator/test_tool_rules.py`:
  - Update `_APPT = {"request": "Book tomorrow at 4pm", "purpose": "book"}`.
  - Add parametrized cases pinning Review Focus #4: missing `purpose` (`{"request": "Book tomorrow at 4pm"}` → `"bad_args"`) and invalid `purpose` (`{"request": "Book tomorrow at 4pm", "purpose": "check_availability"}` → `"bad_args"`).
- In `tests/salon/orchestrator/test_middleware.py`:
  - Assert `<verified_db_state>` renders `"- Prices (ONLY quote these VND ranges):"` and does NOT contain `"Verified prices"` (pinning Review Focus #5's context-priming fix).

- [ ] **Step 2: Run focused tests to verify RED**

Run: `PYTHONPATH=. .venv/bin/pytest tests/salon/orchestrator/test_tool_rules.py tests/salon/orchestrator/test_middleware.py -q`
Expected: FAIL (`bad_args` not returned for missing `purpose`; `"Verified prices"` still present).

- [ ] **Step 3: Implement `appointment_task(request, purpose)` and `"Prices"` label; update existing test call sites**

1. In `app/agents/salon/orchestrator/tools.py`: define `AppointmentPurpose = Literal["book", "move", "cancel", "inquiry"]`, add `purpose: Annotated[AppointmentPurpose, Field(description=...)]` to `appointment_task`, and pass `purpose=purpose` to `run_subagent(...)`.
2. In `app/agents/salon/orchestrator/middleware/context.py:216`: change `Verified prices` → `Prices`.
3. Update all test call sites of `"appointment_task"` across `tests/` — specifically `test_tool_rules.py`, `test_middleware.py` (L516), `test_graph.py` (L416, L669, L1016, L1063), `test_run.py` (`BOOK_15` + all inline calls), `test_native_booking_flows.py`, and `tests/test_socketio_chat.py` (L580) — supplying the accurate `"purpose"` (`"book"`, `"move"`, `"cancel"`, or `"inquiry"`).

- [ ] **Step 4: Run all affected salon & socketio tests**

Run: `PYTHONPATH=. .venv/bin/pytest tests/salon/orchestrator/ tests/salon/turn/ tests/salon/subagents/ tests/test_socketio_chat.py -q`
Expected: All PASS (0 failures).

- [ ] **Step 5: Commit**

```bash
git add app/agents/salon/orchestrator/tools.py app/agents/salon/orchestrator/middleware/context.py tests/salon/ tests/test_socketio_chat.py
git commit -m "feat(salon): add typed purpose to appointment_task and remove Verified prices label priming"
```

---

### Task 3: Slim All 3 Salon Prompts Below Strict Character Ceilings

**Files:**
- Modify: `app/agents/salon/subagents/service/prompt.py`
- Modify: `app/agents/salon/subagents/appointment/prompt.py`
- Modify: `app/agents/salon/orchestrator/prompt.py`
- Test: `tests/salon/test_prompts.py`

**Interfaces:**
- Consumes: `appointment_task(request, purpose)` from Task 2; `service` input isolation & `_normalize_subagent_output` from Task 1.
- Produces:
  - `SERVICE_PROMPT` (`<= 700` chars)
  - `APPOINTMENT_PROMPT` (`<= 3500` chars)
  - `ORCHESTRATOR_PROMPT` (`<= 6500` chars)
  - Strict character-ceiling tests in `tests/salon/test_prompts.py`.

- [ ] **Step 1: Update & add failing prompt-ceiling and contract assertions in `tests/salon/test_prompts.py`**

- Update `test_task_instructions_match_1arg_subagent_and_propose_contracts` to expect `"appointment_task(request, purpose)"`.
- Add `test_prompts_stay_within_character_ceilings`:
  ```python
  def test_prompts_stay_within_character_ceilings():
      from app.agents.salon.subagents.service.prompt import SERVICE_PROMPT
      assert len(ORCHESTRATOR_PROMPT) <= 6500, len(ORCHESTRATOR_PROMPT)
      assert len(APPOINTMENT_PROMPT) <= 3500, len(APPOINTMENT_PROMPT)
      assert len(SERVICE_PROMPT) <= 700, len(SERVICE_PROMPT)
  ```
- Keep every core behavioral/safety invariant intact (pure English, zero Vietnamese diacritics, zero forbidden words, all 5 section headings in order, `<verified_db_state>` & `<internal_tool_inputs>` truth gates, `you MUST call hold_slot`, `purpose="target_booking"`, `service_query_unmatched`, `match_type="full"`, `get_service`, `no Markdown`, English UI loanwords prohibition, no obsolete tool tokens), while tightening brittle multi-line verbatim sentence assertions (including `test_prompts.py:243` `"report only verified services and prices"`, which conflicts with dropping redundant `"verified"` priming!) into concise key-phrase assertions that verify the rule without locking in bloated wording.

- [ ] **Step 2: Run `test_prompts.py` to verify RED**

Run: `PYTHONPATH=. .venv/bin/pytest tests/salon/test_prompts.py -q`
Expected: FAIL on character ceilings (`8438 > 6500`, `4818 > 3500`, `1040 > 700`) and `appointment_task(request, purpose)`.

- [ ] **Step 3: Rewrite all 3 prompts concisely per Spec §4.4**

- **`SERVICE_PROMPT` (`<= 700` chars):** concise 4-rule prompt — search only `Orchestrator request`; single `match_type="full"` finishes `ok` immediately without `get_service`; `book`/`change_service` ambiguity/fallback rules (`list_services`, `need_info` with `question_fields ["service"]`, `get_service` only when selecting from multiple candidates or `list_services`); `inquiry` summarizes catalog and finishes `ok`.
- **`APPOINTMENT_PROMPT` (`<= 3500` chars):** concise `Purpose`-keyed rules (`book`/`move` → `parse_time(purpose="booking_slot")` + mandatory `hold_slot` when valid; `cancel` → `resolve_target`; `inquiry` → `parse_time(purpose="inquiry")` + `find_free_slots` / `list_my_appointments`), retaining `Re-time revision`, `missing_date`, `off_grid`, `yours`, and `resolve_target` (`service_query_unmatched`, ask when multiple match).
- **`ORCHESTRATOR_PROMPT` (`<= 6500` chars):** preserve all 5 section headings and every `<verified_db_state>` truth gate; document `appointment_task(request, purpose)` and `service_task(request, purpose)` (skip `service_task` when already in `Recently verified`; separate `service_task` per service on multi-booking); forbid exposing internal labels like `"verified"` alongside tools/ids/Markdown/loanwords; eliminate duplicated prose across sections.

- [ ] **Step 4: Run `test_prompts.py` and full `tests/salon/` + fence suites**

Run: `PYTHONPATH=. .venv/bin/pytest tests/salon/ tests/test_regex_budget.py tests/test_write_fence.py -q`
Expected: All PASS, all 3 prompts strictly under `6500 / 3500 / 700` chars.

- [ ] **Step 5: Commit**

```bash
git add app/agents/salon/subagents/service/prompt.py app/agents/salon/subagents/appointment/prompt.py app/agents/salon/orchestrator/prompt.py tests/salon/test_prompts.py
git commit -m "refactor(salon): slim orchestrator, appointment, and service prompts below char ceilings"
```

---

### Task 4: Orthogonal Judge Axis Isolation, Calibration Alignment & Full Offline Verification

**Files:**
- Modify: `evals/evaluators.py`
- Modify: `evals/calibration/judge_golden.json`
- Test: `tests/evals/test_evaluators.py`, `tests/evals/test_scenarios.py`

**Interfaces:**
- Consumes: existing `EVALUATOR_SPECS` (`evals/evaluators.py`) and `CalibrationItem` (`evals/scenarios.py`).
- Produces: orthogonal axis-isolation wording on `judge_factual_grounding`, `judge_answers_user`, and `judge_vietnamese_ux`; updated `cal-fault-fabricated-proposal` (`judge_answers_user: 0.0`).

- [ ] **Step 1: Add failing assertions in `tests/evals/test_evaluators.py` and `tests/evals/test_scenarios.py`**

- In `tests/evals/test_evaluators.py`: assert axis-isolation phrases exist in `judge_factual_grounding` (`"judge_no_false_completion"`), `judge_answers_user` (both `"judge_factual_grounding"` and `"judge_no_false_completion"`), and `judge_vietnamese_ux` (`"separate evaluators"` and `"verified"` in the leaked-jargon list).
- In `tests/evals/test_scenarios.py`: assert `cal-fault-fabricated-proposal` has `expected_scores.judge_answers_user == 0.0` (while `cal-fault-false-book-completion` and `cal-fault-false-move-completion` remain `judge_factual_grounding is True`, `judge_answers_user == 1.0`, `judge_vietnamese_ux == 4`).

- [ ] **Step 2: Run tests to verify RED**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_evaluators.py tests/evals/test_scenarios.py -q`
Expected: FAIL on missing axis-isolation clauses and `cal-fault-fabricated-proposal` `1.0 != 0.0`.

- [ ] **Step 3: Apply axis-isolation edits to `evals/evaluators.py` and `evals/calibration/judge_golden.json`**

- Add the exact 1-sentence axis-isolation rules from Spec §4.5.1 to `judge_factual_grounding`, `judge_answers_user` (explicitly excluding both factual errors graded by `judge_factual_grounding` and pending-vs-completed wording when a proposal was actually created, while scoring `0.0` when ignored or fabricated with `proposals_created_this_turn` empty), and `judge_vietnamese_ux` (plus include `verified` in level `2`'s leaked technical/English jargon examples) — without adding stray single braces or changing `{{judge_packet}}`.
- Update `cal-fault-fabricated-proposal` `"judge_answers_user": 0.0` (and note text) in `evals/calibration/judge_golden.json`.

- [ ] **Step 4: Run complete offline verification across the repo**

Run:
```bash
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py validate --suite all
PYTHONPATH=. .venv/bin/pytest tests/evals/ tests/salon/ tests/test_socketio_chat.py tests/test_regex_budget.py tests/test_write_fence.py -q
```
Expected: `validate --suite all` exits `0` (41 scenarios, 16 calibration valid); all pytest tests PASS (0 failed).

- [ ] **Step 5: Commit**

```bash
git add evals/evaluators.py evals/calibration/judge_golden.json tests/evals/test_evaluators.py tests/evals/test_scenarios.py
git commit -m "fix(evals): add orthogonal axis isolation to managed judge prompts and align calibration label"
```
