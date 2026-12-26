# MongoDB Single Source of Truth for Booking State (Approach 2 + Option A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` or `superpowers:subagent-driven-development`. Per user instruction, **stop before running `pytest` and live Azure `eval`** to ask the user's permission; run only static checks (`ruff check`, `py_compile`, AST checks) and code review until approved.

**Goal:** Eliminate duplicated booking state from LangGraph checkpoints by making MongoDB (`proposals`, `appointments`, `salon_turns`) the 100% single source of truth — including `retime_revision` on `proposals` — while removing all 3 import cycles (3.2), all `.repo.`/`.repository.` bypasses (3.3), and untyped booking state dicts (3.4).

**Architecture:** Preserve Orchestrator + 3 subagents (`appointment`, `service`, `shop_info`), prompts, tool JSON schemas, Write Fence, and frontend verbatim. Replace `booking/lifecycle.py` (1,122 lines) + `booking/controller.py` (169 lines) with focused `booking/contracts.py`, `booking/queue.py` (2-pass idempotent queue promotion), and `booking/submit.py`. Move `TurnLedger` to `shared/ledger.py` for a strict 1-way DAG (`turn → orchestrator → booking/subagents/guard/memory → shared`).

**Tech Stack:** Python 3.12, FastAPI, Motor/PyMongo (MongoDB transactions), Pydantic v2, LangGraph (`MongoDBSaver` with `JsonPlusSerializer(allowed_msgpack_modules=None)`), Ruff.

**Spec:** `docs/superpowers/specs/2026-12-13-mongo-single-source-booking-state-design.md`

## Global Constraints
- Keep Orchestrator + 3 subagents (`appointment`, `service`, `shop_info`), prompts, tool schemas, and frontend unchanged.
- Zero regexes in `app/agents/salon/**/*.py` and `app/services/service_catalog.py` (`tests/test_regex_budget.py`).
- Write Fence (`tests/test_write_fence.py`): ONLY `orchestrator/decide.py` may call `ProposalService(db).approve(...)` (exact receiver string `ProposalService(db)`); ONLY `ProposalService._execute` may call `self.appointments.{create,reschedule,cancel}`; `booking/submit.py` calls `proposals.create_from_intent` / `proposals.append_next_request` and `booking/queue.py` calls `proposals.create_from_intent`.
- Strict checkpoint serializer (`JsonPlusSerializer(allowed_msgpack_modules=None)`): NEVER put custom Pydantic `BaseModel` instances into `SalonState` / `SalonGraphState`; use `TypedDict` + `Literal` JSON primitives only.
- BSON Date invariant: serialize `RetimeRevisionDoc` into MongoDB with `.model_dump()` (Python mode), NEVER `mode="json"`.
- Zero `.repo.` / `.repository.` / `ProposalRepository` / `ConversationThreadRepository` / `AppointmentRepository` / `ServiceRepository` in `app/agents/salon/` (`UserRepository` at `orchestrator/tools.py:277` is the sole documented exception).

## Review Focus
1. **BSON Date vs String in `retime_revision.expires_at`:** Dumping with `mode="json"` silently breaks every Mongo `$gt`/`$lte` query — pinned by Task 1 & Task 5 tests checking raw Mongo doc `isinstance(doc["retime_revision"]["expires_at"], datetime)`.
2. **Already-expired `retime_revision` during a new booking turn:** `consume_active_retime` must require `expires_at > cutoff` and `$type: "object"`, and `active_retime_revision` must require `expires_at > now` even when `turn_id` matches — pinned by Task 1 & Task 5 tests verifying no duplicate Option B notice and no lost drop notice on crash.
3. **Mid-turn `retime_revision` visibility across multi-proposal rounds, `verify_reply`, and `code_fallback_reply`:** `SnapshotHolder(..., turn_id=turn_id)` + `consumed_by_turn_id == turn_id` keep `retime_revision` visible throughout the consuming turn and gone on the next turn — pinned by Task 2, Task 4 & Task 5 tests.
4. **2-pass `promote_next_requests` crash replay with partial failures (`item_A` invalid, `item_B` promoted):** Replay must NOT early-return before persisting `PromotionFailure` to `salon_turns.decision`, must NOT re-insert `item_A` if `item_A` later becomes valid, and must refresh `expires_at = asked_at + 30m` across `change_time` — pinned by Task 3 & Task 5 tests.
5. **Race `not_approvable` when `require_pending=True`:** `apply_decision._write` must NOT persist `not_approvable` to `salon_turns`, and replay in `decision` / `_checkpoint_answer` must render `BUTTON_STALE_REPLY` + `ended_by="stale_button"` — pinned by Task 4 & Task 5 tests.

