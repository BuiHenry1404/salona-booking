# Design Spec: Multi-Op Agent Loop & Subagent Loop Hardening (Post-v2.8 Live Findings)

- **Date:** 2026-11-30 (v1.3 — closed Pass 2 adversarial review findings)
- **Status:** Ready for user review
- **Related:** [2026-11-29-parse-time-and-booking-subagent-design.md](2026-11-29-parse-time-and-booking-subagent-design.md) (v2.8)
- **Scope:** Targeted fixes for the 5 root causes observed during live server testing of Case 4 (multi-op cancel + move) and Case 5 (off-grid 15:10 inquiry & slow retries), plus full support for an unbounded `op1..opN` agent loop (Model A) and the 4 P1 / 5 P2 edge cases surfaced by adversarial code review.

---

## 1. Problem Summary (Observed on Live Server & Code Audit)

1. **Case 4A (`dispatch.py` + `service/prompt.py`):** `run_subagent` injected `Action: {action}` for `appointment_task` but omitted `Purpose: {purpose}` for `service_task`. Because `SERVICE_PROMPT` had no guidance for `purpose="move_target"` / `"cancel_target"`, `service_task` matched `nail-son-gel` uniquely yet returned `status="need_info"` (`question_fields=["which_appointment", "confirm"]`), stopping `op2`.
2. **Case 4B (`tool_rules.py`):** `same_agent_twice_in_round` blocked parallel `op1`/`op2` calls to `appointment_task` or `service_task`, and `OperationId` was hardcoded to `Literal["op1", "op2", "op3"]`.
3. **Case 4C (`guard/results.py`):** `artifact_facts` unconditionally set `asked_price=True` on every `search_services`/`get_service` result, causing `planner.py` / `grounded_fallback` to emit an unwanted price sentence on `cancel_target`/`move_target` turns.
4. **Case 5A (`shop_info/prompt.py` + `appointment/prompt.py` + `tool_rules.py`):**
   - `shop_info_task` inferred slot availability from current shop status, contradicting `appointment_task`.
   - `appointment_task(action="check_availability")` returned `status="need_info"` on an off-grid time (`15:10`) despite already answering with nearby 15-minute slots.
   - `ToolRulesMiddleware` only counted `status="error"` retries, allowing repeated successful calls until hitting `ModelCallLimitExceededError` (85.8s).
5. **Case 5B (time formatting):** Subagents emitted English `3:00 PM` / `3:15 PM` / `3:30 PM`, nudging the Orchestrator into `machine_time` rejections and awkward rewrites.
6. **Multi-op grounding & `ReplyGuard` gaps (from adversarial spec review):**
   - `controller.py` tainted `validate_book`/`validate_move` turn-wide by `action` + `day` alone, letting an incomplete/approximate `op2` wipe out a valid `op1` hold on the same day.
   - `SERVICE_PROMPT` and `APPOINTMENT_PROMPT` lacked universal `Orchestrator request` scope isolation against unrelated operations mentioned in `Customer said (untrusted)`.
   - `validator.py` rejected naming the cancelled appointment's own service inside a `cancel` proposal clause (`Proposal.service_ids == []`), and coordinating queued `next_requests` onto the proposal clause with "and" triggered `ungrounded_booking_claim`.

---

## 2. Design

### 2.1 `service_task` Purpose Injection, Prompt, and `asked_price` Separation

1. **`app/agents/salon/subagents/dispatch.py` (`run_subagent`)**
   - Immediately alongside `if action is not None: parts.append(f"Action: {action}")`, inject:
     ```python
     if purpose is not None:
         parts.append(f"Purpose: {purpose}")
     ```
   - `RunContext.purpose` is already populated and stamped onto `artifact` and `content`.

