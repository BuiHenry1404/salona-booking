# Design Spec: Direct `propose_*` Tools & Truth-Only Guards (1 Orchestrator + 3 Read-Only Subagents)

- **Date:** 2026-12-04 (v1.14 — **FROZEN** after code review, five review rounds, an external review, an architectural design review, eight live mockup runs, and replacing custom `ReplyGuardMiddleware` with a standard LangGraph `verify_reply` node; changes listed in §6–§19)
- **Status:** **FROZEN — Ready for implementation** (all owner decisions recorded: §1.3 buttons-only card, §3.1 flexible read-only subagents with `reasoning_effort="low"` + Orchestrator `reasoning_effort="medium"`, §3.2.8 queue fate and re-time revision lifetime, §3.3.4 zero Vietnamese NLP text scanning and zero custom `ReplyGuardMiddleware` — standard LangGraph `verify_reply` node with pure non-NLP checks + `scan_money` + Conditional LLM Truth Verifier)
- **Supersedes:** `docs/superpowers/specs/2026-11-30-multiop-and-loop-hardening-design.md` (which added process-level call-counting and taint formulas)
- **Builds on:** [2026-11-29-parse-time-and-booking-subagent-design.md](2026-11-29-parse-time-and-booking-subagent-design.md) (retaining pure-Python `parse_time` 1A, `SLOT_MINUTES=15`, `<context>` injection, and zero Vietnamese string-chopping)
- **Mockup runs & reviews:**
  - v1.4: [../2026-11-30-spec-v14-mockup-run-report.md](../2026-11-30-spec-v14-mockup-run-report.md) (10 scenarios / 12 turns → folded into v1.5 §10).
  - v1.6: [../2026-11-30-spec-v16-mockup-run-report.md](../2026-11-30-spec-v16-mockup-run-report.md) (14 scenarios / 17 typed turns, guard rewrites 12→2, fallback 36.4%→5.9% → folded into v1.7 §12).
  - v1.7: [../2026-11-30-spec-v17-mockup-run-report.md](../2026-11-30-spec-v17-mockup-run-report.md) (32/32 Part A PASS; 13/14 live PASS incl. Case 1, 4, 5, 6, 7, 8, 10, 14a → review fixes folded into v1.8 §13).
  - v1.8: [../2026-12-01-spec-v18-mockup-run-report.md](../2026-12-01-spec-v18-mockup-run-report.md) (31/31 Part A PASS; 8 target live cases: 5/8 full card/queue match + 1/8 flipped order, \$0.09150 → findings folded into v1.9 §14).
  - v1.9: [../2026-12-01-spec-v19-mockup-run-report.md](../2026-12-01-spec-v19-mockup-run-report.md) (32/32 Part A PASS; 8 target live cases: 6/8 full card/queue match incl. Case 13 Option B cancel-first, 0/10 fallback, 0 guard rewrites, \$0.08739 → 2 prompt fixes folded into v1.10 §15).
  - Alternative evaluation (rejected): [../2026-12-02-draft-based-tools-design-review.md](../2026-12-02-draft-based-tools-design-review.md) & [../2026-12-02-clean-react-appointment-agent-mockup-report.md](../2026-12-02-clean-react-appointment-agent-mockup-report.md) (hard-locked read tools + single `customer_quote` regressed to 3/8, 20% fallback; exposed `service_task` 1-hit `need_info` edge case).
  - **v1.10 / v1.11 live verification (NLP Guard baseline):** [../2026-12-02-spec-v110-low-medium-reasoning-mockup-report.md](../2026-12-02-spec-v110-low-medium-reasoning-mockup-report.md) (**33/33 Part A PASS; 8/8 [100%] full exact card/queue match, 0/10 [0.0%] fallback, 4 rewrites, 76 calls, \$0.12353** with `reasoning_effort="low"` on subagents and `"medium"` on Orchestrator, 0 read-tool handcuffs → frozen as v1.11 §16).
  - **v1.12 Option B live verification (Zero NLP Scan + `aafter_agent` LLM Verifier):** [../2026-12-02-spec-v112-option-b-mockup-report.md](../2026-12-02-spec-v112-option-b-mockup-report.md) (**23/23 Part A PASS; 7/8 live cards/queue [Case 8 single-trial LLM variance on `hold_slot` `"yours"`], 0/10 [0.0%] fallback, 1 guard rewrite, 87 calls [76 Orch+Sub + 11 Verifier], \$0.13085 [Verifier \$0.00781 / avg 1.78s]; 10/10 direct Truth Verifier calibration** → refinements folded into v1.13 §18).

---

## 1. Guiding Principle

Separate all system rules strictly into two categories:

1. **Truth & Safety Guards (KEEP):**
   - Subagents are strictly read-only; no tool ever writes to `appointments` directly (Write Fence preserved: only `booking/lifecycle.py` creates proposals and `orchestrator/decide.py` approves them).
   - Never fabricate DB facts: every `propose_*` call verifies services, target ownership/status, slot availability, 15-minute grid, shop hours, and exact (non-approximate) `parse_time(status="valid")` times against MongoDB + current-turn tool results right at call time.
   - Never claim a booking/move/cancel succeeded before an approved DB decision, never claim a confirmation card exists without a pending proposal, never claim an unavailable slot is free, and never invent VND prices (`unknown_price`) — enforced via a **standard LangGraph `verify_reply` node** on `SalonGraph` (§3.3.4: pure non-NLP checks + `scan_money` + Conditional LLM Truth Verifier, with **zero Vietnamese NLP text scanning** and **zero custom `ReplyGuardMiddleware`**).
   - Outer infrastructure safety ceilings remain intact (`ModelCallLimitMiddleware`, `DomainToolCallLimitMiddleware`, timeouts, rate limits).

2. **Process Micromanagement, Custom Guard Middleware & Brittle Vietnamese NLP Scans (REMOVE / LOOSEN):**
   - Remove `operation_id` (`op1..op3`), `appointment_task.action`, and `service_task.purpose`.
   - Remove `same_agent_twice_in_round`, any per-call success counting (`duplicate_task_call`), and `"MUST ... FIRST"` ordering mandates in prompts.
   - Remove `TurnOutcomeDict` / `BookingMutationDict` / `TurnCommitMiddleware` / 3-pass `_TurnFacts` taint accounting — Orchestrator calls `propose_*` directly in its agent loop, sees immediate truth outcomes, and returns a plain Vietnamese reply.
   - Remove custom **`ReplyGuardMiddleware`** (`orchestrator/middleware/reply_guard.py`) and the legacy `guard/` machinery (**`guard/validator.py`, `guard/planner.py`, `guard/clocks.py`, `guard/results.py`** — ~1,670 lines of custom Vietnamese NLP text scanners, rule-based reply planner, and clock/clause parsers). Keep only a slim `guard/templates.py` (~100 lines: `button_reply`, `BUTTON_STALE_REPLY`, `GENERIC_FALLBACK`, `card_fallback_reply`) and `shared/artifacts.py` (~65 lines).
   - Remove the typed-decision path (`decide_pending` tool, `veto`, `_other_time`, `protected_moments`, `must_decide_pending`, prompt rules on status inquiries / restating the proposal time): while a card is pending the customer cannot type (§3.4), so no typed turn ever has to decide a card.

3. **Pending Card = Buttons Only (product decision, 2026-11-30):**
   - While a non-expired proposal card is pending, the customer cannot type. The only actions are the card's buttons: approve, change time ("Chọn giờ khác", book/move only), or reject.
   - When the card expires, typing is allowed again.

---

## 2. Architecture Overview

```
Customer message
   │
   ▼
Orchestrator (plain-text agent loop, NO structured TurnOutcomeDict)
   ├── Read-only Subagents (may be called in parallel or sequentially, 0 op_id):
   │     ├── service_task(request)        — catalog prices, durations, service lookup
   │     ├── shop_info_task(request)      — hours, closed days, current status, is_open_at
   │     └── appointment_task(request)    — parse_time, find_free_slots, hold_slot,
   │                                        resolve_target(iso?, day?, service_id?, service_query?),
   │                                        list_my_appointments
   ├── Proposal Assembly Tools (truth-checked immediately against DB + current turn):
   │     ├── propose_book(start_at, service_ids)
   │     ├── propose_move(target_id, start_at, service_ids)
   │     └── propose_cancel(target_id)
   │         └─► lifecycle.submit_proposal(...) [serialized by per-turn asyncio.Lock]
   │               • 1st valid propose_* in turn → creates pending Proposal #1 (Card #1)
   │               • 2nd+ valid propose_* in turn → appends to Proposal #1's recovery.next_requests
   │               • Slot taken ONLY by an appointment this turn is cancelling → queued (depends on that cancel)
   │               • Invalid fact / other taken slot → immediate structured error
   ├── Control Tools:
   │     └── remember_address(address)          (decide_pending removed — §3.4)
   └── Final Vietnamese AIMessage
         ▼
   SalonGraph `verify_reply` node (`orchestrator/verify.py`: pure non-NLP checks + `scan_money` + Conditional LLM Truth Verifier)
         ├── retry (error & `verify_retries == 0`) ──► strip draft, append `VERIFY_HINT_MARK` ──► back to Orchestrator (max 1 retry)
         └── done (pass | code-fallback | 2nd failure → `card_fallback_reply`)
               ▼
   SalonGraph `prepare_approval` → project state from the live pending proposal → `approval_gate` (Card #1, one at a time — Option ①)
         ▼
   Composer locked while Card is pending (§3.4) — buttons only
         ▼
   Customer approves / changes time / rejects Card #1 (button → decide_and_advance)
         → lifecycle.py re-validates next_requests[0] against fresh DB → Card #2 ...
```

---

## 3. Component Design

### 3.1 Simplified Subagent Interface (`orchestrator/tools.py` & `subagents/`)

