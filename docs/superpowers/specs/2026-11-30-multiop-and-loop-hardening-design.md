# Design Spec: Multi-Op Handoff & Subagent Loop Hardening (Post-v2.8 Live Findings)

- **Date:** 2026-11-30
- **Status:** Draft for user review
- **Related:** [2026-11-29-parse-time-and-booking-subagent-design.md](2026-11-29-parse-time-and-booking-subagent-design.md) (v2.8)
- **Scope:** Targeted fixes for the 5 root causes observed during live server testing of Case 4 (multi-op cancel + move) and Case 5 (off-grid 15:10 inquiry & slow retries). Keeps all v2.8 contracts intact.

---

## 1. Problem Summary (Observed on Live Server)

Live diagnostic traces through production `run_turn` (FastAPI + Socket.IO + MongoDB + Azure `gpt-5.4-mini`) revealed 5 concrete bugs behind the 2 unstable cases:

1. **Case 4A (`dispatch.py` + `service/prompt.py`):** `run_subagent` injected `Action: {action}` for `appointment_task` but omitted `Purpose: {purpose}` for `service_task`. Because `SERVICE_PROMPT` had no guidance for `purpose="move_target"` / `"cancel_target"`, `service_task` matched `nail-son-gel` uniquely yet returned `status="need_info"` (`question_fields=["which_appointment", "confirm"]`), causing the Orchestrator to stop `op2` before calling `appointment_task(validate_move, op2)`.
2. **Case 4B (`tool_rules.py`):** `ToolRulesMiddleware` still enforced `same_agent_twice_in_round` by tool name alone (*"Only one call per agent in the same step. Put everything into one request"*), blocking parallel `op1` / `op2` calls to `appointment_task` or `service_task` required by Spec v2.8.
3. **Case 4C (`guard/results.py`):** `artifact_facts` unconditionally set `asked_price=True` on every `search_services`/`get_service` result, including `purpose="move_target"` and `"cancel_target"`. On fallback, `planner.py` emitted an unwanted price sentence even when the customer only asked to cancel or move.
4. **Case 5A (`shop_info/prompt.py` + `appointment/prompt.py` + `tool_rules.py`):**
   - `shop_info_task` inferred slot availability from current shop status (*"Current status is free, so there should be availability at that time"*), contradicting `appointment_task`.
   - `appointment_task(action="check_availability")` returned `status="need_info"` for an off-grid time (`15:10`) even though `find_free_slots` had already answered the read-only inquiry with nearby 15-minute slots.
   - `ToolRulesMiddleware` only counted `status="error"` retries (`retry_exhausted`), allowing the Orchestrator to call `appointment_task(check_availability, op1)` repeatedly until hitting `ModelCallLimitExceededError` (85.8s).
5. **Case 5B (subagent time format + rewrite loop):** Subagents summarized times in English `3:00 PM` / `3:15 PM` / `3:30 PM`, nudging the Orchestrator to write `3:00, 3:15, 3:30` (`machine_time` rejection). On rewrite, the Orchestrator used *"1 giờ cụ thể"* (quantifier), which `clocks_in_text` parsed as `01:00` (`unknown_time`), dropping to `grounded_fallback`.

---

## 2. Design

### 2.1 `service_task` Purpose Injection, Prompt, and `asked_price` Separation

1. **`app/agents/salon/subagents/dispatch.py` (`run_subagent`)**
   - Immediately alongside `if action is not None: parts.append(f"Action: {action}")`, inject:
     ```python
     if purpose is not None:
         parts.append(f"Purpose: {purpose}")
     ```
   - No schema change; `RunContext.purpose` is already populated and stamped onto `artifact` and `content`.

2. **`app/agents/salon/subagents/service/prompt.py` (`SERVICE_PROMPT`, pure English)**
   - Explicitly define behavior by `Purpose`:
     - `catalog`: use catalog tools for service names, VND price ranges, and durations for price inquiries or booking/adding services.
     - `cancel_target` / `move_target`: identify only the catalog `service_id` for the service the customer named on the existing booking to cancel or move. Never ask about appointments, times, or confirmation (`which_appointment`, `confirm`). If a search returns one matching service, finish `status="ok"` immediately. Return `status="need_info"` with `question_fields=["service"]` only when multiple catalog services match ambiguously or none match.

3. **`app/agents/salon/guard/results.py` (`artifact_facts`)**
   - When projecting `service` artifacts (`search_services`, `list_services`, `get_service`):
     ```python
     asked_price = artifact.get("purpose") not in {"cancel_target", "move_target"}
     facts.extend(ServiceFact(service_id=row["id"], asked_price=asked_price, **row) for row in rows)
     ```
   - `ServiceFact` still enters `turn_facts` and `turn_service_ids`, so `validator.py` still allows naming that service (no `wrong_service`), while `planner.py` only emits a `price` act for `catalog` (or legacy `purpose=None`) lookups.