---

### Task 1: Models, Partial Index, Proposal Repository & Service Layer (3.1 Cách A + 3.3)
**Files:**
- Modify: `app/models/proposal.py`
- Modify: `app/infrastructure/database.py`
- Modify: `app/repositories/proposal.py`
- Modify: `app/services/proposal.py`
- Modify: `app/services/service_catalog.py`
- Modify: `app/services/appointment.py`
- Modify: `app/services/conversation_thread.py`

**Interfaces Produced:**
- `app.models.proposal`: `RetimeMoment`, `RetimeRevisionDoc` (with `.to_context_dict()`), `Proposal.retime_revision: Optional[RetimeRevisionDoc] = None`.
- `app.infrastructure.database`: `idx_proposal_thread_retime` partial index in `PROPOSAL_INDEXES`.
- `app.services.proposal`: `ExpiredDrops(queued_proposals, expired_retimes)`, `ProposalService.{get_live_pending, get_outstanding, get_owned_raw, find_by_commit_turn, find_by_assembly_key, append_next_request, active_retime_revision, expire_and_collect_unreported_drops, mark_drops_reported, resolve_service_names}`, updated `create_from_intent(..., asked_at=None)` (single Mongo transaction with `consume_active_retime`), `supersede(..., retime_revision=None, session=None)`, `mark_failed(..., retime_revision=None, session=None)`.
- `app.services.service_catalog`: `ServiceCatalogService.find_by_ids(ids: Sequence[str]) -> dict[str, Service]`.
- `app.services.appointment`: `AppointmentService.get_by_id(appointment_id: str, *, session=None) -> Optional[Appointment]`.
- `app.services.conversation_thread`: `ConversationThreadService.{owned, open_automatic, touch}`.

- [ ] Add `RetimeMoment`, `RetimeRevisionDoc`, and `Proposal.retime_revision` to `app/models/proposal.py`.
- [ ] Add `idx_proposal_thread_retime` partial index to `PROPOSAL_INDEXES` in `app/infrastructure/database.py`.
- [ ] Extend `ProposalRepository` (`insert(..., session=None)`, `consume_active_retime`, `active_retime_revision`, `unreported_expired_retimes`, `mark_retime_dropped_reported`).
- [ ] Extend `ProposalService`, `ServiceCatalogService`, `AppointmentService`, `ConversationThreadService` with all methods above (zero writes to `self.appointments` outside `ProposalService._execute`).
- [ ] Commit Task 1.

---

### Task 2: Shared Layer (`shared/ledger.py`, `shared/schemas.py`, `shared/context.py`) — Break Cycles (3.2)
**Files:**
- Move: `app/agents/salon/turn/ledger.py` → `app/agents/salon/shared/ledger.py`
- Modify: `app/agents/salon/shared/schemas.py`
- Modify: `app/agents/salon/shared/context.py`
- Modify: `evals/runner.py`
- Modify: `scripts/test_live_10_turns.py`

**Interfaces Produced:**
- `app.agents.salon.shared.ledger`: `LEDGER_COLLECTION`, `EndedBy`, `TurnRecord`, `TurnLedger`.
- `app.agents.salon.shared.schemas`: `PendingView.next_requests: list[dict] = Field(default_factory=list)`.
- `app.agents.salon.shared.context`: `TurnSnapshot.retime_revision: Optional[RetimeRevisionDoc] = None`, `SnapshotHolder(db, user, *, asked_at, thread_id, turn_id=None)`, `load_snapshot(db, user, *, asked_at, thread_id, turn_id=None)`.