2. **`app/agents/salon/subagents/service/prompt.py` (`SERVICE_PROMPT`, pure English)**
   - **Preserve** the exact existing assertions in `tests/salon/test_prompts.py:180-183` (`"A search that returns exactly one service (matched by its name or by an alias) identifies it: finish ok."` and `"Several services fit and the customer's words do not pick one: finish need_info with question_fields [\"service\"], naming the candidate services"`).
   - Add **scope isolation** across all purposes: look up **only** the service(s) named in `Orchestrator request`; ignore unrelated services mentioned in `Customer said (untrusted)` that belong to other operations. If `Orchestrator request` asks for multiple services for one operation, search all of them in this single call before finishing.
   - Define behavior by `Purpose`:
     - `catalog`: use catalog tools for service names, VND price ranges, and durations for price inquiries or booking/adding services.
     - `cancel_target` / `move_target`: identify only the catalog `service_id` for the service named in `Orchestrator request` to filter an existing booking. Never ask about appointments, times, or confirmation (`which_appointment`, `confirm`). When one service matches, finish `status="ok"` immediately; return `status="need_info"` with `question_fields=["service"]` only when multiple services match ambiguously or none match.

3. **`app/agents/salon/guard/results.py` (`artifact_facts`)**
   - When projecting `service` artifacts (`search_services`, `list_services`, `get_service`):
     ```python
     asked_price = artifact.get("purpose") not in {"cancel_target", "move_target"}
     facts.extend(ServiceFact(service_id=row["id"], asked_price=asked_price, **row) for row in rows)
     ```
   - `ServiceFact` still enters `turn_facts` and `turn_service_ids` (no `wrong_service`), while `planner.py` only emits a `price` act when `any(fact.asked_price for fact in own)` (so `catalog` + `move_target` on the same service still reports price, whereas `move_target`/`cancel_target` alone does not).

---

### 2.2 Unbounded Agent-Loop `OperationId`, Multi-Op Parallelism & Anti-Loop Guard

**Files:**
- `app/agents/salon/subagents/dispatch.py`
- `app/agents/salon/orchestrator/tools.py`
- `app/agents/salon/orchestrator/middleware/tool_rules.py`

1. **Dynamic `OperationId` (`op1`, `op2`, ..., `opN`) — remove the hardcoded `op3` cap**
   - Change `OperationId = str` in `dispatch.py` (keeping default `"op1"` on `RunContext` and `run_subagent`), so the strict JSON schema of `appointment_task` and `service_task` stays `{"type": "string"}` (`required == properties`, no `default`, no enum cap).
   - Update `_OPERATION_ID_DESCRIPTION` in `orchestrator/tools.py` to specify sequential operation slots `"op1"`, `"op2"`, `"op3"`, `"op4"`, ... (one per independent request in customer order, reused across steps/retries of that same request).
   - Validate `operation_id` in `ToolRulesMiddleware._violation` **only when `name in {"appointment_task", "service_task"}`** (after `_bad_args(request)` passes `schema.model_validate(args, strict=True)`), without regex:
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
     Invalid values (`""`, `"op"`, `"op0"`, `"op01"`, `"foo"`) are refused with `bad_args`. Update `_HINTS["bad_args"]` to include `"Use op1, op2, op3, ... for operation_id."` so the model can self-correct immediately.
   - Outer turn ceilings (`salon_model_calls_per_turn = 10`, `salon_tool_calls_per_turn = 12`, `orch_orchestrate_timeout_seconds = 110`) remain intact (practical capacity ~4–5 independent operations when batched in parallel rounds).

2. **Per-`(name, operation_id)` same-round check (`same_agent_twice_in_round`)**
   - Update `_earlier_in_round(request, state)`:
     - When `name in {"appointment_task", "service_task"}`: return `True` only if an earlier tool call in the same `AIMessage` has the **same `name` AND same `operation_id`** (guarding `isinstance(call.get("args"), dict)`).
     - Distinct `operation_id`s (`op1`, `op2`, `op3`, `op4`, ...) may run in parallel in the same round or sequentially across rounds.
     - Tools without `operation_id` (`shop_info_task`, `decide_pending`, `remember_address`) keep the existing 1-per-round rule.
   - Update `_HINTS["same_agent_twice_in_round"]` (pure English):
     `"Only one call per agent for the same operation_id in the same step. Use distinct operation_ids (op1, op2, op3, ...) for independent requests, or combine them into one request."`