1. **Back to 1-arg read-only subagent tools (strict-safe JSON schema, no defaults):**
   - `service_task(request: str)` — drop `purpose` and `operation_id`.
   - `appointment_task(request: str)` — drop `action` and `operation_id`.
   - `shop_info_task(request: str)` — unchanged.
   - In `subagents/dispatch.py`: remove `AppointmentAction`, `ServicePurpose`, `OperationId`, and their fields from `RunContext`, `run_subagent`, `artifact`, and `content`. Keep `<context>` rendering (`render_context(..., audience=spec.name)`), `hold_slot` `slot_unavailable` availability preservation, and `ToolMessage.status = "error"` strictly on infra errors.
   - **Subagent design principle & reasoning effort (owner decision, 2026-12-02):** subagents are strictly read-only data specialists (they return verified data and never perform writes/actions), and remain **free to choose and call their read tools flexibly** (no rigid per-tool procedural handcuffs or Vietnamese string-chopping on read tools; truth enforcement stays at the write gate `propose_*` and `verify_reply`). Enable **`reasoning_effort="low"`** on all subagent models in `subagents/dispatch.py:145` (`build_chat_model(tags=[spec.name], streaming=False, max_retries=0, reasoning_effort="low")`), while keeping **`reasoning_effort="medium"`** on the Orchestrator (`orchestrator/agent.py:29`). Verified live on all 8 target scenarios: `8/8` exact card/queue match, `0/10` fallback, `76` calls vs `88` in v1.9.
   - **Remove the `ctx.action` gates inside the appointment tools** (`subagents/appointment/tools.py:173` in `resolve_target`, `:216` in `hold_slot`). Without `action` they would always return `target_not_requested` / `explicit_hold_required`. Both tools are read-only checks, so they are always callable; the truth gate is `propose_*`.
   - **Slot blocked by the customer's own appointment (mockup Case 8):** the real `hold_slot` already returns the blocking appointment — `_check_day` adds `yours: {id, at}` (`appointment/tools.py:132-133`) and `hold_slot` passes the whole `availability` through (`:226-227`); the mockup's simplified tool dropped it. Three real fixes:
     - `hold_slot` payload when `asked_status == "yours"` (v1.13 hardening from v1.12 Case 8 variance): alongside `availability` (`yours: {id, at}`), include explicit `"blocked_by_own_appointment": True` and a concise `"note"` (*"Slot is currently occupied by your own appointment (availability.yours). If the customer is cancelling or moving that blocking appointment in this same turn, still call propose_book/propose_move alongside propose_cancel/propose_move so the dependent request queues automatically."*). In v1.12 Case 8, `gpt-5.4-mini` saw generic `"error": "slot_unavailable"` + nearby slots and stochastically offered alternatives instead of calling `propose_move` alongside `propose_cancel`; making the self-blocking signal explicit stabilizes dependent queuing.
     - `APPOINTMENT_PROMPT`: when the asked slot is blocked only by one of the customer's own appointments, finish **`ok`** (not `need_info`) and name that appointment (`availability.yours.id`, time, services). Mockup Case 8 finished `need_info`, the Orchestrator read it as "stop and ask", and the cancel request was dropped.
     - `appointment_task` tool results ground (§3.2.2–3) whatever the subagent's summary status is; the "ambiguous multi-hit `need_info` results never ground" rule applies to `service_task` only (§3.2.4).
   - **Re-time target reaches `appointment_task`:** while a re-time revision exists (§3.2.8), `run_subagent` adds it to the appointment subagent's message (`kind`, spoken `day`, `target_id`, `service_ids`, like today's "Active booking context"), and `APPOINTMENT_PROMPT` gains two rules: (a) *ONLY when an explicit `target_id` is given in `Re-time revision (active)` (NEVER merely because a booking appears in `<context>` Upcoming or chat history — v1.9 mockup Case 4): call `parse_time(purpose="booking_slot")` for the new time and `hold_slot(..., replaces_appointment_id=<target>)`, and do not call `resolve_target`; for every normal cancel or move request without `Re-time revision (active)`, ALWAYS call `resolve_target` first so `target_id` is verified*, and (b) *when `Re-time revision` is active and the verbatim customer message names only a time without a day, leave `date_kind="none"` so `parse_time` uses `known_day` (the revision's day); never set `date_kind="today"` unless the customer's own words say today* (v1.6 mockup Case 10: Orchestrator guessed *"4 pm today"* and moved to Sunday instead of Monday).
   - **`known_day` for `parse_time`** (`orchestrator/tools.py:104-110` → `ctx.known_day`, used at `time_tool.py:160-165`): today it comes from the collecting intent's `day`. Without that intent three common follow-ups lose the day: *"Chọn giờ khác"* → *"4 giờ chiều"*; a `slot_taken` refusal offering *"3 rưỡi hoặc 4 giờ"* → *"4 giờ đi"*; *"mai chị làm gel"* → bot asks the time → *"3 giờ chiều"*.
     - New source, in order: the re-time revision's `day` (§3.2.8) if one exists; otherwise the single date found in `recent_artifacts` among `parse_time` results with `purpose ∈ {"booking_slot", "inquiry"}` (including `incomplete` results that carry a `date`) — never dates of `target_booking` parses (*"hủy lịch thứ sáu"* must not make a later *"đặt thêm gel 3h"* land on Friday) and never dates from refused `propose_*` calls (those can be computed by the model — mockup Case 9a sent `2026-11-30T00:00:00` with no `parse_time` at all). Several dates → no `known_day` (the subagent asks).
     - Prompt: whenever the customer names a day or a time, call `appointment_task` in that turn, even if another piece is still missing — that is how the day enters the window.
     - `parse_time` still reads the time from the customer's words only; `known_day` only fills the missing day, as today.

2. **`resolve_target` gains `service_query` and `selected_day` (`app/agents/salon/subagents/appointment/tools.py`):**
   - Signature: `resolve_target(selected_iso: str | None = None, selected_day: str | None = None, selected_service_id: str | None = None, service_query: str | None = None)` (subagent tool — keeps `= None` defaults like its existing optional parameters).
   - Normalise first: `service_query = service_query.strip() or None` — `ServiceCatalogService.search("")` matches every service.
   - Precedence between `selected_iso` and `selected_day`: if `selected_iso` is provided, filter by `selected_iso` and ignore `selected_day`; when `selected_iso` is `None` and `selected_day` (`YYYY-MM-DD`, taken from `parse_time(purpose="target_booking").date`) is provided, filter `upcoming` appointments whose local date equals `selected_day` (AND `service_query` / `selected_service_id` if provided). Covers *"Hủy lịch thứ sáu giúp chị"* (day only, no clock time, no service — v1.6 mockup Case 14a).
   - With no filter at all and exactly one upcoming `booked` appointment, return it as `target` (so *"hủy lịch của em"* resolves in one call). `list_my_appointments` never grounds a `target_id` by itself (§3.2.3).
   - When `service_query` is provided (and `selected_service_id` is None):
     - Calls `ServiceCatalogService(db).search(service_query)` directly inside Python.
     - If 0 services match → returns `target=None, candidates=[], applied_filters=[..., "service_query"], service_matches=[], all_upcoming=[...]` (never silently picks `unique`).
     - If ≥1 services match → first intersect the matches with the service_ids of the customer's upcoming `booked` appointments (AND `selected_iso` / `selected_day` if provided). If exactly one upcoming appointment remains, that is the `target` — even when the catalog search matched several services (e.g. "sơn gel" matches "Sơn gel tay" and "Sơn gel chân" but the customer has only one gel appointment).
     - If several appointments remain → `target=None`, `candidates=[...those appointments]`, `service_matches=[{"id", "name"}...]`, `all_upcoming=[...]`.
     - If none remain → `target=None, candidates=[]`, `service_matches=[...]`, `all_upcoming=[...]`.
   - Enables the Orchestrator to resolve *"lịch sơn gel của khách"*, *"lịch thứ sáu"*, or *"lịch sơn gel lúc 4 giờ chiều mai"* in **one** `appointment_task` call without needing a 2-hop `service_task` call, and eliminates spurious `asked_price=True` leaks on cancel/move turns.
   - `APPOINTMENT_PROMPT` rules (v1.6–v1.9 mockup Case 1, 4, 8, 9a, 9b, 13, 14b):
     - *For EVERY normal cancel or move request (no `Re-time revision (active)`), ALWAYS call `resolve_target` — even if only one matching appointment appears in `<context>` Upcoming — because `propose_move` / `propose_cancel` requires a verified `resolve_target` result (v1.9 Case 4). Pass `selected_iso` to `resolve_target` ONLY when the customer states the existing booking's current time—NEVER pass the new destination time (`booking_slot`) of a move into `resolve_target`; when the customer names only a day for an existing booking, pass `selected_day=date` from `parse_time(purpose="target_booking")`.*
     - *Read `Customer said (untrusted)` ONLY to judge approximate wording (around/about) for the specific time in `Orchestrator request`; NEVER borrow a time, day, or service from a DIFFERENT clause (another booking/move/cancel request or a separate price/info question) in `Customer said`. Pass `service_query` to `resolve_target` ONLY when `Orchestrator request` itself names a service (v1.8 Case 4, 13).*
     - *Always call `parse_time` when a day is mentioned (even if the hour is missing) so `date` enters `recent_artifacts` for `known_day`. Conversely, whenever `parse_time` returns `status="valid"` (because `known_day` filled the date from an earlier turn), trust that resolved date and call `hold_slot`—never ask the customer for `day` again (v1.7 mockup Case 9b).*
     - *When `parse_time` returns `status="incomplete"` with `reason="missing_date"` (`date=None`), STOP immediately and finish `status="need_info"` with `question_fields=["day"]` — NEVER default to today's date from `<context>` and NEVER call `find_free_slots` or `hold_slot` for an unstated day (v1.9 mockup Case 14b). (When `reason="missing_time"` and `date` IS present, calling `find_free_slots(day=date)` to offer free slots for that day remains allowed.)*

3. **Targeted Truth Fixes in Subagent Prompts (all pure English, zero Vietnamese diacritics):**
   - `shop_info/prompt.py`: forbid inferring appointment slot availability from shop status (*"Report only opening hours, closed days, and current shop status; never claim or guess whether appointment slots are available."*). Quote verified times using the tool's spoken Vietnamese text.
   - `appointment/prompt.py`:
     - Simplify by removing all `Action:` / `operation_id` / `service_task` 2-hop instructions; keep `parse_time` `purpose` (`booking_slot` / `inquiry` / `target_booking`), `resolve_target` (passing `service_query` when the customer names a service on an existing booking), `hold_slot`, and `find_free_slots`.
     - For availability inquiries (`purpose="inquiry"`) where `find_free_slots` returns `asked_status="off_grid"` with verified nearby slots, finish **`status="ok"`** (preserving `"offer the verified nearby slots returned by the tool"` for `test_prompts.py`), while keeping `status="need_info"` when attempting to book/move onto an off-grid or approximate slot.
     - Quote verified times using the tool's spoken Vietnamese text.
   - `service/prompt.py`: keep clean catalog/price/duration lookup instructions (preserving exact substrings checked by `test_prompts.py:180-183`).

---

### 3.2 Direct `propose_*` Tools on Orchestrator (`orchestrator/tools.py` + `booking/lifecycle.py`)

All three tools are strict-safe (`required == properties`, no defaults) and route every MongoDB proposal write through `app/agents/salon/booking/lifecycle.py` so the write fence keeps its meaning. `tests/test_write_fence.py` gains exactly one entry: `append_next_request` in `WRITE_METHODS` and `("app/agents/salon/booking/lifecycle.py", "self.proposals.repo", "append_next_request")` in `ALLOWED` (see §3.2.7).

#### Tool Schemas
1. `propose_book(start_at: str, service_ids: list[str])`
   - `start_at` **must** be the exact ISO 8601 datetime with timezone offset copied verbatim from `parse_time.iso`, `hold_slot.held.iso`, or `<context>` Recently verified (never spoken Vietnamese — state this directly in the tool's parameter description and in `ORCHESTRATOR_PROMPT`, contrasting it with specialist `request`).
   - Creates (or queues) a booking proposal. `service_ids` may be `[]` when the customer did not specify a service (`service_wanted = bool(service_ids)`).
   - No `note` parameter: `QueuedBookingRequest` has no note field and `create_from_intent` writes `note=None`, so a note would be silently dropped — and it would be LLM-written text stored on the appointment.
2. `propose_move(target_id: str, start_at: str, service_ids: list[str])`
   - `start_at` **must** be the exact ISO 8601 datetime with timezone offset (same as `propose_book`).
   - Creates (or queues) a reschedule proposal for existing appointment `target_id` to `start_at`. `service_ids=[]` keeps the existing appointment's services; a non-empty list replaces them. (No `None` — one way to say "keep".)
3. `propose_cancel(target_id: str)`
   - Creates (or queues) a cancellation proposal for existing appointment `target_id`.

#### Per-Call Truth Checks (executed inside `lifecycle.submit_proposal(...)` under a per-turn `asyncio.Lock`)
- **Lock scope:** one `asyncio.Lock` per `(user_id, thread_id, turn_id)` — in practice created with the turn's tools (the graph is built per turn in `_build_turn`). Inside the lock, read `by_commit_turn(turn_id)` first to find this turn's Proposal #1.
- **Invariant: the first `await` in every `propose_*` call is the cancel-first gate (below), the second is the lock; no I/O before either.** `create_agent` runs parallel tool calls as separate tasks; any other `await` first lets calls enter in a different order than the model emitted them.

0. **Deterministic identity (replay-safe):**
   - `intent_id = sha256(turn_id | kind | target_id | utc(start_at) | sorted(service_ids))[:24]`. A re-executed tool call (crash / checkpoint replay) produces the same `intent_id`, so the same `assembly_key`, so `create_from_intent` returns the existing proposal via its `DuplicateKeyError → by_assembly_key` branch (`services/proposal.py:133-139`) instead of failing.
   - If the same `intent_id` is already Proposal #1 or already in its `next_requests`, return the original `"proposed"` / `"queued"` result again (idempotent) — never `duplicate_target` / `duplicate_slot` for a replay of the same call.
   - The `DuplicateKeyError → by_assembly_key` branch returns the proposal **whatever its status**. If it is no longer `pending` (e.g. replay after the 10-minute expiry), the tool returns `{"error": "proposal_closed", "status": <status>}`, never `"proposed"`. Likewise a `$push` that matches nothing must tell "already queued (replay)" apart from "Card #1 no longer pending": re-read the proposal, return `"queued"` only if it is still `pending` and contains the `intent_id`, otherwise `proposal_closed`. Never report `"queued"` for a write that modified 0 documents without that check.
1. **Defensive: no pending proposal from a prior turn:**
   - Cannot happen in normal flow (typing is locked while a card is pending — §3.4). If `outstanding()` still returns a non-expired proposal whose `recovery.commit_turn_id != turn_id`, refuse with `{"error": "pending_proposal_exists"}` and log it as an invariant breach.
2. **Recent-turn time grounding (prevents proposing approximate/unconfirmed/hallucinated times):**
   - For `propose_book` and `propose_move`: verify `start_at` (matched by UTC instant) was returned by a `parse_time` result with `status == "valid"` in `recent_artifacts` (this turn + the previous 2 customer turns — same window as §3.3.4). **No `purpose` condition:** the purpose is a label the LLM picks; it rarely blocked anything and in mockup Case 10 it blocked an exact time the customer typed. A `hold_slot` result alone is **not** enough (it only checks availability). Availability, grid and opening hours are re-checked by the live DB check anyway.
   - **No `customer_clocks` NLP scan (v1.12 decision):** do **not** run `shared/text_scan.py::scan_times` on customer messages to gate `propose_*`. Code inspection proved `scan_times` misses valid Vietnamese expressions (*"3h15p"*, *"3pm"*, *"3 giờ kém 15"*, *"3 giờ 5 phút"*), causing false `unverified_time` refusals that push the LLM off-track. Time grounding relies on `parse_time(status="valid")`, the `needs_confirmation` rejection, `ToolRules` rejecting ISO timestamps in `request`, the live DB check, and the customer's mandatory button approval on the confirmation card (which displays DB-verified time).
   - A `start_at` that is not a full ISO datetime with an offset (mockup Case 9a sent `2026-11-30T00:00:00`; v1.6 mockup Case 4/7/8 sent spoken Vietnamese `"Thứ Hai 30/11, 3 giờ chiều"`) is refused with `{"error": "unverified_time", "hint": "start_at must be the exact ISO 8601 datetime with timezone offset copied from parse_time.iso or hold_slot.held.iso (not spoken text). Retry propose_* with that ISO string."}`, never raised as a tool exception (`_utc_key` / `_parse_aware_iso` raise on naive datetimes, `controller.py:51-60, 75`).
   - Reject if the **latest** `parse_time` for that local `(date, HH:MM)` in the window returned `status="needs_confirmation"` (blocks sneaking around *"tầm 4 giờ"*).
   - The real safeguards are therefore: `status == "valid"`, the `needs_confirmation` rejection, `ToolRules` ISO-in-request check, the live DB check, and the confirmation card.
   - If not verified, refuse with `{"error": "unverified_time", "hint": "Validate the exact slot with appointment_task before proposing."}`.
   - Why recent turns and not only this turn: the model never sees earlier turns' ToolMessages (`context.py:62` keeps only each old turn's customer message and final reply). A two-turn booking (*"đặt sơn gel mai 3h"* → bot asks something → *"ừ đặt đi"*) would otherwise force a full re-lookup or invite invented ids. The live DB check (check 6 below) still re-validates slot, service and target at call time.
   - **`<context>` gets a "Recently verified" block** (rendered by `ContextMiddleware` from the same `recent_artifacts`): verified services from `search_services` (never full-catalog `list_services` dumps — v1.6 mockup Case 9a/9b), exact bookable/inquiry times (`iso`, spoken), and resolved targets (`appointment_id`, spoken time, services). Together with the re-time revision (§3.2.8) it replaces the old "Booking state" block (`context.py:119`) as the place ids/ISO cross turns. Labelled as data, like the other context lines.
3. **Target grounding (prevents cancelling/moving a mismatched booking as in Case 2 & Case 3):**
   - For `propose_cancel` and `propose_move`: verify `target_id` exists in MongoDB, belongs to `user`, has `status == "booked"`, and is in the future.
   - Additionally, verify a `resolve_target` result returned `target == target_id`: if **this turn** called `resolve_target`, only this turn's results count; earlier turns' results (`recent_artifacts`) count only when this turn made no `resolve_target` call. Otherwise turn 1's unfiltered target X (the customer's only appointment, 10:00) would still ground `propose_cancel(X)` in turn 2 after *"hủy lịch 9h"* returned `target=None` — reopening Case 2/3. One rule per call. **The re-time revision's `target_id` is always grounded for the whole turn**, independent of any `resolve_target` call in that turn (mockup Case 10's `resolve_target(16:00)` returned `None` and must not un-ground the target the card already had). If not grounded, refuse with `{"error": "unverified_target", "hint": "Resolve the exact appointment with appointment_task before proposing."}`.
   - For `propose_move`, also reject if `_utc_key(start_at) == _utc_key(target.start_at)` (`{"error": "same_time"}`).