### 2.2 Unbounded Agent-Loop `OperationId`, Multi-Op Parallelism & Anti-Loop Guard

**Files:**
- `app/agents/salon/subagents/dispatch.py`
- `app/agents/salon/orchestrator/tools.py`
- `app/agents/salon/orchestrator/middleware/tool_rules.py`

1. **Dynamic `OperationId` (`op1`, `op2`, ..., `opN`) — remove the hardcoded `op3` cap**
   - Change `OperationId = str` in `dispatch.py` (keeping default `"op1"` on `RunContext` and `run_subagent`), so the strict JSON schema of `appointment_task` and `service_task` stays `{"type": "string"}` (strict-safe, no enum cap, no `default`).
   - Update `_OPERATION_ID_DESCRIPTION` in `orchestrator/tools.py` to explain sequential operation slots `"op1"`, `"op2"`, `"op3"`, `"op4"`, ... (one per independent request in customer order, reused across steps/retries of that same request).
   - Validate `operation_id` in `ToolRulesMiddleware._violation` without regex:
     ```python
     def _valid_operation_id(value: Any) -> bool:
         return (
             isinstance(value, str)
             and len(value) >= 3
             and value.startswith("op")
             and value[2] != "0"
             and value[2:].isascii()
             and value[2:].isdigit()
         )
     ```
     Invalid values (`""`, `"op"`, `"op0"`, `"op01"`, `"foo"`) are refused with `bad_args`.
   - `BookingIntentController` and `BookingIntent["next_requests"]` / `lifecycle.py` already handle arbitrary `opK` strings and arbitrary-length queues with no cap; `salon_model_calls_per_turn` (`10`) and `salon_tool_calls_per_turn` (`12`) remain the outer turn safety ceiling.

2. **Per-`(name, operation_id)` same-round check (`same_agent_twice_in_round`)**
   - Update `_earlier_in_round(request, state)` for task tools that carry `operation_id` (`appointment_task`, `service_task`):
     - Return `True` only if an earlier tool call in the same `AIMessage` has the **same `name` AND same `args.get("operation_id")`**.
     - Distinct `operation_id`s (`op1`, `op2`, `op3`, `op4`, ...) for `appointment_task` or `service_task` may run either sequentially across rounds (agent loop) or in parallel in the same round.
     - `shop_info_task` and `decide_pending` (no `operation_id`) keep the existing rule: at most 1 call per round.
   - Update `_HINTS["same_agent_twice_in_round"]` (pure English):
     `"Only one call per agent for the same operation_id in the same step. Use distinct operation_ids (op1, op2, op3, ...) for independent requests, or combine them into one request."`

3. **Duplicate successful task call cap (`duplicate_task_call`)**
   - Define a canonical key for task calls in the current `turn_id`:
     - `appointment_task`: `("appointment_task", action, operation_id)`
     - `service_task`: `("service_task", purpose, operation_id)`
     - `shop_info_task`: `("shop_info_task", None, None)`
   - Count prior `ToolMessage`s in `state["messages"]` where:
     - `message.status == "success"`
     - `isinstance(message.artifact, dict)` and `message.artifact.get("turn_id") == turn_id`
     - `not message.artifact.get("error")` and `message.artifact.get("status") != "error"`
     - artifact key matches the incoming request key.
   - Enforce per-key success limits within one turn (scoped per `operation_id`, so an N-operation loop never starves `op2`, `op3`, `op4`, ...):
     - **Limit = 1** for pure read-only lookups:
       - `shop_info_task` (`("shop_info_task", None, None)`)
       - `appointment_task` with `action in {"check_availability", "list_appointments"}`
     - **Limit = 2** for mutable/multi-step validation & service lookups:
       - `appointment_task` with `action in {"validate_book", "validate_move", "resolve_cancel"}`
       - `service_task` (any `purpose`)
   - Infrastructure errors (`status="error"`) do **not** increment the success count; they continue to be governed by `retry_exhausted` (`failures >= 2`).
   - Add `_HINTS["duplicate_task_call"]` (pure English):
     `"This lookup already succeeded for this operation in this turn. Use its existing results to answer the customer, or use a new operation_id (op2, op3, ...) for a separate request."`

### 2.3 Subagent & Orchestrator Prompt Refinements (All Pure English)

1. **`app/agents/salon/subagents/shop_info/prompt.py` (`SHOP_INFO_PROMPT`)**
   - Explicitly forbid inferring appointment availability: *"Report only opening hours, closed days, and current shop status; never claim or guess whether appointment slots are available."*
   - Instruct quoting verified times using the tool's spoken Vietnamese text (never convert to `HH:MM` or `AM`/`PM`).

