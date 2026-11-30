# Design Spec: Direct `propose_*` Tools & Truth-Only Guards (1 Orchestrator + 3 Read-Only Subagents)

- **Date:** 2026-11-30
- **Status:** Ready for user review
- **Supersedes:** `docs/superpowers/specs/2026-11-30-multiop-and-loop-hardening-design.md` (which added process-level call-counting and taint formulas)
- **Builds on:** [2026-11-29-parse-time-and-booking-subagent-design.md](2026-11-29-parse-time-and-booking-subagent-design.md) (retaining pure-Python `parse_time` 1A, `SLOT_MINUTES=15`, `<context>` injection, and zero Vietnamese string-chopping)

---

## 1. Guiding Principle

Separate all system rules strictly into two categories:

1. **Truth & Safety Guards (KEEP):**
   - Subagents are strictly read-only; no tool ever writes to `appointments` directly (Write Fence preserved: only `booking/lifecycle.py` creates proposals and `orchestrator/decide.py` approves them).
   - Never fabricate DB facts: every `propose_*` call verifies services, target ownership/status, slot availability, 15-minute grid, shop hours, and exact (non-approximate) customer times against MongoDB + current-turn tool results right at call time.
   - Never claim a booking/move/cancel succeeded before an approved DB decision (`ungrounded_booking_claim`), never invent prices (`unknown_price`), times (`unknown_time`), or services (`wrong_service`).
   - Outer infrastructure safety ceilings remain intact (`ModelCallLimitMiddleware`, `DomainToolCallLimitMiddleware`, timeouts, rate limits).