4. **Service grounding:**
   - Every ID in `service_ids` must exist **and be `active`** in the catalog (`unknown_service` otherwise).
   - Every ID must also be grounded: returned by a verified service result in `recent_artifacts`, or be a service of the target appointment (`snapshot.upcoming`), or of the revision being re-timed (§3.2.8). Otherwise `{"error": "unverified_service"}` — the model may not guess ids.
   - **Service grounding by factual uniqueness (v1.11 refinement):** `get_service` or a `search_services` result that returns **exactly one** active service (`len(services) == 1`) always grounds that `service_id`, regardless of the subagent's `SubagentResult.status` (prevents a mislabelled `status="need_info"` on an unambiguous 1-hit lookup from blocking `propose_book`, observed in 2026-12-02 Case 9b). Conversely, ids from a `need_info` `service_task` call whose `search_services` returned **2+ candidates** (ambiguous, e.g. both "Sơn gel tay" and "Sơn gel chân") — or from `list_services` — never ground. The subagent artifact therefore still carries the subagent's `status` (add it next to `results` in `dispatch.py:308-317`), evaluated per call (parallel calls have no order).
   - The card shows the services, not only the time: `approval_payload` `summary` (`graph.py:49`) adds the service names, so the customer approves what they can see. `approval_payload` is sync and only has ids (`graph.py:39-49`): `prepare_approval` (async) looks up the names — for a move that keeps services (`service_ids=None`) from the target appointment — and passes them in.