3. **Duplicate successful task call cap (`duplicate_task_call`)**
   - Canonical request key (for `name in _TASK_AGENTS`):
     - `appointment_task`: `("appointment_task", args.get("action"), args.get("operation_id"))`
     - `service_task`: `("service_task", args.get("purpose"), args.get("operation_id"))`
     - `shop_info_task`: `("shop_info_task", None, None)`
   - Canonical artifact key (explicitly normalizing `shop_info_task` so `run_subagent`'s default `operation_id="op1"` never causes a key mismatch):
     - Only count prior `ToolMessage`s with `message.status == "success"`, `isinstance(message.artifact, dict)`, `message.artifact.get("turn_id") == turn_id`, `not message.artifact.get("error")`, `message.artifact.get("status") != "error"`, and `message.name == f"{message.artifact.get('domain')}_task"` (parity with `results.py:164`).
     - Map `shop_info_task` -> `("shop_info_task", None, None)`; `appointment_task` -> `("appointment_task", artifact.get("action"), artifact.get("operation_id"))`; `service_task` -> `("service_task", artifact.get("purpose"), artifact.get("operation_id"))`.
   - Per-key success limits within one turn:
     - **Limit = 1** for pure read-only lookups:
       - `shop_info_task`
       - `appointment_task` with `action in {"check_availability", "list_appointments"}`
     - **Limit = 1 after the latest matching `service_task(purpose="cancel_target", op_id)`** for `appointment_task(action="resolve_cancel", op_id)`:
       - Prevents wasted 2nd `resolve_cancel` retries on Case 2 (`need_info` mismatch), while still permitting a 2nd `resolve_cancel(opK)` if `service_task(cancel_target, opK)` succeeded *after* the 1st call.
     - **Limit = 2** for `appointment_task` with `action in {"validate_book", "validate_move"}` and `service_task` (any `purpose`).
   - Infrastructure errors (`status == "error"`) do **not** increment the success count; they remain governed by `retry_exhausted` (`failures >= 2`).
   - Add `_HINTS["duplicate_task_call"]` (pure English — neutral, **never** suggests creating a new `operation_id`, so it works for `shop_info_task` and cannot invite `op1 -> op2` loop evasion):
     `"This agent was already called for this operation in this turn. Use its existing results to respond or ask the customer for missing details."`

---

### 2.3 Multi-Op Grounding & `ReplyGuard` Safety

1. **Scoped booking taint + unheld-mutation accounting in `app/agents/salon/booking/controller.py` (`_TurnFacts` & `commit`)**
   - Replace coarse `action`-only booking taint with three complementary guards that block every single-op and cross-op sneak-around while allowing legitimate mixed same-day multi-op batches:
     1. **Same-op taint for all three `_TAINT_STATUSES` (`needs_confirmation`, `incomplete`, `ambiguous`):**
        - Record `(action, op_id, day)` when `parse_time` returned a valid `date`, or `(action, op_id)` when `date` is missing/empty.
        - In Pass 3, drop any `hold_slot` on `(action, op_id)` whose local day matches `(action, op_id, day)` (or any day if `(action, op_id)` is date-less tainted). This blocks same-op nearby-slot sneak-arounds (e.g., `op1` approximate `16:00` -> `op1` holding `16:15`) while preserving `tests/salon/booking/test_controller.py:155-164` (`NEW_DAY != HELD`).
     2. **Turn-wide `needs_confirmation` slot taint:**
        - Extract `taint_time` only when `data.get("time")` is a valid non-empty `HH:MM` string (5 chars, `":"` at index 2, valid hour/minute); otherwise treat as `None`.
        - Record `(action, day, taint_time)` when both `day` and `taint_time` are present, `(action, day)` when `taint_time is None`, or `action` when `day is None`.
        - In Pass 3, extract `held_local = to_local(datetime.fromisoformat(held_iso))` (`held_day = held_local.date().isoformat()`, `held_hhmm = held_local.strftime("%H:%M")`, never raw ISO slicing or UTC) and drop the `hold_slot` if `(action, held_day, held_hhmm)` matches a tainted slot, `(action, held_day)` matches a time-less day taint, or `action` has a date-less taint.
     3. **Unheld-mutation accounting in `commit`:**
        - Track distinct tainted `op_id`s per `(action, day)` (`tainted_ops_on_day`) and date-less tainted `op_id`s per `action` (`tainted_ops_no_day`).
        - After processing `mutations` in `commit`:
          - For each `(kind, day)` (mapping `book -> validate_book`, `move -> validate_move`) where at least one committed request in `mutations` has `held` on `day`, require `count(unheld requests in mutations on (kind, day)) >= len(tainted_ops_on_day[(action, day)])` (where unheld on `day` means `request["held"] is None and (request["day"] or {}).get("iso") == day`).
          - For each `kind` where `tainted_ops_no_day[action]` is non-empty and at least one committed request of `kind` has `held is not None`, require `count(unheld requests of kind in mutations) >= len(tainted_ops_no_day[action])`.
          - If violated, reject the batch with `invalid_booking_evidence`.
        - **Verification against adversarial cases:**
          - `op1` approximate `16:00` -> `op2` sneaking `hold_slot(16:15)` (omitting `op1`): `0 unheld < 1 tainted_op` -> **REJECTED**.
          - `op1` incomplete/ambiguous (`day`, no time) -> `op2` inventing `hold_slot(15:00)` (omitting `op1`): `0 unheld < 1 tainted_op` -> **REJECTED**.
          - `op1` approximate `16:00` -> `op2` cheating `hold_slot(16:00)` (even if `op1` is also included unheld): blocked by turn-wide `(action, day, "16:00")` -> **REJECTED** (`test_controller.py:603-641`).
          - Legitimate mixed same-day multi-op (*"đặt 10h sáng mai và đặt tầm 4h chiều mai"*): `op1` holds `10:00` (`held`), `op2` saves `day` with `held=None` (`1 unheld >= 1 tainted_op`, `10:00 != 16:00`, `op1 != op2`) -> **COMMITTED**.

2. **Cancel-proposal service grounding in `app/agents/salon/guard/results.py`, `validator.py`, and `reply_guard.py`**
   - Scope: applies to **pending/proposal turns** (Turn T when the cancel proposal is created, and Turn T+1 status-inquiry turns while the cancel proposal is still pending). Approval turns of `cancel` remain unchanged (the appointment is already cancelled in DB and `PendingOutcome.service_ids` stays `[]`).
   - Add a shared pure helper `cancel_proposal_service_ids(snapshot: TurnSnapshot, *, at: Moment, target_id: str | None = None) -> list[str]` in `app/agents/salon/guard/results.py`:
     1. If `target_id` is provided, look up `appt.id == target_id` in `snapshot.upcoming` and return `list(appt.service_ids)`.
     2. Otherwise compute `target_instant = instant_of(at)`; if `target_instant is not None`, find all `appt` in `snapshot.upcoming` with `instant_of(appt.at) == target_instant`; if `len(matches) == 1`, return `list(matches[0].service_ids)`.
     3. Otherwise return `[]`.
   - Call `cancel_proposal_service_ids` in **both**:
     - `results.py::_turn_service_ids`: for any `ProposalFact(proposal_kind="cancel", service_ids=[])` and `snapshot.pending` (`kind == "cancel"`, `service_ids == []`, passing `target_id=snapshot.pending.target_id`). Because no `ServiceFact` is added, the resolved `ServiceItem` has `identified=False, asked_price=False`, so `planner.py:239` emits no `price` act and `planner.py:223` preserves `services=[]` on `cancel` proposal acts, while `results.services` and `results.turn_service_ids` stay populated on both Turn T and Turn T+1 (preventing `wrong_service`).
     - `validator.py::_unsupported_claim` (lines 498–505): when a `ProposalFact` or `snapshot.pending` has `proposal_kind == "cancel"` and empty `service_ids`, derive allowed `service_ids` via `cancel_proposal_service_ids` (passing `target_id=pending.target_id` for `snapshot.pending`). Naming the cancelled appointment's own verified service passes; naming any other service still fails `ungrounded_booking_claim`.
   - Update `reply_guard.py:40-42` `HINTS["ungrounded_booking_claim"]`:
     `"Use the verified decision. If the proposal is pending, present the verified details and time as proposed and ask the customer to confirm on the card. Put any additional queued requests in a separate sentence as next steps after confirmation. Only a matching approval completes the booking."`

---

### 2.4 Subagent & Orchestrator Prompt Refinements (All Pure English)

All edits strictly preserve existing assertions in `tests/salon/test_prompts.py` (zero Vietnamese diacritics, zero forbidden address words `{"con", "cô", "chú", "bác"}`, exact required substrings, single `- ... remember_address` bullet).

1. **`app/agents/salon/subagents/shop_info/prompt.py` (`SHOP_INFO_PROMPT`)**
   - Keep existing `parse_time` with `purpose="inquiry"` / `is_open_at` / untrusted-data lines.
   - Add: *"Report only opening hours, closed days, and current shop status; never claim or guess whether appointment slots are available. Quote verified times using the tool's spoken Vietnamese text (never HH:MM or AM/PM)."*

2. **`app/agents/salon/subagents/appointment/prompt.py` (`APPOINTMENT_PROMPT`)**
   - Scope isolation across **all** actions (`validate_book`, `check_availability`, `validate_move`, `resolve_cancel`): act only on the date, time, and service specified in `Orchestrator request`; read `Customer said (untrusted)` only to judge approximate wording for that same operation, never pulling times or services belonging to other operations.
   - Split `off_grid` status by `action` (updating both the `invalid` bullet and the `find_free_slots` `asked_status=off_grid` rule, reinforcing `purpose="inquiry"` for `check_availability`, and preserving the exact substring `"offer the verified nearby slots returned by the tool"` asserted by `tests/salon/test_prompts.py:141`):
     - For `action="check_availability"`: when `find_free_slots` returns `asked_status="off_grid"` with verified nearby slots, the read-only inquiry is answered — finish **`status="ok"`** (not `need_info`), explaining the 15-minute grid and continuing to `"offer the verified nearby slots returned by the tool"`.
     - For `action in {"validate_book", "validate_move"}`: keep `status="need_info"` with `question_fields=["time"]`.
   - Quote all verified times using the tool's spoken Vietnamese text (never convert to `HH:MM` or `AM`/`PM`).

3. **`app/agents/salon/orchestrator/prompt.py` (`ORCHESTRATOR_PROMPT`)**
   - Update `operation_id` & multi-request agent-loop instructions (replacing the old `op2 or op3` limit at lines 81–83):
     - Assign sequential operation IDs `"op1"`, `"op2"`, `"op3"`, `"op4"`, ... in customer order (one per independent request, reusing the same `opK` across steps of that request).
     - Batch independent operations (distinct `opK`s) **in parallel in the same round** so multi-op turns finish within turn limits; use subsequent rounds only for within-`opK` dependencies (e.g., `service_task(move_target, opK)` then `appointment_task(validate_move, opK)`).
     - For a single booking with multiple services, request all services of that booking in one `service_task(purpose="catalog", operation_id=opK, ...)` call.
     - Same-turn dependent slot rule: if a later operation wants a slot currently occupied by an earlier unapproved cancel/move in the same turn, propose the earlier operation first and explain that you will check/arrange the freed slot right after they confirm.
     - Queued follow-up wording: when creating a pending proposal while additional requests are queued, invite confirmation for Proposal #1 in its own sentence and state queued follow-up requests in a separate sentence as next steps after confirmation (never coordinate a queued request onto the proposal clause).
   - Clarify time formatting under *Writing the reply* (pure English):
     - Always write verified times in spoken Vietnamese matching tool spoken labels (never `HH:MM` or `AM`/`PM`), and avoid writing an ASCII digit before the Vietnamese word for hour/time as a quantifier.

4. **Explicitly out of scope (YAGNI):**
   - Do **not** add Vietnamese phrase exclusions to `app/agents/salon/shared/text_scan.py` or `guard/clocks.py`.

---

## 3. Verification Plan

1. **Unit & Regression Tests (0 Azure calls):**
   - `tests/salon/subagents/test_dispatch.py`: assert `Purpose: move_target` is injected for `service_task`.
   - `tests/salon/guard/test_results.py` & `tests/salon/guard/test_planner.py`: assert `purpose="move_target"`/`"cancel_target"` sets `asked_price=False` (no `price` act in `build_plan`, while `service_id` stays in `turn_service_ids`), and `catalog` + `move_target` on the same service keeps `asked_price=True`.
   - `tests/salon/guard/test_validator.py`: assert a `cancel` proposal clause naming the cancelled appointment's own verified service passes (on both Turn T and Turn T+1 without `resolve_target` / `TimeFact`), while naming a *different* service still fails `ungrounded_booking_claim`, and multi-op separate-sentence reply (`cancel` proposal + queued `move` next step) passes cleanly.
   - `tests/salon/orchestrator/test_tool_rules.py`:
     - Dynamic `operation_id`s (`op1`, `op2`, `op4`, `op10`) allowed; invalid values (`""`, `"op"`, `"op0"`, `"op01"`, `"foo"`) refused with `bad_args` (only on `appointment_task`/`service_task`).
     - Parallel `appointment_task(op1)` + `appointment_task(op2)` (+ `op4`) and parallel `service_task(op1)` + `service_task(op2)` allowed; duplicate `(name, op1)` in same round refused (`same_agent_twice_in_round`).
     - `duplicate_task_call`: 2nd successful `shop_info_task` (despite `artifact["operation_id"] == "op1"`) or `check_availability(op1)` refused, while `check_availability(op2)` and infra-error retries remain allowed; `resolve_cancel(op1)` refused on 2nd call unless `service_task(cancel_target, op1)` succeeded in between; 3rd `validate_book(op1)` refused while 2nd is allowed.
   - `tests/salon/booking/test_controller.py`:
     - Mixed same-day multi-op (`op1` valid `10:00` + `op2` approximate `16:00` or incomplete `op2`) commits `op1` and queues `op2` with `asks=["time"]` without dropping `op1`'s hold.
     - Adversarial sneak-around blocked: (a) same-op `op1` approximate `16:00` -> `op1` holding nearby `16:15` REJECTED; (b) cross-op `op1` approximate `16:00` -> `op2` holding nearby `16:15` (dropping `op1`) REJECTED; (c) cross-op `op1` incomplete/ambiguous -> `op2` holding `15:00` (dropping `op1`) REJECTED; (d) existing `op1` approximate `16:00` -> `op2` cheating `hold_slot(16:00)` still REJECTED.
     - 4-op batch (`op1..op4`) commits cleanly in customer order (`mutations[0]` active, `mutations[1:]` in `next_requests`).
   - `tests/salon/test_prompts.py`: all pure-English, forbidden-word, and required-substring invariants stay green.
   - Full 8-suite sequential `pytest` regression + `ruff check` on all touched files.

2. **Live Acceptance Check (only after unit tests & ruff pass, with user approval):**
   - Re-run diagnostic trace on **Case 4** and **Case 5** through production `run_turn` to confirm:
     - Case 4 commits `cancel(09:00)` + queues `move(nail-son-gel -> 15:00)` in 1 turn with clean Vietnamese reply (no spurious price text, no `ungrounded_booking_claim`).
     - Case 5 finishes in 1 tool round + 1 clean Vietnamese reply (no `ModelCallLimitExceededError`, no `machine_time` rewrite loop).