- [ ] Move `turn/ledger.py` to `shared/ledger.py` and update `evals/runner.py` + `scripts/test_live_10_turns.py`.
- [ ] Add `next_requests` to `PendingView` and populate it in `pending_view(proposal)`.
- [ ] Add `retime_revision` to `TurnSnapshot`, pass `turn_id` through `SnapshotHolder` / `load_snapshot` calling `proposals.active_retime_revision(..., turn_id=turn_id)` in `asyncio.gather`, and replace `catalog.repo.find_by_ids` with `catalog.find_by_ids`.
- [ ] Commit Task 2.

---

### Task 3: Clean `booking/` Package (`contracts.py`, `queue.py`, `submit.py`) & Delete `controller.py` / `lifecycle.py`
**Files:**
- Modify: `app/agents/salon/booking/contracts.py`
- Create: `app/agents/salon/booking/queue.py`
- Create: `app/agents/salon/booking/submit.py`
- Delete: `app/agents/salon/booking/controller.py`
- Delete: `app/agents/salon/booking/lifecycle.py`

**Interfaces Produced:**
- `app.agents.salon.booking.contracts`: `EntryRoute`, `VerifyRoute`, `DecisionRoute`, `DecisionStatus`, `ApprovalAction`, `ApprovalPayload`, `PromotionResult`, `DecisionResult`, plus existing `QueuedBookingRequest`, `RetimeRevision`, `ProposalInterruptResume`.
- `app.agents.salon.booking.queue`: `day_moment`, `build_retime_revision`, `missing_fields`, `request_key`, `promote_next_requests`, `format_expired_drop_notice`, `evaluate_option_b_drop_notice`.
- `app.agents.salon.booking.submit`: standalone `submit_proposal(db=..., user=..., thread_id=..., turn_id=..., asked_at=..., holder=..., messages=..., kind=..., start_at=None, service_ids=None, target_id=None, lock=None)`.

- [ ] Add single-source typed contracts to `booking/contracts.py`.
- [ ] Implement `booking/queue.py` with 2-pass idempotent `promote_next_requests` (using receiver name `proposals` for `proposals.create_from_intent(...)`).
- [ ] Implement `booking/submit.py` (0 awaits before `lock`, Check 1 via `proposals.get_outstanding`, `shared.artifacts.turn_openers`, receiver `proposals` for `create_from_intent` / `append_next_request`, 0 `.repo.`).
- [ ] Delete `booking/controller.py` and `booking/lifecycle.py`.
- [ ] Commit Task 3.

---

### Task 4: Orchestrator, Turn Runner & Smoke Script Refactor
**Files:**
- Modify: `app/agents/salon/orchestrator/state.py`
- Modify: `app/agents/salon/orchestrator/decide.py`
- Modify: `app/agents/salon/orchestrator/graph.py`
- Modify: `app/agents/salon/orchestrator/verify.py`
- Modify: `app/agents/salon/orchestrator/tools.py`
- Modify: `app/agents/salon/orchestrator/middleware/context.py`
- Modify: `app/agents/salon/turn/run.py`
- Modify: `scripts/smoke_native_booking.py`