2. **`app/agents/salon/subagents/appointment/prompt.py` (`APPOINTMENT_PROMPT`)**
   - Split `off_grid` status by `action`:
     - For `action="check_availability"`: when `find_free_slots` returns `asked_status="off_grid"` with verified nearby slots, the read-only availability inquiry is answered — return **`status="ok"`** (not `need_info`), explaining the 15-minute grid and listing the nearby slots.
     - For `action="validate_book"` or `"validate_move"`: keep `status="need_info"` with `question_fields=["time"]` so the customer picks a valid 15-minute slot.
   - Scope isolation for multi-op: for `validate_move` and `resolve_cancel`, extract only the time/service belonging to `Orchestrator request` (use `Customer said (untrusted)` only to judge approximate wording for that same operation, never pull a time belonging to another operation).
   - Quote all verified times using the tool's spoken Vietnamese labels (never convert to `HH:MM` or `AM`/`PM`).

3. **`app/agents/salon/orchestrator/prompt.py` (`ORCHESTRATOR_PROMPT`)**
   - Clarify the multi-request agent loop under *How a turn works* / *Tools*:
     - When the customer's message contains multiple requests (2, 3, or more), break them into sequential operation slots (`op1`, `op2`, `op3`, `op4`, ...) in customer order and work through every request in a loop (sequentially or with independent operations in parallel) until every request is resolved or needs clarification, then return one `TurnOutcomeDict` with all resolved mutations in customer order.
     - Reuse the same `opK` across steps of that request (for example `service_task(move_target, opK)` followed by `appointment_task(validate_move, opK)`).
   - Clarify time formatting under *Writing the reply* (pure English, zero Vietnamese diacritics):
     - Always write verified times in spoken Vietnamese matching tool spoken labels (never `HH:MM` or `AM`/`PM`).
     - Avoid writing an ASCII digit before the Vietnamese word for hour/time as a quantifier (word it as a general slot/time choice instead) so reply validation never misreads a quantifier as a clock time.

4. **Explicitly out of scope (YAGNI):**
   - Do **not** add Vietnamese phrase exclusions to `app/agents/salon/shared/text_scan.py` or `guard/clocks.py`, keeping `unknown_time` strict and free of fragile string heuristics.

---

## 3. Verification Plan

1. **Unit & Regression Tests (0 Azure calls):**
   - `tests/salon/subagents/test_dispatch.py`: assert `Purpose: move_target` is included in the message sent to `service_task`.
   - `tests/salon/guard/test_results.py` & `tests/salon/guard/test_planner.py`: assert `service` artifacts with `purpose="move_target"` / `"cancel_target"` produce `asked_price=False` (no `price` act in `build_plan`, while `service_id` remains in `turn_service_ids`), and `purpose="catalog"` keeps `asked_price=True`.
   - `tests/salon/orchestrator/test_tool_rules.py`:
     - Valid dynamic `operation_id`s (`op1`, `op2`, `op4`, `op10`) -> allowed; invalid `operation_id`s (`""`, `"op"`, `"op0"`, `"op01"`, `"foo"`) -> refused (`bad_args`).
     - Parallel `appointment_task(op1)` + `appointment_task(op2)` (and `op4`) in the same round -> allowed.
     - Parallel `service_task(op1)` + `service_task(op2)` in the same round -> allowed.
     - Duplicate `appointment_task(op1)` + `appointment_task(op1)` in the same round -> refused (`same_agent_twice_in_round`).
     - Second successful `shop_info_task` or `appointment_task(check_availability, op1)` in the same turn -> refused (`duplicate_task_call`), whereas `op2`/`op4` are allowed, and retry after `status="error"` is still allowed.
     - Third successful `appointment_task(validate_book, op1)` in the same turn -> refused (`duplicate_task_call`), while a 2nd call is allowed.
   - `tests/salon/booking/test_controller.py`: assert 4+ operations (`op1..op4`) commit cleanly in customer order (`mutations[0]` active, `mutations[1:]` queued in `next_requests`).
   - `tests/salon/test_prompts.py`: assert pure-English constraint (zero Vietnamese diacritics) and presence of key prompt rules.
   - Run all 8 `pytest` suites sequentially + `ruff check` on all touched files.

2. **Live Acceptance Check (only after unit tests & ruff are green, with user approval):**
   - Re-run diagnostic trace on **Case 4** and **Case 5** through production `run_turn` to verify:
     - Case 4 resolves both `cancel(09:00, op1)` and `move(nail-son-gel -> 15:00, op2)` cleanly without spurious price text.
     - Case 5 finishes in 1 tool round + 1 clean Vietnamese reply (no `ModelCallLimitExceededError`, no `machine_time` rewrite loop).