2. **Process Micromanagement Rules (REMOVE / LOOSEN):**
   - Remove `operation_id` (`op1..op3`), `appointment_task.action`, and `service_task.purpose`.
   - Remove `same_agent_twice_in_round`, any per-call success counting (`duplicate_task_call`), and `"MUST ... FIRST"` ordering mandates in prompts.
   - Remove `TurnOutcomeDict` / `BookingMutationDict` / `TurnCommitMiddleware` / 3-pass `_TurnFacts` taint accounting — Orchestrator calls `propose_*` directly in its agent loop, sees immediate truth outcomes, and returns a plain Vietnamese reply.
   - Remove `machine_time` hard rejection in `validator.py` (no forced awkward rewrites when the model writes `"3:15"`).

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
   │                                        resolve_target(iso?, service_id?, service_query?),
   │                                        list_my_appointments
   ├── Proposal Assembly Tools (truth-checked immediately against DB + current turn):
   │     ├── propose_book(start_at, service_ids, note)
   │     ├── propose_move(target_id, start_at, service_ids)
   │     └── propose_cancel(target_id)
   │         └─► lifecycle.submit_proposal(...) [serialized by per-turn asyncio.Lock]
   │               • 1st valid propose_* in turn → creates pending Proposal #1 (Card #1)
   │               • 2nd+ valid propose_* in turn → appends to Proposal #1's recovery.next_requests
   │               • Invalid fact / taken slot / pending from prior turn → immediate structured error
   ├── Control Tools (unchanged):
   │     ├── decide_pending(label, aside, change, reason)
   │     └── remember_address(address)
   └── Final Vietnamese AIMessage
         ▼
   ReplyGuardMiddleware (Truth-Only Validator + Content Filter)
         ▼
   SalonGraph prepare_approval → approval_gate (Card #1, one card at a time — Option ①)
         ▼
   Customer approves/rejects Card #1 → lifecycle.py auto-promotes next_requests[0] → Card #2 ...
```

---

## 3. Component Design

### 3.1 Simplified Subagent Interface (`orchestrator/tools.py` & `subagents/`)

1. **Back to 1-arg read-only subagent tools (strict-safe JSON schema, no defaults):**
   - `service_task(request: str)` — drop `purpose` and `operation_id`.
   - `appointment_task(request: str)` — drop `action` and `operation_id`.
   - `shop_info_task(request: str)` — unchanged.
   - In `subagents/dispatch.py`: remove `AppointmentAction`, `ServicePurpose`, `OperationId`, and their fields from `RunContext`, `run_subagent`, `artifact`, and `content`. Keep `<context>` rendering (`render_context(..., audience=spec.name)`), `hold_slot` `slot_unavailable` availability preservation, and `ToolMessage.status = "error"` strictly on infra errors.

2. **`resolve_target` gains `service_query` (`app/agents/salon/subagents/appointment/tools.py`):**
   - Signature: `resolve_target(selected_iso: str | None, selected_service_id: str | None, service_query: str | None)`.
   - When `service_query` is provided (and `selected_service_id` is None):
     - Calls `ServiceCatalogService(db).search(service_query)` directly inside Python.
     - If 0 services match → returns `target=None, candidates=[], applied_filters=[..., "service_query"], service_matches=[], all_upcoming=[...]` (never silently picks `unique`).
     - If >1 services match → returns `target=None, candidates=[], applied_filters=[..., "service_query"], service_matches=[{"id": ..., "name": ...}, ...], all_upcoming=[...]`.
     - If exactly 1 service matches → uses its `service.id` in the existing AND-filter alongside `selected_iso` (if also provided).
   - Enables the Orchestrator to resolve *"lịch sơn gel của khách"* or *"lịch sơn gel lúc 4 giờ chiều mai"* in **one** `appointment_task` call without needing a 2-hop `service_task` call, and eliminates spurious `asked_price=True` leaks on cancel/move turns.

3. **Targeted Truth Fixes in Subagent Prompts (all pure English, zero Vietnamese diacritics):**
   - `shop_info/prompt.py`: forbid inferring appointment slot availability from shop status (*"Report only opening hours, closed days, and current shop status; never claim or guess whether appointment slots are available."*). Quote verified times using the tool's spoken Vietnamese text.
   - `appointment/prompt.py`:
     - Simplify by removing all `Action:` / `operation_id` / `service_task` 2-hop instructions; keep `parse_time` `purpose` (`booking_slot` / `inquiry` / `target_booking`), `resolve_target` (passing `service_query` when the customer names a service on an existing booking), `hold_slot`, and `find_free_slots`.
     - For availability inquiries (`purpose="inquiry"`) where `find_free_slots` returns `asked_status="off_grid"` with verified nearby slots, finish **`status="ok"`** (preserving `"offer the verified nearby slots returned by the tool"` for `test_prompts.py`), while keeping `status="need_info"` when attempting to book/move onto an off-grid or approximate slot.
     - Quote verified times using the tool's spoken Vietnamese text.
   - `service/prompt.py`: keep clean catalog/price/duration lookup instructions (preserving exact substrings checked by `test_prompts.py:180-183`).

---

### 3.2 Direct `propose_*` Tools on Orchestrator (`orchestrator/tools.py` + `booking/lifecycle.py`)

All three tools are strict-safe (`required == properties`, no defaults) and route every MongoDB proposal write through `app/agents/salon/booking/lifecycle.py` so **`tests/test_write_fence.py` remains 100% intact**.

#### Tool Schemas
1. `propose_book(start_at: str, service_ids: list[str], note: str | None)`
   - Creates (or queues) a booking proposal. `service_ids` may be `[]` when the customer did not specify a service.
2. `propose_move(target_id: str, start_at: str, service_ids: list[str] | None)`
   - Creates (or queues) a reschedule proposal for existing appointment `target_id` to `start_at`. When `service_ids` is `None`, keeps the existing appointment's services; when a non-empty list is provided, replaces them.
3. `propose_cancel(target_id: str)`
   - Creates (or queues) a cancellation proposal for existing appointment `target_id`.

#### Per-Call Truth Checks (executed inside `lifecycle.submit_proposal(...)` under a per-turn `asyncio.Lock`)
1. **No overwriting prior-turn pending proposal:**
   - Query `ProposalRepository(db).outstanding(user_id, thread_id=thread_id)` and normalize expiry.
   - If an outstanding proposal exists AND its `recovery.commit_turn_id != turn_id` (i.e., from an earlier turn, not yet decided via `decide_pending`): refuse immediately with `{"error": "pending_proposal_exists", "proposal_id": ..., "kind": ..., "when": ...}`.
2. **Current-turn time grounding (prevents proposing approximate/unconfirmed/hallucinated times):**
   - For `propose_book` and `propose_move`: verify `start_at` (matched by UTC instant) was returned by a successful `hold_slot` OR `parse_time(status="valid", purpose="booking_slot")` in `state["messages"]` for **this `turn_id`**.
   - Also reject if `parse_time` in this turn returned `status="needs_confirmation"` for that same local `(date, HH:MM)` (blocks sneaking around *"tầm 4 giờ"*).
   - If not verified, refuse with `{"error": "unverified_time", "hint": "Validate the exact slot with appointment_task before proposing."}`.
3. **Current-turn target grounding (prevents cancelling/moving a mismatched booking as in Case 2 & Case 3):**
   - For `propose_cancel` and `propose_move`: verify `target_id` exists in MongoDB, belongs to `user`, has `status == "booked"`, and is in the future.
   - Additionally, verify `target_id` was explicitly returned by `appointment_task` in this turn (either `resolve_target` returned `target == target_id` or `list_my_appointments` returned `id == target_id` when no `resolve_target` mismatch occurred). If not, refuse with `{"error": "unverified_target", "hint": "Resolve the exact appointment with appointment_task before proposing."}`.
   - For `propose_move`, also reject if `_utc_key(start_at) == _utc_key(target.start_at)` (`{"error": "same_time"}`).
4. **DB service verification:**
   - Verify every ID in `service_ids` exists in `ServiceCatalogService(db)`. If unknown, refuse with `{"error": "unknown_service", "service_ids": [...]}`.
5. **Same-turn collision checks (against Proposal #1 and any queued items already created in this turn):**
   - Reject if `target_id` is already targeted by an earlier `propose_cancel` or `propose_move` in this turn (`{"error": "duplicate_target"}`).
   - Reject if `_utc_key(start_at)` is already held by an earlier `propose_book` or `propose_move` in this turn (`{"error": "duplicate_slot"}`).
6. **Live MongoDB `ProposalValidator` check:**
   - Build a `QueuedBookingRequest` candidate and run `ProposalValidator(db).validate(user, candidate, asked_at=asked_at)`.
   - If `status == "invalid"` (e.g., `slot_taken`, `outside_hours`, `off_grid`, `past_time`, `target_not_found`, or `slot_taken` because `start_at` is occupied by an appointment whose cancel proposal in this turn is not yet approved!):
     - Return `{"error": reason, "details": checked, "occupied_by_pending_cancel": <bool>}` directly to the Orchestrator!
     - If `slot_taken`, include spoken Vietnamese nearby alternatives from `AppointmentService(db).find_free_slots(...)` so the Orchestrator can offer real options immediately without another tool round.
7. **Proposal #1 vs Queued Proposal #2+ (Option ① — One Card at a Time, Parallel-Safe):**
   - **Why plain `ToolMessage` (no parallel `Command` write to `booking_intent`):** In LangGraph `ToolNode`, two parallel tool calls returning `Command(update={"booking_intent": ...})` on a non-reducer state key raise `InvalidUpdateError`. Instead, `propose_*` persists durably to MongoDB under the per-turn `asyncio.Lock` and returns a plain `ToolMessage` (with structured `artifact`); `ReplyGuardMiddleware` / `prepare_approval` syncs `booking_intent` and `booking_commit_result` once sequentially from the live MongoDB proposal after the tool round completes.
   - **No proposal created in this turn yet:**
     - Call `self.proposals.create_from_intent(user, thread_id=thread_id, intent=candidate, validated=checked, recovery=...)` (with `commit_turn_id=turn_id` and `next_requests=[]`), mark `holder.mark_stale()`, and return `ToolMessage(content=json.dumps({"status": "proposed", "proposal_id": str(proposal.id), "kind": kind, "when": spoken, "services": service_names}), artifact={"turn_id": turn_id, "domain": "proposal", "status": "proposed", "proposal_id": str(proposal.id), "kind": kind, "at": moment, "service_ids": service_ids, "target_id": target_id})`.
   - **Proposal #1 already exists from this turn:**
     - Append `candidate` to Proposal #1's `recovery.request.next_requests` in MongoDB via a new `ProposalRepository.append_next_request(user_id, proposal_id, queued_request, thread_id=thread_id)` helper (atomic `$push` gated on `status == "pending"` and `recovery.commit_turn_id == turn_id`).
     - Return `ToolMessage(content=json.dumps({"status": "queued", "position": len(next_requests) + 1, "after_proposal_id": str(existing.id), "kind": kind, "when": spoken, "services": service_names}), artifact={"turn_id": turn_id, "domain": "proposal", "status": "queued", "after_proposal_id": str(existing.id), "kind": kind, "at": moment, "service_ids": service_ids, "target_id": target_id})`.
   - **State sync & promotion on approval/rejection:** When the Orchestrator finishes the turn, `ReplyGuardMiddleware` (at `jump_to="end"`) / `prepare_approval` syncs `booking_intent` from MongoDB's live proposal (including its `recovery.request.next_requests`) and `booking_committed_turn_id = turn_id`. Existing `_Lifecycle.advance()` (`lifecycle.py:165-173`) already reads `current.recovery.request["next_requests"]`, re-validates `next_requests[0]` against fresh MongoDB via `ProposalValidator`, and promotes it into Card #2 automatically when the customer approves or rejects Card #1!

---

### 3.3 Removing Process Micromanagement & Simplifying Middleware

1. **`app/agents/salon/orchestrator/agent.py`:**
   - Remove `response_format=ToolStrategy(TurnOutcomeDict)` — Orchestrator returns a plain Vietnamese `AIMessage` directly once its agent loop finishes!
   - Keep `ModelCallLimitMiddleware` and `DomainToolCallLimitMiddleware` (outer safety ceilings).

2. **`app/agents/salon/orchestrator/middleware/tool_rules.py`:**
   - **Remove** `same_agent_twice_in_round` for subagent task tools (`appointment_task`, `service_task`, `shop_info_task`) and `propose_*` tools.
   - Keep **only** safety/truth tool rules:
     - `rewrite_tool_forbidden`: during a `ReplyGuard` rewrite (`guard_rewrites >= 1`), only `decide_pending` (when `must_decide_pending`) is allowed — no new lookups or proposals during rewrite.
     - `bad_args`: strict Pydantic schema validation (`schema.model_validate(args, strict=True)`) + non-blank `request` on subagent tasks.
     - `no_pending` / `already_decided` on `decide_pending` (including preventing two `decide_pending` calls in the same round).
     - `retry_exhausted`: stop calling a subagent after 2 infrastructure errors (`status="error"`) in the same turn.
   - Do **not** add `duplicate_task_call` or any success-call counter.

3. **`app/agents/salon/orchestrator/middleware/turn_commit.py` & `booking/contracts.py` / `booking/controller.py`:**
   - Remove `TurnCommitMiddleware` (move its 15-line `content_filter` check into `ReplyGuardMiddleware`).
   - Remove `BookingMutationDict`, `BookingDecisionDict`, `TurnOutcomeDict`, and the 550-line `_TurnFacts` + `BookingIntentController.commit()` machinery.
   - Keep `QueuedBookingRequest`, `ProposalInterruptResume`, and the lightweight lifecycle helpers in `booking/controller.py` (`start_turn`, `missing`, `acknowledge`, `after_decision`, `apply_invalidations`) used by `lifecycle.py`, `decide.py`, and `graph.py`.
   - Update `app/agents/salon/shared/tool_names.py` (`CONTROL_TOOLS` includes `propose_book`, `propose_move`, `propose_cancel`).

4. **Truth-Only `ReplyGuardMiddleware` & `guard/` (`reply_guard.py`, `results.py`, `validator.py`):**
   - `ReplyGuardMiddleware.aafter_model`:
     - Reads plain `AIMessage` text directly (`last = state["messages"][-1]`) instead of `state.get("structured_response")`.
     - Handles `content_filter` cleanly (`force_end=True` -> grounded fallback).
     - Runs `validate(text, plan, results)`.
   - `guard/results.py`:
     - `artifact_facts` also projects `domain == "proposal"` artifacts:
       - `status == "proposed"` -> `ProposalFact(proposal_id, proposal_kind, at, service_ids)`
       - `status == "queued"` -> `TimeFact(role="asked", moment=at)` + registers queued `service_ids` in `_turn_service_ids` (without `asked_price=True`) so the Orchestrator can freely mention queued Card #2's time and service!
     - Add `cancel_proposal_service_ids(snapshot, *, at, target_id=None)` and use it in `_turn_service_ids` and `validator.py` so naming the cancelled appointment's own verified service on pending/proposal turns (Turn T and Turn T+1) never triggers `wrong_service` or `ungrounded_booking_claim`.
   - `guard/validator.py`:
     - **Keep truth guards:** `ungrounded_booking_claim`, `unknown_time`, `unknown_price`, `wrong_service`, `taken_mentioned`, `missing_phone`, `phone_not_allowed`, `empty`, `foreign_script`, `repeat`.
     - **Remove style/process guard:** remove `machine_time` hard rejection (keep `strip_tool_text` cleanup and prompt guidance for spoken Vietnamese, without forcing an LLM rewrite when `"3:15"` appears).

5. **`app/agents/salon/orchestrator/prompt.py` (`ORCHESTRATOR_PROMPT`, pure English):**
   - Remove all `TurnOutcomeDict` / `BookingMutationDict` / `transition` / `operation_id` / `purpose` / `action` / `"MUST ... FIRST"` rules.
   - Replace with a short, crisp agent-loop guide:
     - Call `appointment_task`, `service_task`, and `shop_info_task` as needed (in parallel or sequentially) to gather facts for every request in the customer's message.
     - Once a request has verified details, call `propose_book`, `propose_move`, or `propose_cancel`. The tool checks DB availability and creates Card #1 (or queues follow-up cards to show one by one after Card #1 is confirmed). If a `propose_*` tool returns an error (e.g., `slot_taken`, `pending_proposal_exists`), report the real reason and alternatives honestly.
     - Never claim a booking, move, or cancellation is completed until a DB-backed approval happens (`decide_pending` or button confirmation). When a proposal is pending, invite the customer to confirm on the card; mention any queued follow-up requests in a separate sentence as next steps after confirmation.
     - Preserve all `test_prompts.py` invariants (pure English, zero Vietnamese diacritics, zero forbidden address words, single `remember_address` bullet, `"Prices are ranges"`).

---

## 4. Walkthrough Verification Against Key Scenarios

1. **User's Multi-Op Example (*"Hủy lịch sơn gel, dời cắt tóc sang 3h"*, where 15:00 is currently occupied by the gel booking A):**
   - Round 1: `appointment_task("find customer's sơn gel booking")` + `appointment_task("find customer's cắt tóc booking and check 3 pm")` (parallel, 0 `op_id`, `resolve_target` uses `service_query`).
   - Round 2: `propose_cancel(target_id=A)` → `{"status": "proposed", ...}` (Card #1 created); `propose_move(target_id=B, start_at=15:00)` → `{"error": "slot_taken", "occupied_by_pending_cancel": True, ...}`.
   - Round 3: Orchestrator writes a natural Vietnamese reply asking to confirm cancelling A first, noting 3 pm is currently held by A so once confirmed it can move B there. Passes Truth Guards on the first try!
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
   - `propose_move(appt_9am, 15:00)` creates pending Card #1; `ReplyGuard` (`ungrounded_booking_claim`) blocks any premature *"đã dời"* phrasing until approved.

---

## 5. Verification Plan

1. **Unit & Integration Tests (0 Azure calls, sequential pytest):**
   - `tests/test_write_fence.py`: verify Write Fence remains 100% intact.
   - `tests/salon/subagents/test_appointment.py`: verify `resolve_target(service_query=...)` for single match, 0 match, ambiguous match, and AND-filter with `selected_iso`.
   - `tests/salon/booking/test_lifecycle.py` & new `test_propose_tools.py`: verify `propose_book`, `propose_move`, `propose_cancel` truth checks (unverified time, approximate time blocked, unverified target, unknown service, slot taken / `occupied_by_pending_cancel`, duplicate target/slot, prior-turn pending blocked, parallel `propose_*` serialized cleanly into Card #1 + `next_requests` + auto-promotion on approve/reject).
   - `tests/salon/orchestrator/test_tool_rules.py`, `test_middleware.py`, `test_graph.py`: verify `same_agent_twice_in_round` removed for tasks/propose tools, plain-text `ReplyGuardMiddleware`, `content_filter`, and schema strictness (`required == properties`, no defaults).
   - `tests/salon/guard/test_results.py`, `test_validator.py`: verify `machine_time` no longer hard-rejects, cancel-proposal service grounding on Turn T and Turn T+1, and queued proposal times/services accepted.
   - `tests/salon/turn/test_run.py`, `test_native_booking_flows.py`, `tests/salon/test_prompts.py`, `tests/test_socketio_chat.py`: full 8-suite sequential regression + `ruff check` 0 errors.
2. **Live Server Acceptance (after all unit/integration tests pass):**
   - Re-run all 7 live cases through the real FastAPI + Socket.IO server (`http://127.0.0.1:8000`) to verify both correctness and latency improvements.