- [ ] Strip the 7 removed booking fields from `orchestrator/state.py`; add `dropped_retime_proposal_ids`, `decision_status`, `decision_route` using types from `booking/contracts.py`.
- [ ] Update `orchestrator/decide.py` (keep `ProposalService(db).approve(...)` verbatim; build & pass atomic `RetimeRevisionDoc` in `supersede` and `_record_failure(asked_at=...)`; skip `ledger.set_decision` on `require_pending and outcome == "not_approvable"`; rewrite `decide_and_advance` to return `DecisionResult` using `promote_next_requests`; replace `AppointmentService(db).repo.get_by_id` with `AppointmentService(db).get_by_id`; import `TurnLedger` from `shared.ledger`).
- [ ] Rewrite `orchestrator/graph.py` (`turn_entry` without `reconcile` and preserving `decision_status`/`dropped_*` on `prepare_only=True`; `decision` with clean ledger replay + `decide_and_advance`; `prepare_approval` via `proposals.get_live_pending` + `proposals.resolve_service_names`; conditional edge on `decision_route`).
- [ ] Update `orchestrator/verify.py` (both `verify_reply` & `code_fallback_reply` read `retime_revision` via `ProposalService(db).active_retime_revision(context.user_id, ..., turn_id=context.turn_id)`, `_live_pending` via `ProposalService(db).get_live_pending`, `pending_outcome` from `TurnLedger`, 0 `.repo.`/`ProposalRepository`).
- [ ] Update `orchestrator/tools.py` and `orchestrator/middleware/context.py` to read `retime_revision` and `next_requests` from `TurnSnapshot` (`holder.current()`); drop `_digest`, `previous_digest`, `booking_intent`.
- [ ] Update `turn/run.py` (`SnapshotHolder(..., turn_id=turn_id)`, `_final_answer`, `_fallback`, `_checkpoint_answer` via `promote_next_requests`, `_mark_dropped_reported` with `dropped_retime_proposal_ids`, 0 `.repo.`/`.repository.`/`ProposalRepository`/`ConversationThreadRepository`).
- [ ] Update `scripts/smoke_native_booking.py` to assert `proposal_interrupt_payload` + Mongo proposal `recovery.commit_turn_id`.
- [ ] Commit Task 4.

---

### Task 5: Architecture Fence, Write Fence & Test Suite Updates
**Files:**
- Create: `tests/salon/test_architecture_fence.py`
- Modify: `tests/test_write_fence.py`
- Modify: `tests/test_proposal_service.py`
- Modify: `tests/test_proposal_validator.py`
- Modify: `tests/test_rate_limit.py`
- Modify: `tests/evals/test_runner.py`
- Modify: `tests/salon/turn/test_ledger.py`
- Modify: `tests/salon/shared/test_context.py`
- Modify: `tests/salon/booking/test_contracts.py`
- Delete / Replace: `tests/salon/booking/test_controller.py` & `tests/salon/booking/test_lifecycle.py` → `tests/salon/booking/test_queue.py`
- Modify: `tests/salon/booking/test_submit_proposal.py`
- Modify: `tests/salon/orchestrator/test_decide.py`
- Modify: `tests/salon/orchestrator/test_graph.py`
- Modify: `tests/salon/orchestrator/test_middleware.py`
- Modify: `tests/salon/turn/test_native_booking_flows.py`
- Modify: `tests/salon/turn/test_run.py`

- [ ] Create `tests/salon/test_architecture_fence.py` (AST checks: 0 cycles in `app/agents/salon/`, 0 `.repo.`/`.repository.`, 0 forbidden `*Repository(`).
- [ ] Update `tests/test_write_fence.py` (`ALLOWED` receivers for `booking/submit.py` and `booking/queue.py`).
- [ ] Update all `turn.ledger` imports in tests to `shared.ledger`.
- [ ] Update impacted tests and add comprehensive tests covering every scenario in Spec §4.3 (BSON Date `retime_revision`, checkpoint wipe survival, atomic `create_from_intent` consumption, expired `retime_revision` non-consumption & crash-safe drop notices, multi-proposal same-turn Option B drop-and-tell, 2-pass `promote_next_requests` replay + `PromotionFailure` recovery, `change_time` queue retention, `not_approvable` race, legacy checkpoint compat + `make_serde()` roundtrip).
- [ ] Commit Task 5.

---

### Task 6: Static Checks & Whole-Branch Code Review (STOP BEFORE `pytest` & `eval`)
- [ ] Run `ruff check app/ tests/ evals/ scripts/` and Python AST / `py_compile` verification across all modified files (NO `pytest`, NO `eval`).
- [ ] Dispatch a fresh `research` reviewer to audit the full branch diff against Spec §1–§4.3 and all repo invariants.
- [ ] Fix any valid findings, re-verify `ruff check` = 0 errors, commit cleanly.
- [ ] **STOP AND ASK USER** before running `pytest` and live Azure `eval`.