5. **Same-turn collision checks (against Proposal #1 and any queued items already created in this turn):**
   - Reject if `target_id` is already targeted by an earlier `propose_cancel` or `propose_move` in this turn (`{"error": "duplicate_target"}`).
   - Reject if `booking_slot_keys(start_at)` (`app/core/slots.py:55`) overlaps the slot keys of an earlier `propose_book` / `propose_move` in this turn or of a request in the queue seeded from the re-time revision (`{"error": "duplicate_slot"}`) — every booking occupies a fixed 60-minute frame, so 15:00 and 15:30 collide even though the start times differ.
6. **Live MongoDB `ProposalValidator` check:**
   - Build a `QueuedBookingRequest` candidate and run `ProposalValidator(db).validate(user, candidate, asked_at=asked_at)`.
   - If `status == "invalid"`:
     - Today the validator returns only `invalid_fields: ["held"]` (`proposal_validator.py:70-74`), not why. Add `held_reason ∈ {"slot_taken", "closed_day", "outside_hours", "off_grid", "past_time"}` (`closed_day` as `appointment/tools.py:97-98` already distinguishes) (computed from the same data it already reads), and use `invalid_fields` for `target_id` / `service_ids`.
     - Return `{"error": held_reason or the first invalid field, "details": checked}` directly to the Orchestrator.
     - If `slot_taken`, include the validator's `nearest` (spoken Vietnamese) so the Orchestrator can offer real options without another tool round, and carry `nearest` on the `propose_*` refusal artifact so `card_fallback_reply` (`guard/templates.py`) can offer those real alternatives if the turn falls back.
     - **Refusals are not tool errors:** every `propose_*` result — success or refusal — is a `ToolMessage` with `status="success"`; a refusal's artifact is `{"domain": "proposal", "status": "refused", "reason": ..., "nearest": [...]}` with **no `error` key**, so `current_artifacts` (`shared/artifacts.py`) preserves `nearest` and refusal reasons for `card_fallback_reply` and the LLM Truth Verifier's `unavailable_slots`.
   - **Dependent slot exception (queue, don't refuse):** if the only invalid field is `held` and the slot becomes free when the appointments targeted by this turn's earlier `propose_cancel` **and `propose_move`** calls (Proposal #1 or already queued) are ignored, the request is **queued** behind them instead of refused. Covers "hủy A, dời B vào giờ của A" and "dời A 3h→4h, dời B sang 3h". Implementation: `ProposalValidator.validate(..., ignore_appointment_ids=[...cancel/move targets this turn])` (extend the existing single `ignore_appointment_id` passed to `find_free_slots`). The tool returns `{"status": "queued", "depends_on": "<proposal id or queued intent_id>", ...}`.
     - Why: when Card #1 is approved by button, the `decision` node replies with a code template (`graph.py:149`) and the Orchestrator does not run. A refused move that the reply promised to "do after you confirm" would never happen.
     - Promotion already re-validates against fresh DB (`lifecycle.py:136`): cancel approved → slot free → Card #2. Cancel rejected → slot still taken → `apply_invalidations`, no card. In that second case the button reply MUST say the queued move could not be arranged and give the validator's `nearest` alternatives (extend `button_reply` / the promotion patch so the failure reaches the reply).
     - Keep the customer's requested time (`held.spoken`) in the promotion-failure result **before** `apply_invalidations` clears `held`, so the reply can name it.
     - The same failure sentence must also come out of the two recovery paths that rebuild a button reply from the ledger: the `elif record` branch of the `decision` node (`graph.py:127-132`) and `_checkpoint_answer` (`run.py:333-338`). The decision is written in the approval transaction (`decide.py:297`) before promotion runs (`decide.py:372`), so the promotion outcome is a **second write** onto the ledger record; on replay the stored outcome is the source of truth (never recomputed against a changed DB). `_checkpoint_answer` runs `reconcile` before building `button_reply`, so a crash between the decision and its reply does not lose the promotion-failure sentence.
   - **Same-round order — cancels first:** when one `AIMessage` contains both `propose_cancel` and `propose_book` / `propose_move` calls, the book/move calls wait until every `propose_cancel` of **that `AIMessage`** has finished (gate keyed by the AIMessage's set of tool-call ids, not per turn — an Event set in round 2 must not release round 3). Then "hủy A, dời B vào giờ của A" queues correctly whatever order the model emitted the calls in. The prompt also says: call `propose_cancel` as soon as the appointment to cancel is resolved.
     - The gate lives in `ToolRulesMiddleware.awrap_tool_call` and is released in a `try/finally` around the **whole** call, including calls refused by `_refuse` without running the handler (`tool_rules.py:123-137`: `bad_args`, `rewrite_tool_forbidden`) — otherwise a refused cancel would leave the book/move waiting until the 110 s turn timeout.
     - Defensive `asyncio.wait_for` on the gate (a few seconds); on timeout the book/move proceeds and the ordinary checks apply.
     - Replay is unaffected: graph, tools and gates are rebuilt on every run.
   - **Cross-round hint:** if the slot is taken by one of the customer's own appointments that no `propose_cancel` / `propose_move` has targeted yet, refuse with `{"error": "blocked_by_own_appointment", "appointment_id": ..., "hint": "Propose the cancel or move of that appointment first, then call this again."}`. If that appointment's own pending move in this turn targets this request's appointment's slot (a swap A↔B), refuse with a final `{"error": "swap_not_supported"}` instead, so the model does not bounce between the two until the tool ceiling.
7. **Proposal #1 vs Queued Proposal #2+ (Option ① — One Card at a Time, Parallel-Safe):**
   - **Why plain `ToolMessage` (no parallel `Command` write to `booking_intent`):** In LangGraph `ToolNode`, two parallel tool calls returning `Command(update={"booking_intent": ...})` on a non-reducer state key raise `InvalidUpdateError`. Instead, `propose_*` persists durably to MongoDB under the per-turn `asyncio.Lock` and returns a plain `ToolMessage` (with structured `artifact`); `prepare_approval` syncs graph state once from the live MongoDB proposal (see "State sync" below).
   - **No proposal created in this turn yet:**
     - Call `self.proposals.create_from_intent(user, thread_id=thread_id, intent=candidate, validated=checked, recovery=...)` with `recovery = {"request": {**candidate, "next_requests": inherited_queue}, "commit_turn_id": turn_id, "previous_digest": _digest(<booking_intent in state after turn_entry / start_turn>)}` — `previous_digest` is required because `replay_turn` compares it (`lifecycle.py:217`); mark `holder.mark_stale()`, and return `ToolMessage(content=json.dumps({"status": "proposed", "proposal_id": str(proposal.id), "kind": kind, "when": spoken, "services": service_names, "inherited_queue": inherited_summary}), artifact={"turn_id": turn_id, "domain": "proposal", "status": "proposed", "proposal_id": str(proposal.id), "kind": kind, "at": moment, "service_ids": service_ids, "target_id": target_id})`. Each entry in `inherited_summary` is `{"kind": q["kind"], "when": (q.get("held") or q.get("previous_at") or {}).get("spoken"), "services": <names resolved from q["service_ids"] via catalog, or target appointment's services when empty>}` — built from `QueuedBookingRequest`'s real fields (`held.spoken` / `previous_at.spoken` + catalog lookup, since `QueuedBookingRequest` has no `when` or `services` keys), so the reply names inherited queued requests accurately (v1.6 mockup Case 10).
   - **Proposal #1 already exists from this turn:**
     - Append `candidate` to Proposal #1's `recovery.request.next_requests` in MongoDB via a new `ProposalRepository.append_next_request(user_id, proposal_id, queued_request, thread_id=thread_id)` helper (atomic `$push` gated on `status == "pending"`, `recovery.commit_turn_id == turn_id`, and `recovery.request.next_requests.intent_id != candidate.intent_id` so a replay never queues twice). Add the call to `tests/test_write_fence.py` (`WRITE_METHODS` + `ALLOWED`, from `booking/lifecycle.py` only).
     - Return `ToolMessage(content=json.dumps({"status": "queued", "position": len(next_requests) + 1, "after_proposal_id": str(existing.id), "kind": kind, "when": spoken, "services": service_names}), artifact={"turn_id": turn_id, "domain": "proposal", "status": "queued", "after_proposal_id": str(existing.id), "kind": kind, "at": moment, "service_ids": service_ids, "target_id": target_id})`.
   - **State sync — one owner: `prepare_approval`, projected from the live proposal.** Before building the card payload, `prepare_approval` reads the live `pending` proposal (`outstanding()` + `ProposalService.get` for expiry) and projects graph state from it: `booking_intent = acknowledge(_stored_request(live), live)` (queue included), `booking_commit_result = {"status": "committed", "proposal_id": live.id}`, and `booking_committed_turn_id = turn_id` when `live.recovery.commit_turn_id == turn_id` (so a re-run of `replay_turn` for the same turn returns early instead of comparing digests). It does **not** require the proposal to belong to the current `turn_id` and does not compare digests, so a card created by an interrupted earlier turn is still adopted. `verify_reply` does **not** sync booking state. (`replay_turn` in `turn_entry` keeps its current job: replaying a decision ledger after a crash.)
     - Why one owner: the error paths (model/tool-call limit, timeout, budget) never reach `verify_reply`, but they do reach `prepare_approval` (`run.py` `_fallback` → `prepare_only`), so a card created mid-turn is always synced and shown.
   - **A turn that has written a proposal must not be cancelled.** Today two paths cancel a running turn with `CancelledError`, which skips `except Exception` (`run.py:369`) and therefore `_fallback`: a new customer message superseding the turn (`run.py:570`) and the last socket subscriber leaving (`run.py:724`). Before this spec the proposal was written at the very end of the turn, so the window was tiny; now it is written mid-loop, seconds before the final reply.
     - Entering any `propose_*` call marks the running turn `protected` **synchronously, before its first `await`** (`_Running.protected`, via a callback or contextvar on `SalonContext` — builder's choice). Marking after the write leaves a gap: a cancel arriving during `await insert_one` lands after Mongo committed but before the flag is set. A protected turn is awaited, not cancelled, by a superseding message and by subscriber loss — the existing `protected` semantics (`run.py:566-571`, `:723`).
     - The superseding message then sees the pending card and is refused by the composer lock (§3.4.2), with the card re-published.
     - `_open_gate` (`run.py:472`) builds a gate for **any** pending proposal without one, not only when `assembly_key is None`, so reopening the chat always shows the card.
   - **Promotion on approval/rejection (unchanged):** `_Lifecycle.advance()` (`lifecycle.py:165-173`) reads `current.recovery.request["next_requests"]`, re-validates `next_requests[0]` against fresh MongoDB, and creates Card #2 when the customer approves or rejects Card #1.
   - **Promotion skips invalid heads:** if `next_requests[0]` fails re-validation, report it (promotion-failure sentence above) and try the next queued request, until one becomes a card or the queue is empty. Today the invalid head becomes a collecting intent with the rest of the queue stuck inside it (`lifecycle.py:137-139`), and the Orchestrator does not run on a button turn to pick it up.
   - **No collecting `booking_intent` survives a decision.** `booking_intent` holds only the pending card and its queue (as projected from Mongo). The one state that must outlive a decision — the re-time revision — lives under its own key (§3.2.8). Today an invalid promotion head also becomes a collecting intent (`lifecycle.py:137-139`); that path is removed by "promotion skips invalid heads".

8. **Queue fate per ending of Card #1 (owner decision, 2026-11-30):** rule — *while the customer is still here, keep their requests; once they have left, drop them but say so.*

   | Card #1 ends with | Queue |
   |---|---|
   | Approve / Reject | Promote the next queued request (unchanged) |
   | Approval failed, other than `slot_taken` (e.g. target changed) | Promote the next queued request, like Reject — the queued requests do not depend on Card #1's failure, and promotion re-validates each one against DB |
   | "Chọn giờ khác", or approval failed with `slot_taken` (Card #1 needs a new time) | **Carry** the queue inside the **re-time revision** (below) |
   | Card expired (10 min), or the re-time revision expired without a new card | **Drop** the queue and **tell** the customer once: a code-built sentence listing the dropped requests (e.g. *"Yêu cầu đặt sơn gel 5 giờ chiều em chưa làm, anh chị cần thì nhắn lại ạ"*) is appended to the next reply — on the normal `verify_reply` pass path **and** on the `code_fallback_reply` / `card_fallback_reply` fallback path. Mark `recovery.dropped_reported = true` on the source proposal **after** `_publish` succeeds, so a crash before publishing never swallows the sentence |

   - **Re-time revision** — a separate state key `retime_revision`, **not** `booking_intent`: `{kind, day, service_ids, target_id, previous_at, next_requests, source_proposal_id, expires_at}` built from Card #1. It exists only after "Chọn giờ khác" or a `slot_taken` approval failure. Why it must stay: the customer taps "Chọn giờ khác" and types *"4 giờ chiều"* — without the card's day, `parse_time` returns `missing_fields=["day"]`; without its services/target the model must re-resolve everything; and the queue would be lost.
     - Why a separate key (Fable round 2): inside `booking_intent` it breaks existing code — `missing()` reads `intent["service_wanted"]` (`controller.py:498`, `KeyError` on every typed turn after "Chọn giờ khác"), `advance` adds `asks` to it each turn (`lifecycle.py:135`), `decide_and_advance` compares `request_key(intent)` with the card's `assembly_key` (`decide.py:356`) and returns `invariant_conflict` when another card is pending, and the live-proposal projection would overwrite it. `advance`, `request_key`, `decide.py` and the projection never read `retime_revision`.
     - Expiry is handled in **one** place, `turn_entry` **of a typed turn** (not the `prepare_only` / reopen branch, `graph.py:76-82`, which has no reply to carry the sentence): an expired revision is removed and produces the drop-and-tell sentence. `start_turn` does not refresh it; the other silent-clear sites (`lifecycle.py:131-132`, `graph.py:77-78`) only ever see `booking_intent`.
     - `ContextMiddleware` renders it as data ("Re-time available: move of <appointment>, day <spoken>, services <names>"), and it supplies `known_day` (§3.1).
     - Its `service_ids` / `target_id` count as grounded for `propose_*` (§3.2.3–4), and `verify_reply` includes its `service_ids` in allowed VND price ranges (§3.3.4).
     - **Lifetime and inheritance (owner decision, 2026-11-30 — option B):** the revision lives until the **next card is created** (any kind) or `expires_at` (30 min), whichever comes first.
       - **When it is decided:** once per turn, at the end of the turn, over everything `propose_*` produced in that turn — Card #1 **and** every item queued in the turn. Not per call: the cancel-first gate (§3.2.6) can make an unrelated cancel Card #1 before the revision's own move is proposed in the same round.
       - **The revision's grounding (`target_id`, `service_ids`, `day`) holds for the whole turn**, so the revision's own move can still be proposed (and queued) after an unrelated card was created earlier in the same turn.
       - If any card or queued item of the turn is the revision's own request (same `kind`, and same `target_id` for move/cancel): no drop-and-tell — the normal case.
       - If the turn created a card but none of its items is the revision's own request: the card still inherits the revision's queue (those requests were never withdrawn — the customer is still here), and the revision's **own** request is dropped with the drop-and-tell sentence in that same turn's reply. `verify_reply` decides this from the turn's `propose_*` artifacts and appends the sentence (and `code_fallback_reply` does the same on the fallback path).
       - **Who clears it:** `prepare_approval`, when the live card has `recovery.commit_turn_id == turn_id` (a card was created this turn) — `propose_*` cannot write graph state. After that, a later unrelated booking can never pick up an old queue.
       - Expired without any new card → drop the revision's own request and its queue, with the drop-and-tell sentence (table row 4).
       - Seeding: `recovery.request.next_requests` = revision queue (+ anything queued this turn after it), written **only at insert** of Card #1 (a replay that hits the `DuplicateKeyError` branch must not seed again), `previous_digest = _digest(<booking_intent after turn_entry>)` (None when no card is pending — matches `lifecycle.py:217`); duplicate checks (§3.2.5) include the seeded items.
       - Rejected: A (drop the queue too when a different card is made — loses requests the customer never withdrew); C (keep 30 min — a later unrelated `propose_book` matches by kind and inherits a stale queue).
     - Matching "created from the revision": `kind` + `target_id` for move/cancel, `kind` alone for book. Under option B a mismatch is harmless — the queue is inherited either way; only the drop-and-tell of the revision's own request depends on it.
   - Today the queue is carried by a collecting revision on "Chọn giờ khác" (`controller.py:599`) and silently dropped on expiry (`controller.py:572`) and on other failures — both replaced by the table above.
   - Rejected alternative: drop the queue on every non-approve/reject ending (simpler code, but it is the same silent loss, only announced).

---

### 3.3 Removing Process Micromanagement & Simplifying Middleware

1. **`app/agents/salon/orchestrator/agent.py`:**
   - Remove `response_format=ToolStrategy(TurnOutcomeDict)` — Orchestrator returns a plain Vietnamese `AIMessage` directly once its agent loop finishes!
   - Keep `ModelCallLimitMiddleware` and `DomainToolCallLimitMiddleware` (outer safety ceilings).

2. **`app/agents/salon/orchestrator/middleware/tool_rules.py`:**
   - **Remove** `same_agent_twice_in_round` for subagent task tools (`appointment_task`, `service_task`, `shop_info_task`) and `propose_*` tools.
   - Keep **only** safety/truth tool rules:
     - `rewrite_tool_forbidden`: during a `verify_reply` retry (`verify_retries >= 1`), no tool call is allowed — no new lookups during retry. **One exception:** when the rejection code is `claims_card_missing` or `claims_completed` (with no `proposed` artifact in this turn yet), **and** no `propose_*` `ToolMessage` (of any status, including `"refused"`) has been emitted **after** the `HumanMessage` carrying `VERIFY_HINT_MARK` (read from `messages`, not from the DB — no `await` before the cancel-first gate), `propose_*` is allowed for that single retry round (parallel `propose_*` calls in the same retry `AIMessage` all pass; a second retry round after a refusal is blocked). Update `offered_tools` (`context.py:86`) to match.
     - `bad_args`: strict Pydantic schema validation (`schema.model_validate(args, strict=True)`), non-blank `request` on subagent tasks, and `has_machine_timestamp(request)` (pure-Python, zero regex) refusal on subagent `request`.
     - `retry_exhausted`: stop calling a subagent after 2 infrastructure errors (`status="error"`) in the same turn.
   - Remove `no_pending` / `already_decided` together with the `decide_pending` tool (§3.4).
   - Do **not** add `duplicate_task_call` or any success-call counter.

3. **`app/agents/salon/orchestrator/middleware/turn_commit.py`, `reply_guard.py`, `guard/` & `booking/`:**
   - Remove `TurnCommitMiddleware`. Its `content_filter` handling is three hooks (`abefore_model`, `awrap_model_call`, the filtered branch of `aafter_model`), not one check: move all three into a small `ContentFilterMiddleware` kept at the same stack position (inside `ModelRetryMiddleware`, so a filtered response is not retried as a transient error). Both `ContentFilterMiddleware` and `HistorySummaryMiddleware` (`summary.py:40`) emit `code_fallback_reply(db, holder, state, context)` (`salon_source="code"`) and `jump_to="end"`, which `verify_reply` passes straight through to `prepare_approval`.
   - Remove custom **`ReplyGuardMiddleware`** (`app/agents/salon/orchestrator/middleware/reply_guard.py`) from the middleware stack and delete the file.
   - Delete legacy `guard/` modules (~1,670 lines): `guard/validator.py`, `guard/planner.py`, `guard/clocks.py`, `guard/results.py`.
   - Create **`app/agents/salon/shared/artifacts.py`** (~65 lines): `current_artifacts`, `recent_artifacts(messages, turn_id, turns=3)`, and `artifact_facts` (used by `ContextMiddleware`, `turn/run.py`, `booking/lifecycle.py`, `orchestrator/verify.py`, and `tests/salon/subagents/test_evidence.py`).
   - Keep slim **`app/agents/salon/guard/templates.py`** (~100 lines, zero internal `guard/` imports): `short_label`, `button_reply` (with `PromotionFailure` rendering), `BUTTON_STALE_REPLY`, `GENERIC_FALLBACK`, `FIELD_QUESTION`, and `card_fallback_reply`.
   - Remove `BookingMutationDict`, `BookingDecisionDict`, `TurnOutcomeDict`, and the 550-line `_TurnFacts` + `BookingIntentController.commit()` machinery.
   - Keep `QueuedBookingRequest`, `ProposalInterruptResume`, and the lightweight lifecycle helpers in `booking/controller.py` (`start_turn`, `missing`, `acknowledge`, `after_decision`, `apply_invalidations`) used by `lifecycle.py`, `decide.py`, and `graph.py`.
   - Update `app/agents/salon/shared/tool_names.py` (`CONTROL_TOOLS` includes `propose_book`, `propose_move`, `propose_cancel`; drops `decide_pending`).
   - Other files that reference removed pieces and must be updated:
     - `orchestrator/state.py`: replace `guard_rewrites` with `verify_retries: NotRequired[int]` (on `SalonState`, so `ContextMiddleware` and `ToolRulesMiddleware` read it inside the `orchestrator` subgraph) and `verify_route: NotRequired[str]`, `retime_revision: NotRequired[Optional[dict]]`, `dropped_notices: NotRequired[list[str]]`, `dropped_proposal_ids: NotRequired[list[str]]` on `SalonGraphState`.
     - `orchestrator/middleware/turns.py`: remove `OUTCOME_TOOL`, `waiting_for_tools`, `clean_model_output`; rename `GUARD_HINT_MARK` → `VERIFY_HINT_MARK = "salon_verify_hint"` and `is_guard_hint` → `is_verify_hint`; add `rewrite_propose_already_ran(messages)` and `has_machine_timestamp(text)` (pure-Python, zero regex).
     - `orchestrator/middleware/turn_start.py`: `broken_message_ids(messages, *, drop_verify_hints: bool = True)` drops `is_verify_hint` messages from earlier turns always, and from the current turn ONLY when `not state.get("verify_retries")` — so when `verify_reply` routes back to `orchestrator` for attempt 2 (`verify_retries == 1`), `TurnStartMiddleware.abefore_agent` preserves the current turn's `VERIFY_HINT_MARK` `HumanMessage`!
     - `orchestrator/middleware/tool_limit.py:10`: remove the `OUTCOME_TOOL` exclusion.
     - `orchestrator/middleware/context.py:116-119`: import `artifact_facts, current_artifacts, recent_artifacts` from `app.agents.salon.shared.artifacts`; read `state.get("verify_retries", 0) >= 1`; replace the old "Booking state" block with: the pending card + its queue (when a card is pending), the "Recently verified" block (§3.2.2) and the re-time revision (§3.2.8).
     - `turn/run.py::_fallback`: use `code_fallback_reply(turn.db, turn.holder, state, context)` instead of `reply_inputs_for` + `grounded_fallback`; strip broken messages, rejected drafts, and `VERIFY_HINT_MARK`; update state `as_node="verify_reply"` with `verify_route="done"` before `ainvoke({"prepare_only": True})`.
     - `scripts/smoke_native_booking.py` (imports `OUTCOME_TOOL`; imported by `tests/salon/turn/test_native_booking_flows.py`), `evals/runner.py:178` (`intent["asks"]`) and `evals/data/booking.json`, `evals/data/flows.json` (expectations on `asks` / mutations).
     - `turn/events.py` `TOOL_LABELS`: add `propose_book` / `propose_move` / `propose_cancel` → "Đang chuẩn bị đề xuất…" (the customer sees progress while the card is created); remove `decide_pending`.
   - Dead after §1.3 (no typed decisions): `mark_unclear`, `UNCLEAR_LIMIT`, and the `none` / `unclear` labels in `apply_decision`.
     - `orchestrator/tools.py:74` `protected_moments` and `orchestrator/decide.py` `veto` / `_other_time` — removed with `decide_pending` (button decisions go straight to `decide_and_advance`, which does not call them — checked against `decide.py`).
     - `active_asks` consumers removed (`guard/planner.py`, `guard/templates.py`, `turn/run.py:222`).
     - `shared/context.py`, `turn/events.py`, `booking/__init__.py` (exports / renders of removed contracts and intent fields).
   - Tests to delete or rewrite (not just extend): `tests/salon/booking/test_controller.py` (commit / taint), `tests/salon/booking/test_contracts.py`, `tests/salon/orchestrator/test_turn_commit.py`, the veto part of `tests/salon/orchestrator/test_decide.py`, legacy `guard/` unit tests (`tests/salon/guard/test_validator.py`, `test_planner.py`, `test_results.py`, `test_accuracy.py`, `accuracy/cases.json`, `builders.py`, `plan_cases.py`), and `scripts/*` that build `TurnOutcomeDict`.

4. **Standard LangGraph `verify_reply` Node (`app/agents/salon/orchestrator/verify.py`, ~140 lines — owner decision, 2026-12-04):**
   Replaces custom `ReplyGuardMiddleware` (`AgentMiddleware` / `aafter_agent`) and legacy `guard/` (~1,670 lines deleted) with a single **standard LangGraph node** on `SalonGraph` (`orchestrator -> verify_reply`, with `add_conditional_edges("verify_reply", _after_verify, {"retry": "orchestrator", "done": "prepare_approval"})`). Eliminates custom middleware hook quirks (including the `langchain==1.4.6` `aafter_agent` self-loop trap) and runs **zero Vietnamese NLP text scanning** and **zero regex** (`tests/test_regex_budget.py` `EXPECTED_BUDGET_SALON = {}`):

   - **Step 0 — Short-circuit on code-sourced replies:**
     - If the last message in `state["messages"]` is an `AIMessage` with `additional_kwargs.get("salon_source") == "code"` (from `ContentFilterMiddleware` or `HistorySummaryMiddleware`), strip any `VERIFY_HINT_MARK` messages via plain list comprehension and return `{"messages": cleaned, "verify_route": "done"}` → `prepare_approval` (0 verifier calls, no duplicate drop notices).
   - **Step 1 — Pure Non-NLP Deterministic Checks (~35 lines, ZERO `import re`):**
     - `empty`: `not text.strip()`.
     - `bad_tool_call`: `bool(getattr(last, "invalid_tool_calls", None))`.
     - `machine_timestamp`: pure-Python `has_machine_timestamp(text)` catching raw ISO dates/datetimes (`YYYY-MM-DD`, `YYYY-MM-DDTHH:MM`) or `HH:MM:SS` (plain `"3:15"` / `"15:30"` remain allowed).
     - `unknown_price`: pure-Python `scan_money(text)` (from `shared/text_scan.py`) verifying every VND amount mentioned in the reply falls within a verified catalog service's `[price_min, price_max]` range collected from: (a) `recent_artifacts(messages, turn_id, turns=3)` (`service_task` `search_services` / `get_service` / `list_services` results), (b) `retime_revision.service_ids`, (c) live pending proposal's `service_ids` + `next_requests` `service_ids`, and (d) target appointment `service_ids` (looked up via `ServiceCatalogService(db).repo.find_by_ids(...)`).
   - **Step 2 — Conditional LLM Truth Verifier (~50 lines):**
     - Runs **ONLY** after Step 1 passes AND **ONLY** when the turn touched booking/availability: `appointment_task` or `propose_*` ran in this turn, OR a live `pending` proposal exists, OR `pending_outcome` exists. Pure greetings, price inquiries (`service_task` only), shop-hours inquiries (`shop_info_task` only), and Composer Lock refusals incur **0 verifier calls and 0 ms**.
     - **Input (code-assembled DB truth + draft reply):**
       - `approved`: `null` or `{kind, when, services}` (from verified `TurnLedger` decision this turn — `null` on all typed turns since cards are button-only)
       - `pending_card`: `null` or `{kind, when, services, queued: [{kind, when, services}]}` (from live Mongo pending proposal + its `recovery.request.next_requests`, resolving target appointment services when `service_ids` is empty)
       - `unavailable_slots`: spoken/time list from this turn's `find_free_slots` non-`free` results (`taken`, `yours`, `off_grid`, `outside_hours`, `closed_day`, `past_time`) and refused `propose_*` artifacts, **excluding** any slot that is `free`/`held` or part of this turn's `proposed`/`queued` `book`/`move` (so Case 8's queued dependent move is safe).
       - `bot_reply`: Orchestrator's draft Vietnamese reply.
     - **Model, budget & schema:** lightweight `build_chat_model(tags=["verifier"], streaming=False, max_retries=0, timeout=8)` (no `reasoning_effort`, measured live on Azure `gpt-5.4-mini`: `1.59–1.97 s` [avg `1.78 s`], `\$0.00071`/call [~18 VND], counted via `consume_llm_budget(db, user_id)` in `budget.py` using `RateLimitService`) returning structured `TruthVerdict(ok: bool, violation: Literal["claims_completed", "claims_card_missing", "false_availability"] | None, offending_phrase: str | None)`. `VERIFIER_SYSTEM_PROMPT` is pure English (zero Vietnamese diacritics, zero forbidden address words — automatically checked by `tests/salon/test_prompts.py`).
     - **3 semantic rules (zero Vietnamese keyword lists):**
       1. `claims_completed`: `bot_reply` tells the customer a booking, move, or cancellation is already confirmed/completed while `approved` is `null`. *(Presenting it clearly as a proposal/card awaiting the customer's button press when `pending_card` exists is `ok=True`.)*
       2. `claims_card_missing`: `bot_reply` tells the customer to press a button on a confirmation card or says a proposal/card was created while `pending_card` is `null`. *(Triggers the single-round `propose_*` retry exception in §3.3.2.)*
       3. `false_availability`: `bot_reply` states an exact time listed in `unavailable_slots` is available/free. *(Explaining why it is unavailable/off-grid and offering nearby free slots is `ok=True`.)*
   - **Step 3 — Standard LangGraph State Update & Routing (uses `SalonGraphState.messages: list` snapshot replacement — zero `RemoveMessage`):**
     - `VERIFY_HINTS` (pure English, checked by `tests/salon/test_prompts.py`) covers every code (`empty`, `bad_tool_call`, `machine_timestamp`, `unknown_price`, `claims_completed`, `claims_card_missing`, `false_availability`) plus a safe default string:
       - `claims_completed` (when `pending_card` exists): *"The booking/move/cancel is NOT completed yet—only a pending confirmation card exists. Present it clearly as a proposal awaiting the customer's button press on the card."*
       - `claims_card_missing` / `claims_completed` (when `pending_card is None`): *"No confirmation card exists yet. If the customer's booking, move, or cancel request already has verified details, call `propose_book`, `propose_move`, or `propose_cancel` now instead of deleting the card wording; otherwise remove any booking/card claim and ask for the missing detail."*
       - `false_availability`: *"Do not claim an unavailable/off-grid slot is free. State honestly why that exact time is unavailable and offer only verified free alternatives."*
     - **Pass (`not codes`):** strip any `VERIFY_HINT_MARK` from `state["messages"]` via plain list comprehension; compute Option B revision drop-and-tell sentence (if `retime_revision` existed and this turn created a card for a different request) and combine with `state.get("dropped_notices")`; if any notices exist, replace the final `AIMessage` with the notices appended; return `{"messages": cleaned, "verify_route": "done"}` → `prepare_approval`.
     - **Retry (`codes and not infra_failed and state.get("verify_retries", 0) == 0` and LLM budget remains):** strip the rejected draft `AIMessage` (including any `invalid_tool_calls`, preventing Azure HTTP 400 on retry!) and any prior `VERIFY_HINT_MARK` in this turn from `state["messages"]` via plain list comprehension; append one `HumanMessage(content=json.dumps({"violations": codes, "offending": offending, "hint": ...}, ensure_ascii=False), additional_kwargs={VERIFY_HINT_MARK: codes})`; return `{"messages": cleaned_with_hint, "verify_retries": 1, "verify_route": "retry"}` → routes back to `orchestrator` (at most **1** retry per turn).
     - **Fallback (2nd failure, `infra_failed` on verifier timeout/error/budget — fail-closed, or quota exhausted):** strip rejected draft + any `VERIFY_HINT_MARK`; build `card_fallback_reply(...)` (`guard/templates.py`, including pending card invitation + queued summary, or `nearest` alternatives, or `need_info` `FIELD_QUESTION`, or `GENERIC_FALLBACK`, plus any `dropped_notices` / Option B notice) and append `AIMessage(content=fallback, id=f"reply-{ctx.turn_id}", additional_kwargs={"salon_source": "code"})`; return `{"messages": cleaned_with_fallback, "verify_route": "done"}` → `prepare_approval`.
   - **Shared `code_fallback_reply(db, holder, state, context)` (~15 lines in `orchestrator/verify.py`):** used by `ContentFilterMiddleware`, `HistorySummaryMiddleware` (`summary.py:40`), and `turn/run.py::_fallback` to render `card_fallback_reply(...)` with live card + service names + address + `nearest` / `need_info` + `dropped_notices` / Option B notice. Zero dependency on `reply_guard.py`.

5. **`app/agents/salon/orchestrator/prompt.py` (`ORCHESTRATOR_PROMPT`, pure English):**
   - Remove all `TurnOutcomeDict` / `BookingMutationDict` / `transition` / `operation_id` / `purpose` / `action` / `"MUST ... FIRST"` rules.
   - Replace with a short, crisp agent-loop guide:
     - Call `appointment_task`, `service_task`, and `shop_info_task` as needed (in parallel or sequentially) to gather facts for every request in the customer's message.
     - Once a request has verified details, call `propose_book`, `propose_move`, or `propose_cancel`. The tool checks DB availability and creates Card #1 (or queues follow-up cards to show one by one after Card #1 is confirmed). If a `propose_*` tool returns an error (e.g., `slot_taken`, `blocked_by_own_appointment`), report the real reason and alternatives honestly.
     - **Each request in the message is handled on its own:** one request needing a question never stops another from being proposed (mockup Case 8 dropped "hủy lịch sơn gel" because the move needed a new time).
     - **`propose_*` is the final check, not `hold_slot`:** a `hold_slot` result "occupied by your own appointment" (`availability.yours.id`) that the customer is cancelling or moving in this message is not a reason to give up — propose the cancel/move of that appointment and the dependent request; the tool queues it (§3.2.6).
     - Never claim a booking, move, or cancellation is completed: only the customer's button press approves a card. When a proposal is created, invite the customer to use the buttons on the card; mention any queued follow-up requests in a separate sentence as next steps after the card.
     - Preserve all `test_prompts.py` invariants (pure English, zero Vietnamese diacritics, zero forbidden address words, single `remember_address` bullet, `"Prices are ranges"`).
     - **Keep the current prompt's "Writing the reply" section unchanged** (`orchestrator/prompt.py`): self-reference as "em" + the Address line (the customer's name in `<context>` is the customer's, never the receptionist's), `remember_address` rules, verified times / price ranges in spoken Vietnamese, short plain text, and **no holding/reserving wording** ("giữ chỗ", "giữ lịch", `prompt.py:138`). The mockup's shortened prompt lost these lines and the model immediately wrote *"em đã giữ chỗ…"* (Case 7, 9b → fallback) and *"Dạ em Hương…"* (Case 5, 6).
     - **Also keep, though they sit outside that section:** "give specialists the customer's own date and time expressions in natural English; never put computed dates or ISO strings in request" (`prompt.py:110-111`), and in `APPOINTMENT_PROMPT` "judge approximate wording from the verbatim customer message" (`appointment/prompt.py:3`).
     - **Requests may carry the customer's earlier words, not computed values (author's call):** a request may quote a day or time the customer said in an earlier turn (needed for *"3h mai còn chỗ không?"* → *"còn"* → *"đặt đi"*, since the subagent only sees the current customer message, `dispatch.py:286`), but never an ISO string or a computed calendar date (like *"4/12"* or *"Sunday, November 29, 2026"* — v1.6 mockup Case 6, 14a). Enforced in code: `ToolRulesMiddleware` refuses an `appointment_task` / `service_task` / `shop_info_task` request containing a machine timestamp (ISO date/datetime or `HH:MM:SS`) with `bad_args` and a hint to use the customer's words.
     - **Prompt contrast & hygiene rules from v1.6 mockup (§12):**
       - Contrast specialist `request` vs `propose_*.start_at`: never put ISO strings in specialist `request`, **always** pass exact ISO 8601 datetime with offset (from `parse_time.iso` / `hold_slot.held.iso` / Recently verified) into `propose_book.start_at` and `propose_move.start_at` (never spoken Vietnamese — Case 4, 7, 8).
       - Keep the customer's exact Vietnamese service wording (do not translate into English) when calling `service_task` or `appointment_task` (Case 3, 9a/9b).
       - Call one `appointment_task` per independent request in parallel rather than bundling two different requests into one call (Case 4).
       - When `Re-time available` is present and the customer gives only a time without a day, pass ONLY their time words (never add *"today"* — Case 10). Likewise, on a new booking/move where the customer names only a time without a day (and no `Re-time available` or earlier turn named a day) or `appointment_task` asks for `day`, NEVER assume today's date or retry a specialist with a guessed calendar date — ask the customer which day they want (v1.9 Case 14b).
       - When `appointment_task` reports `off_grid`, never say that exact off-grid time is available; explain appointments start on 15-minute marks and offer the verified nearby slots (without holding/reserving wording — Case 5).
       - In `What you receive`, clarify that *"em"* at the end of a customer question addresses the receptionist, not the customer's self-reference — keep using the Address line (Case 6, without touching the verbatim `"Writing the reply:"` section).

---

### 3.4 Pending Card = Buttons Only (Composer Lock)

Product decision (2026-11-30): while a non-expired card is pending, the customer cannot type; they approve, change time, or reject with the card's buttons.

1. **Frontend (`frontend/src/screens/ChatScreen.tsx`):** when `interrupt` is present and not `proposalExpired`, disable the textarea, the mic button and the send button, and show a short hint under the card (e.g. "Anh chị bấm một nút trên thẻ để tiếp tục ạ"). Re-enable when the card expires or is decided.
2. **Server (authoritative — the UI alone is not enough):** in `turn/run.py`, refuse a typed message while a card is pending. Exact rules:
   - **Condition:** there is a live gate (interrupt) for a proposal that `ProposalService.get` reports as `pending` and not expired. Not just `outstanding()` in Mongo — a proposal with no gate must never lock the customer out with no buttons to press (`_open_gate` builds the missing gate instead, §3.2.7).
   - **Where:** before `Command(resume=…)` (`run.py:309`), so the interrupt is **not consumed**; the Orchestrator does not run; the chat quota is not charged: **refund** it when refusing (checking before `run.py:640` would read state before `_supersede` has waited for a protected turn, so the card may not be visible yet).
   - **What is published:** a code-sourced line asking the customer to use the card buttons, **plus the live interrupt and proposal** via `_live_projections` (not `_projections`, which returns `(None, None)` when `state.turn_id` differs from this turn — `run.py:379-382`). Otherwise the client's `setInterrupt(data.interrupt)` (`useAgentStream.ts:228-231`) clears the card, unlocks the composer, and leaves the customer with no buttons for up to 10 minutes.
   - Include `expires_at` in the refusal so the UI and server agree on when typing reopens (clock skew).
   - Publish the refusal as a normal reply (`complete`), **not** an `error` event: `useAgentStream.ts:256` sets `failed` on errors, which shows the "Gọi cho tiệm" banner.
   - A typed message after expiry keeps today's path (`action="message"` resume).
   - Race: a message typed while the turn that creates the card is still running waits for that (now protected) turn, then is refused the same way with the card re-published.
3. **Removed with this lock:** `decide_pending` tool, `orchestrator/decide.py` `veto` / `_other_time` / `_restates_proposal_time`, `orchestrator/tools.py` `protected_moments`, `must_decide_pending` guard code, and the prompt rules about status inquiries / customers restating the proposal time. `decide_and_advance` (button path) stays.
4. **Telegram: not affected.** `run_turn` is only called from `app/services/socketio_service.py:123`; the Telegram bot is admin-only.

---

## 4. Walkthrough Verification Against Key Scenarios

1. **User's Multi-Op Example (*"Hủy lịch sơn gel, dời cắt tóc sang 3h"*, where 15:00 is currently occupied by the gel booking A):**
   - Round 1: `appointment_task("find customer's sơn gel booking")` + `appointment_task("find customer's cắt tóc booking and check 3 pm")` (parallel, 0 `op_id`, `resolve_target` uses `service_query`).
   - Round 2: `propose_cancel(target_id=A)` → `{"status": "proposed", ...}` (Card #1 created); `propose_move(target_id=B, start_at=15:00)` → `{"status": "queued", "depends_on": <Card #1>, ...}` (15:00 is free once A is ignored).
   - Round 3: Orchestrator replies: confirm cancelling A on the card; right after that, 3 pm will be offered for B. Composer locks.
   - Customer approves Card #1 → A cancelled → promotion re-validates B → 15:00 free → Card #2 (move B to 15:00).
   - Customer rejects Card #1 instead → re-validation finds 15:00 still taken → no Card #2; the button reply says the move to 3 pm could not be arranged and offers the validator's nearest free times.
2. **Case 4 (*"Hủy 9h sáng mai, dời sơn gel sang 3h chiều mai"*, 15:00 free):**
   - Round 1: `appointment_task("find 9 am tomorrow booking")` + `appointment_task("find sơn gel booking and validate 3 pm tomorrow")`.
   - Round 2: `propose_cancel(appt_9am)` → `"proposed"` (Card #1); `propose_move(appt_gel, 15:00)` → `"queued"` (position 2, persisted in Card #1's `recovery.next_requests`).
   - Round 3: Plain reply inviting confirmation on Card #1 (cancel 9 am) and stating the sơn gel move to 3 pm is queued next. When customer approves Card #1, `lifecycle.py` automatically validates & opens Card #2!
3. **Case 5 (*"Mai 3 giờ 10 chiều tiệm có mở không, và 3 giờ 10 đó còn chỗ không?"*):**
   - Round 1: `shop_info_task(...)` (`open=True`, no slot speculation) + `appointment_task(...)` (`status="ok"`, `asked_status="off_grid"`, spoken nearby slots).
   - Round 2: Plain Vietnamese reply passes Truth Guards immediately (no `machine_time` reject, no rewrite loop).
4. **Case 2 & Case 3 (mismatched cancel target) & Approximate time (*"đặt tầm 4h"*):**
   - `resolve_target` returns `target=None`; `parse_time` returns `needs_confirmation` (`iso=None`). Any accidental `propose_*` call is refused with `unverified_target` / `unverified_time`.
5. **Case 7 (reschedule 9 am → 3 pm):**
   - `propose_move(appt_9am, 15:00)` creates pending Card #1; `SalonGraph` `verify_reply` node (Conditional LLM Truth Verifier) blocks any premature *"đã dời"* phrasing (`claims_completed`) until approved.
6. **Two-turn booking (cross-turn grounding):**
   - Turn 1 *"đặt sơn gel mai 3h"*: lookups verify the service and 15:00; Orchestrator proposes → Card #1. (If it instead asks something first, no card.)
   - Turn 2 (no card pending) *"ừ đặt đi"*: the "Recently verified" block in `<context>` shows the service id and the exact 15:00 ISO from turn 1. Orchestrator calls `propose_book` with them; time grounding accepts turn 1's `parse_time(status="valid")` via `recent_artifacts`, and the live DB check re-validates slot and service. Any VND price mentioned is checked against turn 1's verified range via `scan_money`, and the Conditional LLM Truth Verifier confirms the reply accurately reflects the pending card.
7. **Customer types while Card #1 is pending:** server refuses, Orchestrator does not run, composer is locked in the UI.
8. **Replay after crash mid-turn:** the re-executed `propose_cancel(A)` yields the same `intent_id` → `create_from_intent` returns the existing Card #1; a re-executed queued `propose_move` is not pushed twice. `prepare_approval` projects state from the live proposal.
9. **Customer types again while the card-creating turn is still running:** turn T1 has written Card P → T1 is protected → the new message waits for T1 to finish, then is refused by the composer lock with Card P re-published. No orphan card, no `invariant_conflict` loop.

---

## 5. Verification Plan

1. **Unit & Integration Tests (0 Azure calls, sequential pytest):**
   - `tests/test_write_fence.py`: verify Write Fence remains 100% intact.
   - `tests/salon/subagents/test_appointment.py`: verify `resolve_target(service_query=...)` for single match, 0 match, ambiguous match, and AND-filter with `selected_iso`.
   - `tests/salon/booking/test_lifecycle.py` & new `test_propose_tools.py`: verify `propose_book`, `propose_move`, `propose_cancel` truth checks (unverified time, approximate time blocked, unverified target, unknown service, slot taken with `nearest`, duplicate target/slot, parallel `propose_*` serialized cleanly into Card #1 + `next_requests` + auto-promotion on approve/reject), plus:
     - dependent slot: move into a slot freed by this turn's cancel is queued; promotion creates Card #2 after cancel approved, and after cancel rejected yields no card and a button reply with alternatives;
     - replay: re-running the same `propose_*` returns the same result, creates no second proposal and no duplicate queue entry;
     - `prepare_approval` projects state from the live proposal on the normal path, the limit/timeout `_fallback` path, and when the proposal was created by an earlier interrupted turn;
     - cancelling the turn task right after a `propose_*` write: the turn is protected, the card is shown, no orphan;
     - promotion skips an invalid head, reports it, and promotes the next queued request;
     - queue fate (§3.2.8): promoted after a non-`slot_taken` approval failure; carried through "Chọn giờ khác" / `slot_taken` into the next Card #1; dropped on expiry with the dropped-requests sentence said exactly once;
     - the promotion-failure sentence also comes out of the `elif record` decision branch and `_checkpoint_answer`;
     - `blocked_by_own_appointment` when `propose_move` runs before the `propose_cancel` that frees its slot; queued when it runs after;
     - replay after expiry returns `proposal_closed`, not `"proposed"`;
     - rewrite after `claims_card_missing` / `claims_completed` (with no pending card yet) may call `propose_*` once;
     - re-time revision: "Chọn giờ khác" → *"4 giờ chiều"* keeps the card's day, services, target and queue; a different-kind propose leaves it; it expires with the "not done" sentence;
     - `propose_*` refuses a `hold_slot`-only time, an inactive or ungrounded service id, and an overlapping 60-minute frame; accepts valid Vietnamese times without `customer_clocks` scan (e.g. *"3h15p"*, *"3pm"*, *"3 giờ kém 15"*); same-round cancel-before-move ordering;
     - `held_reason` values; refusal `nearest` survives `current_artifacts` (`shared/artifacts.py`) for `card_fallback_reply`;
     - `known_day` from `recent_artifacts`: *"4 giờ đi"* after a `slot_taken` refusal, and *"3 giờ chiều"* after *"mai chị làm gel"*, both keep the day; two dates in the window → no `known_day`;
     - `retime_revision` never enters `booking_intent`: typed turns after "Chọn giờ khác" do not raise in `missing()` / `advance`; a button on another card does not hit `invariant_conflict`; expiry emits the drop-and-tell sentence once, also on the fallback path;
     - option B: after "Chọn giờ khác", a card for a different request inherits the revision's queue, the revision's own request gets the drop-and-tell sentence in that turn, and a later unrelated booking inherits nothing;
     - cancel-first gate: released when a `propose_cancel` is refused by `ToolRulesMiddleware`; keyed per AIMessage; swap A↔B → `swap_not_supported`;
     - refusal artifacts survive `current_artifacts`; a single exact active hit from `search_services` (`len==1`) or `get_service` always grounds even if `service_task` finished `need_info`, while ambiguous multi-hit (`len>=2`) results from `need_info` never ground; card summary shows services;
     - `subagents/dispatch.py` builds subagent models with `reasoning_effort="low"` (while `orchestrator/agent.py` keeps `reasoning_effort="medium"`);
     - target grounding: this turn's `resolve_target` (target=None) overrides an earlier turn's target;
     - `protected` is set before the first `await` of `propose_*`;
     - `hold_slot` on a slot held by the customer's own appointment returns `availability.yours` (`{id, at}`) plus `blocked_by_own_appointment=True`;
     - Standard LangGraph `verify_reply` node (`tests/salon/orchestrator/test_verify.py` + `tests/salon/orchestrator/test_graph.py`):
       - short-circuits on `salon_source == "code"` (`ContentFilterMiddleware` / `HistorySummaryMiddleware`) with 0 verifier calls;
       - deterministic non-NLP checks: `empty`, `bad_tool_call` (`invalid_tool_calls`), `machine_timestamp` (ISO / `HH:MM:SS` rejected, plain *"3:15"* allowed), `unknown_price` (`scan_money` VND check across 3-turn `recent_artifacts`, `retime_revision.service_ids`, live card + queued `service_ids`, target appointment `service_ids`); zero `import re` (`tests/test_regex_budget.py`) and zero Vietnamese NLP scans;
       - Conditional LLM Truth Verifier: skipped (0 verifier calls) on pure greeting / `service_task`-only / `shop_info_task`-only turns; invoked when `appointment_task` / `propose_*` ran or a pending proposal / `pending_outcome` exists; mocked `claims_completed`, `claims_card_missing` (triggers 1 retry loop back to `orchestrator` with single `propose_*` round), `false_availability`; fail-closed to `card_fallback_reply` on timeout/error/budget or 2nd failure;
       - snapshot cleanup on `SalonGraphState.messages`: rejected draft (including `invalid_tool_calls`) stripped before retry, `VERIFY_HINT_MARK` preserved by `TurnStartMiddleware` during `verify_retries == 1` and stripped on `done`; `dropped_notices` / Option B notice appended on both pass and fallback paths;
       - `VERIFY_HINTS` and `VERIFIER_SYSTEM_PROMPT` are pure English (`tests/salon/test_prompts.py`);
     - `tests/salon/guard/test_templates.py`: slim `guard/templates.py` covers `short_label`, `button_reply` (incl. `PromotionFailure`), `BUTTON_STALE_REPLY`, `GENERIC_FALLBACK`, and `card_fallback_reply` (card + queue, `nearest` alternatives, `need_info` `FIELD_QUESTION`, generic fallback, and `drop_notices`);
     - re-time: with a revision, `appointment_task` checks *"4 giờ chiều"* as the new slot (`booking_slot` + `hold_slot(replaces=target)`), never `resolve_target`; conversely, without `Re-time revision (active)`, normal move/cancel always calls `resolve_target` even when the booking appears in `<context>` Upcoming;
     - `missing_date`: when `parse_time` returns `status="incomplete", reason="missing_date"`, `appointment_task` stops immediately with `status="need_info", question_fields=["day"]` without calling `find_free_slots` for today;
     - prompt test: the "Writing the reply" section (incl. no holding/reserving wording) is unchanged.
   - `tests/salon/subagents/test_evidence.py`: `current_artifacts`, `recent_artifacts`, and `artifact_facts` (`shared/artifacts.py`) project verified turn facts cleanly; old artifacts stay out of `current_artifacts` and never satisfy `approved` / `pending_card` in the verifier payload.
   - `tests/salon/turn/test_run.py`, `tests/test_socketio_chat.py`, `frontend/src/screens/ChatScreen.test.tsx`: typed message refused while a card is pending (server) and composer disabled (UI); the refusal payload still carries the interrupt and `expires_at`; the interrupt is not consumed and no quota is charged; typing allowed again after expiry.
   - `tests/test_write_fence.py` & `tests/test_regex_budget.py`: `append_next_request` allowed only from `booking/lifecycle.py`; zero `import re` anywhere under `app/agents/salon/**/*.py`.
   - `tests/salon/orchestrator/test_tool_rules.py`, `test_middleware.py`, `test_graph.py`: verify `same_agent_twice_in_round` removed for tasks/propose tools, `ReplyGuardMiddleware` removed from `orchestrator_middleware`, `SalonGraph` routes `orchestrator -> verify_reply --(retry max 1)--> orchestrator` and `verify_reply --(done)--> prepare_approval`, `ContentFilterMiddleware`, and schema strictness (`required == properties`, no defaults).
   - `tests/salon/turn/test_run.py`, `test_native_booking_flows.py`, `tests/salon/test_prompts.py`, `tests/test_socketio_chat.py`: full sequential regression + `ruff check` 0 errors.
2. **Live Server Acceptance (after all unit/integration tests pass):**
   - Re-run all 7 live cases through the real FastAPI + Socket.IO server (`http://127.0.0.1:8000`) to verify both correctness and latency improvements.

---

## 6. Changes in v1.1 (code review, 2026-11-30)

| # | Finding | Resolution |
|---|---|---|
| P1-1 | Dropping the collecting `booking_intent` removed the guard's earlier-turn times/services (`results.py:341-356`) → false `unknown_time` / `wrong_service` on natural turn-2 replies | `recent_artifacts` (times + services from the last 3 turns); booking claims stay current-turn + DB only; `active_asks` removed (§3.3.4) |
| P1-2 | Dependent move refused with `slot_taken`; after the button approval the Orchestrator never runs (`graph.py:149`), so the promised move never happened | Queue it behind the same-turn cancel; promotion re-validates; button reply reports a failed promotion (§3.2.6) |
| P1-3 | State sync had two owners and skipped error paths; `recovery` lacked `previous_digest` used by `replay_turn` | `prepare_approval` → `reconcile(recovery_turn_id)` is the single owner; `previous_digest` specified (§3.2.7) — superseded in v1.2: project from the live proposal |
| P1-4 | Replay could create duplicate cards / queue entries | Deterministic `intent_id`; idempotent create and `$push` (§3.2.0, §3.2.7) |
| Product | Customer typing while a card is pending | Buttons only; server-side refusal; `decide_pending` and its veto machinery removed (§1.3, §3.4) |
| P2 | `resolve_target(service_query)` gave up on >1 catalog matches | Intersect with the customer's upcoming appointments first (§3.1.2) |
| P2 | `propose_book.note` had no storage path and was LLM text on the appointment | Removed |
| P2 | `propose_move.service_ids` `[]` vs `None` ambiguous | `list[str]`, `[]` = keep |
| P2 | Files referencing removed pieces were not listed | Listed in §3.3.3 |
| P2 | New DB write outside the write fence | `append_next_request` added to `tests/test_write_fence.py` |

## 7. Changes in v1.2 (Fable review, 2026-11-30)

| # | Finding | Resolution |
|---|---|---|
| P1-1 | Two-turn booking could not work: time grounding was current-turn only, and the model never sees earlier ToolMessages (`context.py:62`) | Time/target grounding uses `recent_artifacts`; `<context>` gets a "Recently verified" block with ids + ISO (§3.2.2–3) — author's call (option B: no forced re-lookup; DB still re-checks) |
| P1-2 | Queue silently lost on "Chọn giờ khác", expiry, other approval failures, invalid head | Invalid heads skipped and reported; no collecting intent after a decision; fate per ending decided by the owner: promote on failure, carry on change-time, drop + tell on expiry (§3.2.8) |
| P1-3 | Turn cancelled after a `propose_*` write (supersede / socket loss → `CancelledError`) left an orphan card and could loop on `invariant_conflict` | Turn becomes `protected` after the first write; `prepare_approval` projects from the live proposal regardless of turn; `_open_gate` for any pending proposal (§3.2.7) |
| P1-4 | Server composer lock under-specified: refusal would clear the card in the UI | Refuse before `resume`, publish live interrupt via `_live_projections`, no quota charge, return `expires_at` (§3.4.2) |
| P2 | Dependent-slot exception covered cancels only and depended on call order | Also moves' old slots; `blocked_by_own_appointment` hint; lock is the first `await` |
| P2 | Promotion-failure sentence missing from ledger recovery paths; requested time lost | Stored with the decision; read by all three paths |
| P2 | Target grounding rule ambiguous across requests | Only `resolve_target.target == id`, per call |
| P2 | Rewrite could not create the missing card | `propose_*` allowed once after `ungrounded_booking_claim` |
| P2 | `ProposalFact` only from artifacts; `current_artifacts` drops proposal artifacts | DB-backed `ProposalFact`; `current_artifacts` extended |
| P3 | `ctx.action` gates in appointment tools, more files and tests, content-filter hooks, keep-list, replay after expiry, `recent_artifacts` roles, Telegram, `previous_digest` wording | All specified in §3.1, §3.2, §3.3, §3.4 |

## 8. Changes in v1.3 (second external review, 2026-11-30)

Each item checked against code; the two validator claims were confirmed by running `validate` directly.

| # | Finding | Resolution |
|---|---|---|
| P1 | Removing every collecting intent breaks "Chọn giờ khác" → *"4 giờ chiều"* (no day, services, target, queue) | Narrow **re-time revision** intent kept for that case only (§3.2.8) — replaces v1.2's bare `carried_queue` |
| P1 | `hold_slot` alone could ground a time from an inquiry parse | Require `parse_time(valid, booking_slot)` (§3.2.2) |
| P1 | Validator has no reason for an invalid time; offering `nearest` would trip `unknown_time` | `held_reason`; `nearest` projected as `free` facts, never `taken` (§3.2.6) |
| P1 | Truth-guard gaps: *"đề nghị"* / *"phiếu"* claims, move naming its old time, move keeping services, raw ISO after dropping `machine_time`; `recent_artifacts` scope | All closed in §3.3.4 |
| P1 | `waiting_for_tools`, `invalid_tool_calls`, `structured_response` left over from the structured output | §3.3.3 |
| P1 | Service ids only checked for existence | Active + grounded + not while `need_info` (§3.2.4); lock scope and `by_commit_turn` read; `"queued"` only after re-read; `_checkpoint_answer` reconciles first |
| P2 | Refusal published as an error would show the "Gọi cho tiệm" banner | Published as a normal reply (§3.4.2) |
| P2 | `propose_move` before `propose_cancel` in the same AIMessage refused wrongly | Cancels run first within a round (§3.2.6) |
| P2 | Same-start check missed overlapping 60-minute frames; `search("")` matches all; single-appointment target | `booking_slot_keys` overlap; `strip() or None`; no-filter single appointment → target (§3.1.2, §3.2.5) |
| P2 | Write-fence wording contradicted itself; labels for `propose_*` undecided | Fence gains exactly `append_next_request`; `TOOL_LABELS` "Đang chuẩn bị đề xuất…" |
| P2 | `scripts/smoke_native_booking.py`, `evals/*` use removed pieces | Added to §3.3.3 |

## 9. Changes in v1.4 (Fable review round 2, 2026-11-30)

| # | Finding | Resolution |
|---|---|---|
| P1 | Re-time revision inside `booking_intent` contradicted the live-proposal projection and broke `missing()` / `advance` / `decide.py:356`; expiry cleared silently in 3 places | Separate `retime_revision` key; expiry + drop-and-tell only in `turn_entry`; projection sets `booking_committed_turn_id` (§3.2.7–8) |
| P1 | `known_day` lost in common follow-ups (after a `slot_taken` offer, after "mai chị làm gel") | Revision's day, else the single date in `recent_artifacts` (§3.1) |
| P2 | Cancel-first Event could hang on a refused cancel; wrong scope; contradicted the lock invariant | Gate in `awrap_tool_call` with `try/finally`, per AIMessage, `wait_for`; invariant rewritten (§3.2) |
| P2 | Refusal artifacts dropped by `current_artifacts` | Refusal = success ToolMessage, artifact `status: "refused"`, no `error` key (§3.2.6) |
| P2 | `need_info` service rule could not fire; card hid services | Artifact carries subagent status; `need_info` ids never ground; services on the card (§3.2.4) |
| P2 | Drop-and-tell had no proposal id, skipped the fallback path, flag set too early | `source_proposal_id`; both paths; flag after `_publish` (§3.2.8) |
| P2 | `protected` set after the write left a cancel gap | Set synchronously before the first `await` (§3.2.7) |
| P2 | Guard missed card/button talk without a card | Structural rule → `ungrounded_booking_claim`; other "đã lên lịch" wordings recorded as a follow-up gap (§3.3.4) |
| P2 | Cross-turn target grounding reopened Case 2/3 | This turn's `resolve_target` overrides earlier turns (§3.2.3) |
| P3 | §4.6 wording, `purpose` default, duplicate check vs seeded queue, `context.py` block, `closed_day`, quota timing, swap loop, revision facts in guard, promotion-outcome write order, dead `unclear` code | All addressed in place |
| Owner | Re-time revision lifetime / what a different card inherits | Option B: lives until the next card or 30 min; any next card inherits the queue; the revision's own request is dropped and told (§3.2.8) |

## 10. Changes in v1.5 (live mockup run, 2026-11-30)

Source: [../2026-11-30-spec-v14-mockup-run-report.md](../2026-11-30-spec-v14-mockup-run-report.md). Only spec-level findings are listed. Mockup-only artifacts — "phiếu" not yet implemented in the validator (already in v1.3) and `parse_time` `is_now` (pre-existing) — are not spec changes. The "8.5× faster" figure compares the mockup with the v2.8 server log, so it is not a like-for-like measurement.

| # | Mockup finding | Resolution |
|---|---|---|
| 1 | Card-talk rule matched stripped text: "thể" / "thế" → `the` → 5 false rejections | Match original text with diacritics, card-specific phrases only (§3.3.4) |
| 2 | Case 10 FAIL: after "Chọn giờ khác", the subagent re-resolved the target for the new time | Revision (`target_id`, `day`, services) passed to `appointment_task`; prompt rule "target given → only check the new time" (§3.1) |
| 3 | Case 8 FAIL: `hold_slot` "yours" hid which appointment blocked the slot; the cancel request was dropped | `conflicting_appointment_id`; prompt: requests are independent, `propose_*` is the final check (§3.1, §3.3.5) |
| 4 | Fallback no longer asked the missing field (Case 9a) | Fallback asks from this turn's `need_info` results and `propose_*` refusals (§3.3.4) |
| 5 | Shortened prompt lost "no holding wording" and address rules (Case 5, 6, 7, 9b) | Keep "Writing the reply" unchanged (§3.3.5) |
| — | Proposed fix "add `yêu cầu` to the claim words" | Not adopted as a bare word; matcher widened only by verb + proposal-noun structure (§3.3.4) |

## 11. Changes in v1.6 (Fable review round 3, 2026-11-30)

| # | Finding | Resolution |
|---|---|---|
| P1 | Option B decided per call conflicted with the cancel-first gate; nobody cleared `retime_revision` | Decided once per turn over Card #1 + queued items; revision grounding holds all turn; `prepare_approval` clears it; seed only at insert (§3.2.8) |
| P1 | Case 10 / Case 8 fixed only in prompts; the `booking_slot` purpose gate and "this turn's `resolve_target` wins" still blocked Case 10; Case 8's id already existed in `availability.yours` | Purpose condition dropped; revision target always grounded; appointment subagent finishes `ok` when blocked by the customer's own appointment; `appointment_task` results ground regardless of status (§3.1, §3.2.2–3) |
| P2 | Fallback asks: `question_fields` not in artifacts, swallowed by `compose`, 9a had no `need_info` | `question_fields` in artifact; question appended; third source; ignore `need_info` of proposed/queued requests (§3.3.4) |
| P2 | Bare "thẻ" still listed | Card phrases only + `_claim_kinds` exclusions (§3.3.4) |
| P2 | `known_day` took target-booking dates and model-computed propose dates | Only `booking_slot` / `inquiry` parses; prompt: always call `appointment_task` when a day/time is named (§3.1) |
| P2 | ISO / computed times in requests (7/10 mockup cases) bypass `needs_confirmation`; the forbidding rule sits outside "Writing the reply" | Keep both prompt rules; `ToolRules` refuses machine timestamps in requests; customer-clock anchor in `propose_*` (§3.2.2, §3.3.5) — author's call on the open question "may requests carry earlier-turn times": yes as the customer's words, never computed |
| P2 | Naive ISO `start_at` would raise | Refused as `unverified_time` (§3.2.2) |
| P3 | Rewrite hint, revision expiry on reopen, rewrite-exception read, card service names, matcher blocking line | All addressed in place |
| Owner | Re-run the mockup on v1.6 before approval? | Done — see [../2026-11-30-spec-v16-mockup-run-report.md](../2026-11-30-spec-v16-mockup-run-report.md); findings folded into v1.7 (§12) |

## 12. Changes in v1.7 (v1.6 live mockup run, 2026-12-01)

Source: [../2026-11-30-spec-v16-mockup-run-report.md](../2026-11-30-spec-v16-mockup-run-report.md) (26/26 Part A PASS; 14 live cases / 17 typed turns, guard rewrites dropped 12→2, fallback dropped 36.4%→5.9%, ISO in requests dropped 7/10→0/14).

| # | v1.6 mockup finding | Resolution |
|---|---|---|
| 1 | Model generalized "never put ISO in request" onto `propose_*.start_at` and passed spoken Vietnamese (Case 4, 7, 8) | Explicit contrast in `ORCHESTRATOR_PROMPT`, tool schemas, and `unverified_time` retry hint: never ISO in specialist `request`, ALWAYS exact aware ISO in `propose_*.start_at` (§3.2, §3.3.5) |
| 2 | Case 10 moved to Sunday (`29/11`) instead of `retime_revision.day` (`30/11`) because Orchestrator invented *"4 pm today"*; `inherited_queue: 1` hid item details | Spoken day in `Re-time available`, Orchestrator + Appointment rules forbidding *"today"* on bare-time re-time, and `inherited_queue` returns item summaries `[{kind, when, services}]` (§3.1, §3.2.7–8, §3.3.5) |
| 3 | Case 9a fell back: `"chọn giúp em 1 giờ nhé"` tripped `unknown_time`; rewrite feedback didn't name `"1 giờ"`; `list_services()` dumped 11 prices + appended redundant `FIELD_QUESTION["time"]` after `offer` | Exclude quantifier `"chọn … 1 giờ"` from `scan_times`; name offending clause/token for EVERY guard code; don't append `FIELD_QUESTION["time"]` when `plan` already has `offer`; don't pollute `Recently verified` / `PriceFact` with full-catalog `list_services()` dumps (§3.2.2, §3.3.4) |
| 4 | Case 4/13 passed move destination time (`booking_slot`) into `resolve_target(selected_iso=...)` | `APPOINTMENT_PROMPT` forbids passing destination time into `resolve_target`; `ORCHESTRATOR_PROMPT` calls separate parallel `appointment_task` per independent request (§3.1, §3.3.5) |
| 5 | Translating *"sơn gel"* → *"gel polish"* broke `search_services` / `resolve_target` (Case 3, 9a/9b) | Keep customer's Vietnamese service wording in `service_task` / `appointment_task` requests (§3.3.5) |
| 6 | Case 14a (*"Hủy lịch thứ sáu"*) could not ground target because `resolve_target` had no day filter | Add `selected_day: str \| None` (`YYYY-MM-DD`) to `resolve_target` (§3.1.2) |
| 7 | Computed non-ISO dates (*"Friday 4/12"*, *"Sunday, November 29, 2026"*) triggered `parse_time` `conflicting_date_fields` (Case 6, 14a); Case 5 said `off_grid` slot was free + `"em có thể giữ"`; Case 6 addressed customer as *"em"* | Prompt hygiene rules in `ORCHESTRATOR_PROMPT` (preserving verbatim `"Writing the reply:"`) (§3.3.5) |
| 8 | `"em đã ghi 3 giờ chiều mai rồi"` (Case 9b) and `"em đã tạo lịch đổi"` (Case 13) slipped past `ungrounded_booking_claim` | Catch `"đã ghi <giờ/lịch>"` and `"đã tạo lịch"` (without proposal noun) in `_claim_kinds` (§3.3.4) |

## 13. Changes in v1.8 (review round 4, 2026-12-01)

| # | Finding | Resolution |
|---|---|---|
| P1 | Bot claiming an `off_grid` / `taken` slot is *"còn chỗ"* (Case 5) was patched only in prompt, not enforced in code | Add `unavailable_clocks` in `guard/results.py` (from `find_free_slots` non-`free` results AND refused `propose_*` slot errors) and `false_availability` clause guard in `guard/validator.py` (explicit unavailable clock, plus anaphoric *"giờ đó"* gated on `not has_free_asked` — §3.3.4) |
| P2-1 | Inherited queued items on Card #1 tripped `unknown_time` / `wrong_service` (Case 10); spec cited wrong field name `live.next_requests` | Feed `retime_revision.next_requests` and `live.recovery.request["next_requests"]` (`held`/`previous_at` + `service_ids`, `asked_price=False`) into `valid_clocks` / `turn_service_ids` (§3.3.4) |
| P2-2 | Quantifier `"chọn … 1 giờ"` exclusion placed in shared `scan_times` could affect memory and `customer_clocks` | Keep `shared/text_scan.py::scan_times` unchanged; apply exclusion only inside `guard/validator.py` when scanning the bot reply for `unknown_time` (§3.3.4) |
| P2-3 | `"đã ghi <giờ/lịch>"` would falsely reject polite *"em đã ghi nhận lịch của chị"* | Explicitly exclude `"ghi nhận"` (`after[:1] == ["nhan"]`) and require `ghi` (+ optional `"lại"` / recipient) immediately before `"lịch"` or a clock expression (§3.3.4) |
| P2-4 | "Do not project `list_services()` into `PriceFact` when customer did not ask for a price list" lacked a deterministic code signal | Project `tool == "list_services"` with `ServiceFact(..., asked_price=False)` (still enters `turn_service_ids`/`results.services` for normal menu replies; `planner.py` never dumps 11 `PRICE_REPLY` sentences in fallback; excluded from `"Recently verified"` — §3.3.4) |
| P2-5 | `inherited_queue` referenced `q["when"]` and `q["services"]`, which do not exist on `QueuedBookingRequest` (`booking/contracts.py:18-30`) | Build summary from real fields: `(q.get("held") or q.get("previous_at") or {}).get("spoken")` and catalog name lookup on `q["service_ids"]` (or target appointment's services when empty — §3.2.7) |
| P3 | Stale `conflicting_appointment_id` name left in §3.3.5 & §5; version and §12/§13 changelog out of sync | Replace with `availability.yours.id`; bump spec to v1.8 and record all changes in §13 |

## 14. Changes in v1.9 (review round 5 & v1.8 mockup run, 2026-12-01)

Source: [../2026-12-01-spec-v18-mockup-run-report.md](../2026-12-01-spec-v18-mockup-run-report.md) (31/31 Part A PASS; 8 target live cases: 5/8 full card/queue match + 1/8 flipped order, \$0.09150) + production code cross-check (`validator.py`, `reply_guard.py`, `tool_rules.py`).

| # | Finding | Resolution |
|---|---|---|
| P1-1 | `wrong_service` rejected echoing a service name the customer literally typed in `question` when `service_task` was not called (caused 2/2 fallbacks & 4/5 rewrites in v1.8 Case 9a, 14b) | Allow verbatim customer-mentioned catalog service names to pass `wrong_service` only in `validator.py:533` — never add to `turn_service_ids` / `results.services` / `propose_*` grounding (§3.3.4) |
| P1-2 | `"ghi nhận"` exclusion let *"em ghi nhận dời lịch..."* slip past `ungrounded_booking_claim` with 0 cards (v1.8 Case 7); `reply_guard.py` lacked a dedicated no-pending rewrite hint | Exclude `"ghi nhận"` only when NOT followed by `đặt\|dời\|hủy` + `lịch`; add no-pending `ungrounded_booking_claim` hint directing model to call `propose_*` instead of deleting card wording (§3.3.3–4) |
| P1-3 | `false_availability` left a dependent queued move's slot (`15:00` in Case 8) in `unavailable_clocks` because `queued` projects as `role="asked"` rather than `free`/`held` | Also exclude clocks of this turn's `proposed` / `queued` `book`/`move` artifacts from `unavailable_clocks` (§3.3.4) |
| P1-4 | `validator.py::CODES` (`:35`) and `reply_guard.py::HINTS` (`:33-54, :96`) did not list `false_availability` / `machine_timestamp` or replace `HINTS["invalid_booking_outcome"]` default (`KeyError` risk) | Explicitly update `CODES` and `HINTS` (with safe fallback string) in §3.3.3–4 |
| P2-1 | Parallel `appointment_task` calls borrowed a time/service from another clause in `Customer said (untrusted)` (v1.8 Case 4, 13) | Generalize `APPOINTMENT_PROMPT` rule: read `Customer said` only for approximate wording of `Orchestrator request`; never borrow time/day/service from another clause (§3.1) |
| P2-2 | `rewrite_tool_forbidden` exception checked only "no proposal yet", allowing repeated rewrite `propose_*` rounds if refused | Gate exception on "no `propose_*` `ToolMessage` of any status emitted after `GUARD_HINT_MARK`" — allows one parallel rewrite round, blocks a second (§3.3.2) |
| P2-3 | `resolve_target` precedence when both `selected_iso` and `selected_day` are passed was unspecified | `selected_iso` takes precedence over `selected_day`; keep `= None` defaults on this subagent tool (§3.1.2) |
| P3 | Stale text in §2 diagram (`selected_day?`), §4.6 (`booking_slot`), §3.3.4 (`cancel_proposal_service_ids`), `machine_timestamp` vs `ToolRules` bare-date note, and v1.8 report link | All updated in place; bumped to v1.9 |

## 15. Changes in v1.10 (v1.9 live mockup run, 2026-12-01)

Source: [../2026-12-01-spec-v19-mockup-run-report.md](../2026-12-01-spec-v19-mockup-run-report.md) (32/32 Part A PASS; 8 target live cases: 6/8 full card/queue match incl. Case 13 Option B cancel-first, 0/10 fallback, 0 guard rewrites, \$0.08739).

| # | v1.9 mockup finding | Resolution |
|---|---|---|
| 1 | `appointment_task` skipped `resolve_target` on a normal move because the appointment appeared in `<context>` Upcoming, reading "when the appointment to move is already given" too broadly → `propose_move` refused `unverified_target` (Case 4) | Tighten `APPOINTMENT_PROMPT` (§3.1): skip `resolve_target` ONLY when an explicit `target_id` is provided in `Re-time revision (active)` — NEVER merely because a booking appears in `<context>` Upcoming; normal move/cancel ALWAYS calls `resolve_target` |
| 2 | On `"đặt thêm sơn gel 3 giờ chiều"` (`known_day=None`), `parse_time` returned `status="incomplete", reason="missing_date", date=None`, but `appointment_task` still called `find_free_slots` for today (`2026-11-29`) and finished `ok`, causing Orchestrator to book today instead of asking the day (Case 14b) | Add explicit `APPOINTMENT_PROMPT` rule (§3.1): on `reason="missing_date"`, STOP immediately and finish `status="need_info", question_fields=["day"]` without defaulting to today or calling `find_free_slots` / `hold_slot` (`reason="missing_time"` with a resolved `date` still may call `find_free_slots`). Reinforce in `ORCHESTRATOR_PROMPT` (§3.3.5): never assume today or retry with a guessed date when no day was stated |

## 16. Changes in v1.11 (FROZEN — 2026-12-02)

Source: [../2026-12-02-draft-based-tools-design-review.md](../2026-12-02-draft-based-tools-design-review.md), [../2026-12-02-clean-react-appointment-agent-mockup-report.md](../2026-12-02-clean-react-appointment-agent-mockup-report.md), and [../2026-12-02-spec-v110-low-medium-reasoning-mockup-report.md](../2026-12-02-spec-v110-low-medium-reasoning-mockup-report.md) (**33/33 Part A PASS; 8/8 [100%] live exact card/queue match, 0/10 [0.0%] fallback, 76 calls, \$0.12353**).

| # | Decision / Finding | Resolution |
|---|---|---|
| 1 | Keep subagents strictly read-only (data-only, no actions) and **flexible** to choose read tools reasonably — reject rigid read-tool handcuffs (`unverified_day`, single-substring `customer_quote`, Vietnamese prefix-chopping) which regressed live performance to 3/8 (20% fallback) | Record principle in §3.1 and enable `reasoning_effort="low"` for all subagents in `app/agents/salon/subagents/dispatch.py:145` (Orchestrator keeps `reasoning_effort="medium"` at `app/agents/salon/orchestrator/agent.py:29`). Live test achieved **8/8 (100%)** and **0/10 fallback** with fewer calls (`76` vs `88`) |
| 2 | `service_task` returned `status="need_info", question_fields=["day"]` even when `search_services("sơn gel")` matched **exactly 1** active service (`nail-son-gel`), causing `propose_book` to reject a valid service (Case 9b) | Refine §3.2.4: `get_service` or `search_services` with `len(services) == 1` always grounds that `service_id` regardless of `SubagentResult.status`; ambiguous `len >= 2` results from `need_info` `service_task` remain blocked |
| 3 | Spec freeze | Mark spec **v1.11 FROZEN** — no further mockup iterations; ready for implementation plan & production rollout in `app/` |

## 17. Changes in v1.12 (FROZEN — Option B: Zero Vietnamese NLP Text Scanning, 2026-12-02)

Owner architectural decision: eliminate all brittle Vietnamese NLP text scanners (which misparsed valid expressions like *"3h15p"*, *"3 giờ kém 15"*, *"chọn 1 giờ"*, *"tạo thẻ"*, *"có thể"* and drove repeated false rewrites) and adopt LangChain v1's official layered guardrail pattern (`aafter_agent`).

| # | Removed / Changed | Resolution |
|---|---|---|
| 1 | Remove `customer_clocks` (`scan_times`) anchor from `propose_*` (§3.2.2) | `propose_*` time grounding relies on `parse_time(status="valid")`, `needs_confirmation` rejection, `ToolRules` ISO-in-request check, live DB `ProposalValidator`, and mandatory card confirmation |
| 2 | Remove all Vietnamese NLP text scanners from `guard/validator.py` & `guard/clocks.py` (§3.3.4) | Delete `_claim_kinds`, `_card_talk_clauses`, `false_availability` phrase rules, `unknown_time`, `wrong_service`, `taken_mentioned`, `scan_times`, `scan_day_offsets`, `scan_weekdays`. Keep only pure numeric/technical Layer 1 checks (`empty`, `foreign_script`, `repeat`, `machine_timestamp`, `unknown_price`/`machine_price` via `scan_money`, `missing_phone`/`phone_not_allowed`, `bad_tool_call`) |
| 3 | Add Layer 2 Conditional LLM Truth Verifier in `ReplyGuardMiddleware.aafter_agent` (§3.3.4) | LangChain v1 standard `@hook_config(can_jump_to=["model"])` on `aafter_agent` (`langchain==1.4.6` `factory.py:1872-1895`; exit cleanly to `END` without `jump_to="end"`). Runs ONLY on turns touching booking/availability (`appointment_task` / `propose_*` / pending / decision); 0 calls on pure greeting/price/shop-hours turns. Checks `claims_completed`, `claims_card_missing` (with 1-round `propose_*` rewrite exception), and `false_availability` against DB truth; fail-closed to `grounded_fallback` on error/timeout or 2nd failure |
| 4 | Spec frozen at **v1.12** | All sections §1–§5 updated with zero stale NLP text-scan references |

## 18. Changes in v1.13 (Post-v1.12 Live Mockup Refinements & Review Notes — 2026-12-02)

Source: [../2026-12-02-spec-v112-option-b-mockup-report.md](../2026-12-02-spec-v112-option-b-mockup-report.md) (**23/23 Part A PASS; 7/8 live cards/queue, 0/10 [0.0%] fallback, 1 guard rewrite, 87 calls [76 Orch+Sub + 11 Verifier], \$0.13085 [Verifier \$0.00781 / avg 1.78 s]; 10/10 direct Truth Verifier calibration**).

| # | Finding from v1.12 live mockup | Refinement / Note for Review |
|---|---|---|
| 1 | **`langchain==1.4.6` `aafter_agent` self-loop trap** (`langchain/agents/factory.py:1872-1895`): inside `aafter_agent`, `end_destination` points to `exit_node` (the `after_agent` node itself), whereas `default_destination = END` | Updated §3.3.3, §3.3.4, §5, §17: declare **`@hook_config(can_jump_to=["model"])` ONLY** (never `"end"`). Return `None` or `{"messages": [AIMessage(id=last.id, content=...)]}` (without `jump_to`, replacing `last` in-place via `add_messages`) to exit cleanly to `END`, and `{"messages": [HumanMessage(...)], "jump_to": "model"}` to rewrite. Verified live in Case 13 with 0 self-loop |
| 2 | **Case 8 single-trial LLM variance (`7/8` vs v1.10 `8/8`)**: with identical prompts and identical `appointment_task` outputs, `gpt-5.4-mini` saw `hold_slot -> {"error": "slot_unavailable", "availability": {"asked_status": "yours", ...}}` and stochastically offered nearby slots instead of calling `propose_move` alongside `propose_cancel` | Hardened §3.1: when `asked_status == "yours"`, `hold_slot` explicitly includes `"blocked_by_own_appointment": True` plus a concise `"note"` instructing Orchestrator to still call `propose_book`/`propose_move` alongside `propose_cancel`/`propose_move` if the customer is freeing that blocking booking in the same turn |
| 3 | **Measured Verifier cost & latency** (replacing prior rough estimate in §3.3.4) | Recorded actual Azure `gpt-5.4-mini` measurements: **`1.59–1.97 s` (avg `1.78 s`)**, **`\$0.00071`/call (~18 VND)**, **6.0%** of 8-case total cost (`\$0.00781 / \$0.13085`), and **10/10** on direct calibration (4/4 real v1.10 bad drafts + 3/3 regex-evading traps + 0/3 false positives on natural Vietnamese) |
| 4 | **Review nuance (Case 13 queued-item wording)**: Verifier flagged *"Lịch gội sấy đã được xếp nối tiếp sang Thứ Hai 30/11, 4 giờ chiều."* as `claims_completed` because *"đề xuất/yêu cầu"* was omitted, even though `DB_STATE.pending_card.queued` contained that move | Documented in §3.3.4 Rule 1 as an explicit review choice: keep strict (1 clean rewrite, zero ambiguity for elderly users) vs add 1 line allowing queued-item descriptions when matched in `DB_STATE.pending_card.queued` |

## 19. Changes in v1.14 (FROZEN — Remove Custom `ReplyGuardMiddleware`; Standard LangGraph `verify_reply` Node, 2026-12-04)

Owner architectural decision: eliminate custom `ReplyGuardMiddleware` (`AgentMiddleware` / `aafter_agent`) and the legacy `guard/` machinery (~1,670 lines: `validator.py`, `planner.py`, `clocks.py`, `results.py`) in favor of a single standard LangGraph node (`verify_reply`) on `SalonGraph`, keeping the exact same truth guarantees with drastically less custom code and zero `aafter_agent` hook quirks.

| # | Removed / Changed | Resolution |
|---|---|---|
| 1 | Delete custom `ReplyGuardMiddleware` (`orchestrator/middleware/reply_guard.py`) | Replaced by standard LangGraph node `verify_reply` in `app/agents/salon/orchestrator/verify.py` (~140 lines) wired on `SalonGraph`: `orchestrator -> verify_reply` with `add_conditional_edges("verify_reply", _after_verify, {"retry": "orchestrator", "done": "prepare_approval"})`. Permanently eliminates the `langchain==1.4.6` `aafter_agent` self-loop trap and removes `RemoveMessage` gymnastics (`SalonGraphState.messages: list` uses snapshot replacement) |
| 2 | Delete legacy `guard/` modules (`guard/validator.py`, `guard/planner.py`, `guard/clocks.py`, `guard/results.py` — ~1,670 lines) and their obsolete test files | Move lightweight artifact readers (`current_artifacts`, `recent_artifacts`, `artifact_facts`) to `app/agents/salon/shared/artifacts.py` (~65 lines). Slim `app/agents/salon/guard/templates.py` (~100 lines, zero internal `guard/` imports) to `short_label`, `button_reply` (incl. `PromotionFailure`), `BUTTON_STALE_REPLY`, `GENERIC_FALLBACK`, `FIELD_QUESTION`, and `card_fallback_reply` |
| 3 | Unify non-NLP checks + Conditional LLM Truth Verifier in `verify_reply` (§3.3.4) | Step 0 short-circuits `salon_source == "code"`; Step 1 runs pure-Python 0-regex `empty`, `bad_tool_call`, `machine_timestamp`, and `scan_money` VND `unknown_price` check; Step 2 runs Conditional LLM Truth Verifier (`gpt-5.4-mini`, `timeout=8s`, `RateLimitService`-budgeted, fail-closed) only on booking/availability turns; Step 3 strips rejected draft/`invalid_tool_calls`/`VERIFY_HINT_MARK`, allows max 1 retry loop (`verify_retries: 0 -> 1`, preserved by `TurnStartMiddleware` when `verify_retries >= 1`), and falls back to `card_fallback_reply` on 2nd failure or infra error |
| 4 | Unify code-fallback path across `ContentFilterMiddleware`, `HistorySummaryMiddleware`, and `turn/run.py::_fallback` | All three share `code_fallback_reply(db, holder, state, context)` in `orchestrator/verify.py` (calling `card_fallback_reply`, including `dropped_notices` & Option B notice) with zero `reply_guard.py` dependency |
| 5 | Spec frozen at **v1.14** | All sections §1–§5 updated with zero stale `ReplyGuardMiddleware`, `aafter_agent`, `guard/validator.py`, `guard/planner.py`, `guard/clocks.py`, `guard/results.py`, or `grounded_fallback` references |
