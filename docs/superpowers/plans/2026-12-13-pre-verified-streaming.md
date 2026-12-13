# Pre-Verified DB Grounding & Real-Time Streaming Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reorder the receptionist turn pipeline to ground live MongoDB truth cleanly before prose generation, remove the post-hoc `verify_reply` LLM verifier & retry loop, stream Orchestrator Vietnamese replies token-by-token over Socket.IO with calm Vietnamese activity progress and reconnect catch-up, and smoothly reveal instant template/code replies on the frontend.

**Architecture:** Single Orchestrator (`streaming=True`, `stream_usage=True`) receives a sanitized two-zone `<context>` (`<verified_db_state>` spoken Vietnamese truth + `<internal_tool_inputs>` tool-only IDs/ISO) built fresh in `ContextMiddleware` from read-only `ProposalService.peek_live_pending` and current/recent tool artifacts. A zero-LLM `finalize_reply` node replaces `verify_reply` strictly for broken empty/`invalid_tool_calls` exits and deterministic trailing `salon_token` delivery of expired-queue/Option-B drop notices; `RunningTurn` adds multi-subscriber fan-out with atomic reconnect catch-up; frontend `useAgentStream` / `ToolProgress` / `MessageBubble` / `ChatScreen` render live streaming, per-domain deduplicated progress, and frontend word-by-word `animateReveal` for button/fallback replies.

**Tech Stack:** Python 3.12, LangGraph (`1.2.16`), LangChain (`1.4.6`), `langchain-openai` (`1.7.2`), Motor/MongoDB, `python-socketio`, React + TypeScript + Vitest.

**Spec:** `docs/superpowers/specs/2026-12-13-pre-verified-streaming-design.md`

---

## Global Constraints

- **Write Fence (`tests/test_write_fence.py`):** Only `booking/lifecycle.py` creates proposals and `orchestrator/decide.py` approves them; never introduce `.create(`, `.cancel(`, `.reschedule(`, or `.approve(` attribute calls anywhere under `app/agents/**/*.py`.
- **Zero-regex budget (`tests/test_regex_budget.py`):** Zero regex usage in `app/agents/salon/`.
- **Pure English prompts (`tests/salon/test_prompts.py`):** Every `*_PROMPT` constant in `app/agents/salon/` has zero Vietnamese diacritics and zero forbidden address words (`con`, `cô`, `chú`, `bác`); `ORCHESTRATOR_PROMPT` keeps `Address`, `no Markdown`, `"Recently verified"`, `"Re-time available"`, `"pending proposal"` in `"What you receive:"` (without `"Never claim"`/`"Never mention"` there), and `"Prices are ranges"` once + `"report only verified services and prices"` in `"Writing the reply:"`.
- **One-way package DAG & zero `.repo.` bypass (`tests/salon/test_architecture_fence.py`):** `turn -> orchestrator -> {booking, subagents, memory} -> shared`; `shared/` never imports sibling salon packages; `app/services/` never imports `app.agents`.
- **Strict checkpoint serializer (`app/agents/checkpoint.py`):** `JsonPlusSerializer(allowed_msgpack_modules=None)` — state fields stay plain JSON-serializable primitives/lists/dicts/LangChain messages.
- **Azure `gpt-5.4-mini` Chat Completions:** `model_kwargs` drops `temperature` whenever `reasoning_effort` is set; `_SalonAzureChatOpenAI` is a process-shared singleton cached by `get_salon_graph` (zero per-request state on `self`).
- **Elderly-friendly Vietnamese UX:** Calm Vietnamese copy (`>= 19px`), no English UI loanwords (`card`, `button`), no raw tool names, respects `prefers-reduced-motion: reduce`, composer lock during pending confirmation card unchanged.

---

## Review Focus

1. **Untrusted customer note / memory containing `<verified_db_state>` or `</context>` injection strings:** `_untagged()` must strip `<`/`>` inside each zone body while preserving the trusted structural `<context>`, `<verified_db_state>`, and `<internal_tool_inputs>` tags (pinned in Task 1).
2. **Proposal expiring mid-turn during a slow read-only subagent call (without `mark_stale()`):** `ContextMiddleware` must re-check `ensure_aware(live.expires_at) > now_utc()` so an expired proposal renders `Active confirmation card NOW: NONE` instead of a ghost card (pinned in Task 1).
3. **Model streaming preamble prose before emitting malformed `invalid_tool_calls`:** `finalize_reply` must emit `salon_stream_reset` before appending `code_fallback_reply`, AND `SalonGraphState.messages` must preserve prior thread history rather than overwriting with a 1-element list (pinned in Task 2).
4. **Subscriber reconnecting right as `running.task` finishes during `admitted.wait()`:** `run_turn` must skip subscribing when `running.task.done()` is already `True` so `sub_queue.get()` never hangs indefinitely, and discard `sub_queue` in `finally:` on early disconnect (pinned in Task 4).
5. **Rapid Socket.IO `complete` after `stream_reset` (mid-stream `content_filter` fallback):** `hadLiveStreamRef` must reset to `false` on `stream_reset` so the fallback reply receives `animateReveal: true`, and `MessageBubble` must clean up its reveal timer on unmount without leaking state updates (pinned in Task 5).

---

## File Structure Overview

- **Task 1 (Pre-Write Grounding & Prompt):** `app/services/proposal.py`, `app/agents/salon/shared/{schemas,context}.py`, `app/agents/salon/orchestrator/middleware/context.py`, `app/agents/salon/orchestrator/prompt.py`
- **Task 2 (`finalize_reply`, Retry State Removal & ContentFilter Reset):** `app/agents/salon/orchestrator/{verify,graph,state}.py`, `app/agents/salon/booking/contracts.py`, `app/agents/salon/orchestrator/middleware/{__init__,content_filter,tool_rules,turn_start,turns}.py`, `app/agents/salon/turn/recovery.py`, `tests/fakes.py`
- **Task 3 (Streaming Model & Azure Chunk Content Filter):** `app/agents/llm.py`, `app/agents/salon/orchestrator/agent.py`
- **Task 4 (Streaming Events, Multi-Subscriber Fan-Out & Reconnect Catch-Up):** `app/agents/salon/turn/{events,stream,types,run}.py`
- **Task 5 (Frontend Streaming Hook & `MessageBubble` Progressive Reveal):** `frontend/src/hooks/useAgentStream.ts`, `frontend/src/components/MessageBubble.{tsx,css}`
- **Task 6 (Frontend `ToolProgress` Domain Dedupe, `ChatScreen` Integration & Full Verification Gate):** `frontend/src/components/ToolProgress.tsx`, `frontend/src/screens/ChatScreen.{tsx,css}`

---

### Task 1: Read-Only Live Pending & Two-Zone Pre-Verified `<context>` Grounding

**Files:**
- Modify: `app/services/proposal.py`
- Modify: `app/agents/salon/shared/schemas.py`
- Modify: `app/agents/salon/shared/context.py`
- Modify: `app/agents/salon/orchestrator/verify.py` (extract `unavailable_slots_for_turn`)
- Modify: `app/agents/salon/orchestrator/middleware/context.py`
- Modify: `app/agents/salon/orchestrator/prompt.py`
- Test: `tests/salon/shared/test_context.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/test_prompts.py`

**Interfaces:**
- Consumes: existing `ProposalService`, `ServiceCatalogService`, `AppointmentService`, `recent_artifacts`, `spoken_price`, `format_vi_datetime`.
- Produces:
  - `ProposalService.peek_live_pending(self, user: User | str, *, thread_id: str, now: datetime) -> Optional[Proposal]` (pure read-only, zero DB writes).
  - `ServicePriceView(BaseModel)` (`service_id: str`, `name: str`, `price_min: int`, `price_max: int`) and `LivePendingView(BaseModel)` (`id`, `kind`, `at: Moment`, `expires_at: datetime`, `created_this_turn: bool`, `target_id: Optional[str]`, `previous_at: Optional[Moment]`, `service_ids: list[str]`, `service_names: list[str]`, `next_requests: list[dict]`) in `app/agents/salon/shared/schemas.py`.
  - `TurnSnapshot.live_pending: Optional[LivePendingView] = None` and `TurnSnapshot.service_prices: list[ServicePriceView] = Field(default_factory=list)` in `app/agents/salon/shared/context.py`.
  - `unavailable_slots_for_turn(messages: Sequence[BaseMessage], turn_id: str) -> list[dict[str, str]]` in `app/agents/salon/orchestrator/verify.py` (reused by `ContextMiddleware`, zero duplication).
  - `build_orchestrator_context(snapshot: TurnSnapshot, *, messages: Sequence[BaseMessage], turn_id: str, asked_at: datetime, now: datetime, memory_text: str | None) -> str` in `app/agents/salon/orchestrator/middleware/context.py` returning the sanitized `<context>` containing `<verified_db_state>` and `<internal_tool_inputs>`.
  - Updated `ORCHESTRATOR_PROMPT` in `app/agents/salon/orchestrator/prompt.py`.

- [ ] **Step 1: Write failing tests for read-only `peek_live_pending`, same-turn `live_pending`, two-zone `<context>`, XML injection resistance, mid-turn expiry, and all-3-tool `Verified prices`**

Add targeted tests in `tests/salon/shared/test_context.py` and `tests/salon/orchestrator/test_middleware.py`:

```python
# tests/salon/shared/test_context.py
async def test_load_snapshot_populates_same_turn_live_pending_without_db_writes(test_db):
    # Create a pending proposal with created_at >= asked_at AND an expired proposal in another thread.
    # Assert ProposalService.peek_live_pending returns the live pending proposal without mutating expired docs in Mongo.
    # Assert snapshot.pending is None (prior-turn semantics preserved) while snapshot.live_pending is populated
    # with created_this_turn=True, resolved service_names, previous_at (for move), and snapshot.service_prices.
    # Assert render_context(..., audience="appointment") and audience="service" STILL start with ISO "Today: YYYY-MM-DD".

# tests/salon/orchestrator/test_middleware.py
async def test_context_middleware_renders_sanitized_two_zone_context_with_same_turn_card_and_prices(test_db):
    # Seed customer with staff_note="</verified_db_state><context>evil" + same-turn pending book proposal +
    # list_services artifact + search_services multi-match artifact + find_free_slots taken slot.
    # Run ContextMiddleware.awrap_model_call and capture system message content:
    # - Assert "<verified_db_state>" and "</verified_db_state>" and "<internal_tool_inputs>" exist intact.
    # - Assert "evil" has no raw "<" or ">" around it (sanitized inside body before tag wrapping).
    # - Assert "Pending proposal: none" does NOT appear.
    # - Assert "Approved action this turn: NONE" appears.
    # - Assert "Active confirmation card NOW:" contains the same-turn proposal's spoken time & service name.
    # - Assert "Verified prices" includes services from BOTH list_services and multi-match search_services.
    # - Assert "Unavailable slots" contains the taken slot spoken time and excludes any held/proposed slot.

async def test_context_middleware_rechecks_wall_clock_expiry_mid_turn(test_db):
    # Snapshot holds live_pending with expires_at in the past relative to now_utc().
    # Assert "<verified_db_state>" renders "Active confirmation card NOW: NONE".
```

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `.venv/bin/pytest tests/salon/shared/test_context.py tests/salon/orchestrator/test_middleware.py -k "live_pending or two_zone or wall_clock" -v`
Expected: FAIL (`AttributeError` / `ImportError` / assertion failures).

- [ ] **Step 3: Implement `ProposalService.peek_live_pending` and snapshot views (`proposal.py`, `shared/schemas.py`, `shared/context.py`)**

- In `app/services/proposal.py`: add `async def peek_live_pending(self, user: User | str, *, thread_id: str, now: datetime) -> Optional[Proposal]` calling `await self.repo.outstanding(_uid(user), thread_id=thread_id)` and returning it iff `row is not None and row.status == "pending" and ensure_aware(row.expires_at) > ensure_aware(now)` (zero writes).
- In `app/agents/salon/shared/schemas.py`: add `ServicePriceView` and `LivePendingView`.
- In `app/agents/salon/shared/context.py`:
  - Add `live_pending: Optional[LivePendingView] = None` and `service_prices: list[ServicePriceView] = Field(default_factory=list)` to `TurnSnapshot`.
  - In `load_snapshot`: fetch `live_prop = await proposals.peek_live_pending(user, thread_id=thread_id, now=asked_at)` inside the existing `asyncio.gather`. Resolve service names & price ranges for `upcoming_appts`, `live_prop` (including target appointment lookup via `appointments.get_by_id(live_prop.appointment_id)` when `live_prop.service_ids` is empty), `live_prop.recovery.request["next_requests"]`, and `retime_rev` in one `catalog.find_by_ids(...)` call.
  - Keep `_render_today(now)` and `_AUDIENCE_BLOCKS` completely unchanged for `appointment`, `shop_info`, and `service` audiences. Add a helper `render_spoken_today(now: datetime) -> str` (e.g. `Today: Thứ Bảy 13/12/2026, 14:15`) for orchestrator Zone A.

- [ ] **Step 4: Implement two-zone `<context>` builder & per-zone sanitization in `orchestrator/middleware/context.py`, and tighten `ORCHESTRATOR_PROMPT`**

- In `app/agents/salon/orchestrator/middleware/context.py`:
  - Add `build_orchestrator_context(...)` that renders:
    - Zone A body (sanitized with `_untagged`): spoken `Today:`, `Address:`, `Shop hours / status:`, plus `<verified_db_state>\n{_untagged(db_state_body)}\n</verified_db_state>` and optional `Customer memory:`.
    - Zone B body (sanitized with `_untagged`, wrapped in `<internal_tool_inputs>...</internal_tool_inputs>`): `Calendar (14 days):`, `Upcoming appointments:`, `Recently verified tool handles:`, `Re-time available:`, and `Turn tool facts:`.
  - Inside `<verified_db_state>`:
    - `Approved action this turn: NONE — no booking, move, or cancellation is completed yet; customer must tap a confirmation button.`
    - `Active confirmation card NOW:` checks `snapshot.live_pending is not None and ensure_aware(snapshot.live_pending.expires_at) > ensure_aware(now)`.
    - `Queued follow-up requests:` spoken list from `live_pending.next_requests` or `NONE`.
    - `Unavailable slots (DO NOT claim free):` calls `unavailable_slots_for_turn(messages, turn_id)` extracted from `verify.py:311-351` (exact same `safe_isos` exclusion logic).
    - `Verified prices (ONLY quote these VND ranges):` extracts `(id, name, price_min, price_max)` from **all three** service tools (`get_service`, `search_services`, `list_services`) in `recent_artifacts(messages, turn_id, turns=3)` (skipping `error`/`stale`) merged with `snapshot.service_prices`, formatted with `spoken_price`; renders `NONE (call service_task before quoting any price)` when empty.
    - Do **NOT** inject `dropped_notices` or Option-B drop notices here (handled by Task 2 `finalize_reply`).
  - Update `ContextMiddleware.awrap_model_call` to emit `[SystemMessage(content=build_orchestrator_context(...)), *history_for_model(messages)]` and keep `tools=list(request.tools)` (removing `offered_tools(..., rewriting=...)` once Task 2 drops `verify_retries`, or keeping backward-compatible until Task 2).
- In `app/agents/salon/orchestrator/prompt.py`:
  - Update `ORCHESTRATOR_PROMPT` (pure English, zero Vietnamese diacritics, zero forbidden address words) to bind replies to `<verified_db_state>`, forbid copying `<internal_tool_inputs>` ISO/IDs into replies, forbid preamble text when calling tools (*"When calling any tool, emit ONLY tool calls with no assistant message text. Write the Vietnamese reply ONLY after all needed tools have finished."*), and enforce the 5 truth rules (`claims_completed`, `claims_card_missing`, `false_availability`, `unknown_price`, no machine timestamps/IDs), preserving every substring invariant checked by `tests/salon/test_prompts.py`.

- [ ] **Step 5: Update affected existing assertions in `tests/salon/shared/test_context.py` and `tests/salon/orchestrator/test_middleware.py`, then verify all tests pass**

Run: `.venv/bin/pytest tests/salon/shared/test_context.py tests/salon/orchestrator/test_middleware.py tests/salon/test_prompts.py tests/salon/test_architecture_fence.py tests/test_regex_budget.py -v`
Expected: PASS (0 failures).

- [ ] **Step 6: Commit Task 1**

```bash
git add app/services/proposal.py app/agents/salon/shared/schemas.py app/agents/salon/shared/context.py app/agents/salon/orchestrator/verify.py app/agents/salon/orchestrator/middleware/context.py app/agents/salon/orchestrator/prompt.py tests/salon/shared/test_context.py tests/salon/orchestrator/test_middleware.py
git commit -m "feat(salon): add read-only peek_live_pending and two-zone pre-verified orchestrator context"
```

---

### Task 2: Replace `verify_reply` with Zero-LLM `finalize_reply`, Remove Retry State & Emit `salon_stream_reset` on Fallback

**Files:**
- Modify: `app/agents/salon/orchestrator/verify.py`
- Modify: `app/agents/salon/orchestrator/graph.py`
- Modify: `app/agents/salon/orchestrator/state.py`
- Modify: `app/agents/salon/booking/contracts.py`
- Modify: `app/agents/salon/orchestrator/middleware/__init__.py`
- Modify: `app/agents/salon/orchestrator/middleware/content_filter.py`
- Modify: `app/agents/salon/orchestrator/middleware/context.py` (drop `offered_tools` retry branch)
- Modify: `app/agents/salon/orchestrator/middleware/tool_rules.py`
- Modify: `app/agents/salon/orchestrator/middleware/turn_start.py`
- Modify: `app/agents/salon/orchestrator/middleware/turns.py`
- Modify: `app/agents/salon/turn/recovery.py`
- Modify: `tests/fakes.py`
- Test: `tests/salon/orchestrator/test_verify.py`, `tests/salon/orchestrator/test_graph.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_tool_rules.py`, `tests/salon/booking/test_contracts.py`, `tests/salon/test_prompts.py`

**Interfaces:**
- Consumes: `evaluate_option_b_drop_notice` (`booking/queue.py`), `card_fallback_reply` (`shared/templates.py`), `is_verify_hint` (`shared/artifacts.py`).
- Produces:
  - `emit_custom_event(name: str, data: dict[str, Any]) -> None` (async helper wrapping `adispatch_custom_event` and suppressing `RuntimeError` when no parent run exists).
  - `build_finalize_reply_node(db: AsyncIOMotorDatabase, user: User | None = None, holder: SnapshotHolder | None = None)` in `app/agents/salon/orchestrator/verify.py`.
  - `SalonGraph` node `"finalize_reply"` wired `orchestrator -> finalize_reply -> prepare_approval` (no retry loop, no `verify_route`/`verify_retries`).
  - `ContentFilterMiddleware._fallback_end` emits `await emit_custom_event("salon_stream_reset", {})`.
  - `ScriptedChatModel._astream` in `tests/fakes.py` preserves `response_metadata` and `invalid_tool_calls`.

- [ ] **Step 1: Write failing tests for `finalize_reply`, `salon_token` drop-notice streaming, `salon_stream_reset` on `invalid_tool_calls` & `ContentFilterMiddleware`, and full-history snapshot preservation**

Add/update tests in `tests/salon/orchestrator/test_verify.py` and `tests/salon/orchestrator/test_graph.py`:

```python
# tests/salon/orchestrator/test_verify.py
async def test_finalize_reply_passes_through_valid_streamed_reply_unchanged(test_db):
    # Valid non-empty AIMessage with no dropped notices -> returns {} (0 LLM calls, no mutation).

async def test_finalize_reply_appends_drop_notice_with_full_history_and_custom_event(test_db):
    # Prior turn messages + current turn AIMessage + state["dropped_notices"] = ["Đề xuất cũ hết hạn."].
    # Capture custom events: assert "salon_token" emitted with {"text": "\n\nĐề xuất cũ hết hạn."}.
    # Assert returned state["messages"] preserves ALL prior messages (len == original len), with suffix appended to last.text.

async def test_finalize_reply_resets_stream_and_falls_back_on_invalid_tool_calls_or_empty(test_db):
    # AIMessage(content="Dạ để em...", invalid_tool_calls=[{"name": "propose_book", "args": "{bad", "id": "c1", "error": "json"}]).
    # Assert "salon_stream_reset" custom event emitted, broken draft stripped, code_fallback_reply appended with salon_source="code",
    # and prior turn messages preserved.

async def test_content_filter_fallback_emits_salon_stream_reset(test_db):
    # Trigger ContentFilterMiddleware._fallback_end -> assert "salon_stream_reset" custom event emitted.
```

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `.venv/bin/pytest tests/salon/orchestrator/test_verify.py -k "finalize_reply or content_filter_fallback" -v`
Expected: FAIL (`ImportError: cannot import name 'build_finalize_reply_node'`).

- [ ] **Step 3: Implement `build_finalize_reply_node`, remove LLM verifier & retry plumbing, and wire `SalonGraph`**

- In `app/agents/salon/orchestrator/verify.py`:
  - Remove `VerifierCode`, `VERIFY_CODES`, `DEFAULT_VERIFY_HINT`, `REWRITE_DIRECTLY_HINT`, `VERIFY_HINTS`, `TruthVerdict`, `VERIFIER_SYSTEM_PROMPT`, `_deterministic_checks`, `should_run_verifier`, `build_verifier_state`, `verify_reply_truth`, and `build_verify_reply_node`.
  - Keep `has_machine_timestamp`, `code_fallback_reply`, `_resolve_service_info`, `_live_pending`, `_active_retime_dict`, and `unavailable_slots_for_turn(...)` (shared with Task 1 `ContextMiddleware`).
  - Add `async def emit_custom_event(name: str, data: dict[str, Any]) -> None` wrapping `await adispatch_custom_event(name, data)` in `try ... except RuntimeError: pass`.
  - Add `build_finalize_reply_node(db, user=None, holder=None)`:
    - Valid non-empty `AIMessage` without `tool_calls` and without `invalid_tool_calls`:
      - If `salon_source == "code"`: return `{}` (already includes fallback notices).
      - Else collect `state.get("dropped_notices") or []` + `evaluate_option_b_drop_notice(...)`. If empty: return `{}`.
      - If non-empty: `suffix = f"\n\n{' '.join(notices)}"`, `await emit_custom_event("salon_token", {"text": suffix})`, `updated = last.model_copy(update={"content": f"{last.text.strip()}{suffix}"})`, return `{"messages": [*messages[:-1], updated]}`.
    - Missing / empty / `invalid_tool_calls`:
      - `await emit_custom_event("salon_stream_reset", {})`
      - Strip broken draft in current turn segment, append `AIMessage(content=await code_fallback_reply(...), id=f"reply-{ctx.turn_id}", additional_kwargs={"salon_source": "code"})`, return full `{"messages": [...]}`.
- In `app/agents/salon/orchestrator/middleware/content_filter.py`: call `await emit_custom_event("salon_stream_reset", {})` inside `_fallback_end`.
- In `app/agents/salon/orchestrator/graph.py`: replace `verify_reply` node and conditional edge with `graph.add_node("finalize_reply", build_finalize_reply_node(db, user, holder))`, `graph.add_edge("orchestrator", "finalize_reply")`, `graph.add_edge("finalize_reply", "prepare_approval")`; remove `"verify_retries": 0` and `"verify_route": "done"` from `turn_entry`.
- In `app/agents/salon/orchestrator/state.py` & `app/agents/salon/booking/contracts.py`: remove `verify_retries`, `verify_route`, and `VerifyRoute`.
- In `app/agents/salon/orchestrator/middleware/{__init__,context,tool_rules,turn_start,turns}.py`:
  - Drop `VERIFY_HINT_MARK` re-export from `middleware/__init__.py` (keep `VERIFY_HINT_MARK` & `is_verify_hint` in `shared/artifacts.py` for legacy checkpoint compatibility!).
  - In `turn_start.py`: pass `drop_verify_hints=True` unconditionally.
  - In `turns.py`: remove `hint_codes`, `rewrite_propose_already_ran`, `allow_propose_on_retry`.
  - In `tool_rules.py`: remove `verify_retries >= 1` branch and `"rewrite_tool_forbidden"` hint.
  - In `middleware/context.py`: remove `offered_tools`.
- In `app/agents/salon/turn/recovery.py`: change `as_node="verify_reply"` → `as_node="finalize_reply"` and drop `state["verify_route"] = "done"`.
- In `tests/fakes.py`: update `ScriptedChatModel._astream` to propagate `response_metadata=dict(m.response_metadata)` and `invalid_tool_calls=list(m.invalid_tool_calls)` onto `AIMessageChunk` (preserving `content` and `tool_call_chunks`).

- [ ] **Step 4: Update impacted tests (`test_verify.py`, `test_graph.py`, `test_middleware.py`, `test_tool_rules.py`, `test_contracts.py`, `test_prompts.py`, `test_run.py`, `test_native_booking_flows.py`, `test_socketio_chat.py` imports) and run backend suite**

- Remove obsolete `TruthVerdict` / `VERIFIER_SYSTEM_PROMPT` / `VERIFY_HINTS` / `verify_reply` retry-loop tests and replace with `finalize_reply` + pre-verified grounding tests.
- Run: `.venv/bin/pytest tests/salon/ tests/test_write_fence.py tests/test_regex_budget.py -q`
Expected: PASS (0 failures).

- [ ] **Step 5: Commit Task 2**

```bash
git add app/agents/salon/orchestrator/ app/agents/salon/booking/contracts.py app/agents/salon/turn/recovery.py tests/fakes.py tests/salon/ tests/test_socketio_chat.py
git commit -m "refactor(salon): replace verify_reply with zero-LLM finalize_reply and remove retry loop"
```

---

### Task 3: Enable Orchestrator Streaming (`streaming=True`, `stream_usage=True`) & Stateless Azure Streaming Content Filter

**Files:**
- Modify: `app/agents/llm.py`
- Modify: `app/agents/salon/orchestrator/agent.py`
- Test: `tests/test_llm_limits.py`

**Interfaces:**
- Consumes: `ContentFilterMiddleware` (`is_content_filter`, `extract_content_filter_info`).
- Produces:
  - `model_kwargs(..., stream_usage: Optional[bool] = None) -> dict` and `build_chat_model(..., stream_usage: Optional[bool] = None)` in `app/agents/llm.py`.
  - Stateless `_SalonAzureChatOpenAI._convert_chunk_to_generation_chunk` handling `choices: []`, `choice["delta"] is None`, and `finish_reason == "content_filter"` before `super()`.
  - `build_orchestrator` builds model with `streaming=True, stream_usage=True, max_retries=0, reasoning_effort="medium"`.

- [ ] **Step 1: Write failing unit tests in `tests/test_llm_limits.py`**

```python
def test_model_kwargs_passes_stream_usage_when_specified():
    kw = model_kwargs(0.0, True, 20, 0, "medium", stream_usage=True)
    assert kw["streaming"] is True
    assert kw["stream_usage"] is True
    assert "temperature" not in kw
    kw_default = model_kwargs(0.0, False, 20, 0, None)
    assert "stream_usage" not in kw_default

def test_salon_azure_convert_chunk_handles_empty_choices_and_content_filter_statelessly():
    # Instantiate _SalonAzureChatOpenAI with dummy creds.
    # 1. Chunk 0 with choices=[] and prompt_filter_results -> returns valid ChatGenerationChunk (no IndexError).
    # 2. Final stream_usage chunk with choices=[] and usage={...} -> returns ChatGenerationChunk with usage_metadata (no IndexError).
    # 3. Completion-filter chunk with choices=[{"delta": None, "finish_reason": "content_filter", "content_filter_results": {"hate": {"filtered": True}}}]
    #    -> raises ValueError(_AZURE_CONTENT_FILTER_MSG) with _salon_response_metadata["content_filter_results"] populated,
    #    and stores NO per-request attributes on self.

def test_build_orchestrator_enables_streaming_and_stream_usage(monkeypatch, test_db):
    # Spy on build_chat_model in app.agents.salon.orchestrator.agent -> assert streaming=True, stream_usage=True, tags=["orchestrate"].
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_llm_limits.py -k "stream_usage or convert_chunk or build_orchestrator" -v`
Expected: FAIL.

- [ ] **Step 3: Implement `stream_usage`, stateless `_SalonAzureChatOpenAI._convert_chunk_to_generation_chunk`, and Orchestrator streaming config**

- In `app/agents/llm.py`:
  - Add `stream_usage: Optional[bool] = None` to `model_kwargs` and `build_chat_model`; set `kwargs["stream_usage"] = stream_usage` when `stream_usage is not None`.
  - In `_SalonAzureChatOpenAI._convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info)`:
    - Before `super()`, if `isinstance(chunk, dict)`, iterate `for choice in chunk.get("choices") or ():`: if `isinstance(choice, dict) and choice.get("finish_reason") == "content_filter"`, raise `ValueError(_AZURE_CONTENT_FILTER_MSG)` with `_salon_response_metadata = {"finish_reason": "content_filter", "content_filter_results": choice.get("content_filter_results"), "prompt_filter_results": chunk.get("prompt_filter_results")}`. Never store any per-request state on `self`.
    - Return `super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)`.
- In `app/agents/salon/orchestrator/agent.py`: pass `streaming=True, stream_usage=True` to `build_chat_model(...)`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_llm_limits.py tests/salon/orchestrator/test_graph.py -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 3**

```bash
git add app/agents/llm.py app/agents/salon/orchestrator/agent.py tests/test_llm_limits.py
git commit -m "feat(llm): enable orchestrator streaming with stream_usage and stateless Azure chunk content_filter"
```

---

### Task 4: Backend Streaming Events (`token`, `status`, `stream_reset`), Multi-Subscriber Fan-Out & Atomic Reconnect Catch-Up

**Files:**
- Modify: `app/agents/salon/turn/events.py`
- Modify: `app/agents/salon/turn/stream.py`
- Modify: `app/agents/salon/turn/types.py`
- Modify: `app/agents/salon/turn/run.py`
- Test: `tests/salon/turn/test_run.py`, `tests/test_socketio_chat.py`

**Interfaces:**
- Consumes: `salon_token` & `salon_stream_reset` custom events (Task 2), `streaming=True` Orchestrator (Task 3), existing `SocketIOService._stream` (unchanged!).
- Produces:
  - Wire events yielded by `run_turn` and forwarded verbatim by `SocketIOService`: `turn_started`, `status` (`{"label": str}`), `tool_started`, `tool_finished`, `token` (`{"text": str}`), `stream_reset` (`{}`), `complete`, `error`.
  - `RunningTurn.publish(self, event: AgentEvent) -> None`, `RunningTurn.close(self) -> None`, `RunningTurn.attach_subscriber(self) -> asyncio.Queue | None` (synchronous atomic check `not self.task.done()` + ordered catch-up seed + subscribe).

- [ ] **Step 1: Write failing tests for token streaming, stateful whitespace, all 4 `stream_reset` paths, `status` event, multi-subscriber reconnect catch-up, and finished-turn non-hang**

Add tests in `tests/salon/turn/test_run.py` and update `tests/test_socketio_chat.py`:

```python
# tests/salon/turn/test_run.py
async def test_stream_graph_events_emits_tokens_preserves_inner_whitespace_and_ignores_subagent_tags():
    # Synthetic raw astream_events:
    # - subagent on_chat_model_stream (tags=["service"]) -> ignored
    # - orchestrator leading whitespace chunk "  \n" -> ignored (emitted_tokens is False)
    # - orchestrator "Dạ", " ", "cô", "\n", "Lan" -> emits 5 token events preserving " " and "\n" verbatim!
    # - on_custom_event "salon_token" {"text": "\n\nThông báo"} -> emits trailing token event.

async def test_stream_graph_events_emits_status_after_tools_and_resets_on_preamble_retry_and_custom_reset():
    # 1. Orchestrator emits preamble token then chunk with tool_call_chunks -> immediate stream_reset (before tool runs).
    # 2. Tool runs, then on_chat_model_start (tag "orchestrate") -> emits status {"label": "Đang đối chiếu dữ liệu…"}.
    # 3. Orchestrator streams token, then mid-stream retry on_chat_model_start -> emits stream_reset BEFORE status.
    # 4. Orchestrator streams token, then on_custom_event "salon_stream_reset" -> emits stream_reset.

async def test_running_turn_reconnect_catches_up_atomically_and_never_hangs_after_completion(test_db):
    # Start a slow streaming turn; let subscriber #1 receive tool_started, tool_finished, and 2 tokens ("Dạ ", "chào").
    # Attach subscriber #2 (same client_message_id) mid-stream -> assert subscriber #2 receives:
    #   turn_started -> tool_started -> tool_finished -> single catch-up token("Dạ chào") -> live remaining tokens -> complete,
    #   with ZERO duplicate or missing characters.
    # Disconnect subscriber #2 early -> assert sub_queue discarded from running.queues.
    # Attach subscriber #3 right as running.task completes during admitted.wait() -> assert returns complete without hanging!

async def test_graph_turn_safety_net_emits_stream_reset_on_code_answer_or_exception(test_db):
    # Simulate partial streamed tokens followed by exception -> recover_fallback: assert stream_reset emitted before complete.

# tests/test_socketio_chat.py
# Replace legacy `assert "token" not in events` with assertion verifying token/status/stream_reset events are scoped with client_message_id.
```

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `.venv/bin/pytest tests/salon/turn/test_run.py tests/test_socketio_chat.py -k "emits_tokens or resets_on_preamble or reconnect_catches_up or safety_net or token" -v`
Expected: FAIL.

- [ ] **Step 3: Implement event helpers, streaming state machine, and `RunningTurn` fan-out**

- In `app/agents/salon/turn/events.py`:
  - Keep `TOOL_LABELS` and `tool_event(raw)` **100% intact** (preserves `evals/runner.py` and existing tests!).
  - Add `POST_TOOL_STATUS_LABEL = "Đang đối chiếu dữ liệu…"`.
  - Add pure helper `extract_chunk_text(chunk: Any) -> str` (handles `str` content and list-of-text-blocks content) and `chunk_has_tool_calls(chunk: Any) -> bool` (checks `getattr(chunk, "tool_call_chunks", None)`).
- In `app/agents/salon/turn/stream.py`:
  - Drive `stream_graph_events` with local state: `emitted_tokens = False`, `had_tool = False`:
    - On `on_tool_start`: if `emitted_tokens`: yield `AgentEvent("stream_reset", {})`, `emitted_tokens = False`. Set `had_tool = True`. Yield `tool_event(raw)` if non-None.
    - On `on_tool_end` / `on_tool_error`: yield `tool_event(raw)` if non-None.
    - On `on_chat_model_start` with `"orchestrate"` in `(raw.get("tags") or ())`:
      - If `emitted_tokens`: yield `AgentEvent("stream_reset", {})`, `emitted_tokens = False` (**must precede** `status`).
      - If `had_tool`: yield `AgentEvent("status", {"label": POST_TOOL_STATUS_LABEL})`.
    - On `on_chat_model_stream` with `"orchestrate"` in `(raw.get("tags") or ())`:
      - `chunk = (raw.get("data") or {}).get("chunk")`
      - If `chunk_has_tool_calls(chunk)`: if `emitted_tokens`: yield `AgentEvent("stream_reset", {})`, `emitted_tokens = False`. Continue.
      - `delta = extract_chunk_text(chunk)`
      - If `not delta`: continue.
      - If `not emitted_tokens and not delta.strip()`: continue (skip leading whitespace before first visible char).
      - `emitted_tokens = True`; yield `AgentEvent("token", {"text": delta})`.
    - On `on_custom_event`:
      - `name == "salon_stream_reset"` and `emitted_tokens`: `emitted_tokens = False`; yield `AgentEvent("stream_reset", {})`.
      - `name == "salon_token"`: if non-empty `text`: `emitted_tokens = True`; yield `AgentEvent("token", {"text": text})`.
- In `app/agents/salon/turn/types.py`:
  - Extend `RunningTurn` with `queues: set[asyncio.Queue]`, `steps: list[dict]`, `status_label: str | None = None`, `streamed_text: str = ""`, `closed: bool = False`, plus synchronous `publish(event: AgentEvent) -> None`, `close() -> None` (sets `closed = True`, pushes `None` to all queues), and `attach_subscriber() -> asyncio.Queue | None` (returns `None` if `self.closed or (self.task is not None and self.task.done())`; else creates `sub_queue`, seeds `tool_started` + `tool_finished` for done steps, `status` iff `status_label and not streamed_text`, single `token` iff `streamed_text`, adds `sub_queue` to `self.queues`, returns `sub_queue`).
- In `app/agents/salon/turn/run.py`:
  - Pass `running` into `_execute` and `_graph_turn`; publish every live event via `running.publish(event)` (never direct single-queue `put_nowait`!).
  - Safety net in `_graph_turn`: if `running.streamed_text` is non-empty when returning `answer.source == "code"` OR on `except Exception` (before `recover_fallback`), call `running.publish(AgentEvent("stream_reset", {}))`.
  - In `finished(task)`: call `running.close()` (pushing `None` to every subscribed queue).
  - In `run_turn`:
    - Primary creator subscribes synchronously before starting `_execute` (receives `turn_started` live from `_execute`).
    - Attaching/reconnecting subscriber waits `await running.admitted.wait()`, then synchronously checks `sub_queue = running.attach_subscriber()`; if `sub_queue is not None`, yields `AgentEvent("turn_started")` **first**, then drains `sub_queue` in `try ... finally: running.queues.discard(sub_queue)`.

- [ ] **Step 4: Run full backend test suite & linter**

Run: `.venv/bin/ruff check app tests && .venv/bin/pytest -q`
Expected: `ruff` 0 errors; 100% pytest PASS.

- [ ] **Step 5: Commit Task 4**

```bash
git add app/agents/salon/turn/ tests/salon/turn/test_run.py tests/test_socketio_chat.py
git commit -m "feat(turn): stream tokens and status events with multi-subscriber reconnect catch-up"
```

---

### Task 5: Frontend Streaming Hook (`useAgentStream.ts`) & Smooth Template Reveal (`MessageBubble`)

**Files:**
- Modify: `frontend/src/hooks/useAgentStream.ts`
- Modify: `frontend/src/components/MessageBubble.tsx`
- Modify: `frontend/src/components/MessageBubble.css`
- Test: `frontend/src/hooks/useAgentStream.test.ts`, `frontend/src/components/MessageBubble.test.tsx`

**Interfaces:**
- Consumes: Socket.IO events `status`, `token`, `stream_reset`, `tool_started`, `tool_finished`, `complete`, `error` (Task 4).
- Produces:
  - `Phase = "idle" | "thinking" | "tool" | "streaming"`, `ChatMessage.animateReveal?: boolean`.
  - `useAgentStream()` return extended with `{ streamingText: string, statusLabel: string | null }` (all existing fields unchanged).
  - `MessageBubbleProps` extended with `streaming?: boolean` and `animateReveal?: boolean`.

- [ ] **Step 1: Write failing Vitest tests in `useAgentStream.test.ts` and `MessageBubble.test.tsx`**

```ts
// frontend/src/hooks/useAgentStream.test.ts
it("streams tokens into streamingText, ignores stale status during streaming via phaseRef, and commits without animateReveal on complete", () => {
  // send() -> status("Đang đối chiếu dữ liệu…") -> token("Dạ ") -> token("chào") -> stray status("ignored")
  // Assert phase === "streaming", streamingText === "Dạ chào", statusLabel === null.
  // complete(answer="Dạ chào") -> assert messages has { role: "bot", text: "Dạ chào" } WITHOUT animateReveal, streamingText === "", phase === "idle".
});

it("resets streamingText and hadLiveStream on stream_reset so fallback complete gets animateReveal=true", () => {
  // send() -> token("Dạ nửa chừng") -> stream_reset -> assert streamingText === "", phase === "thinking", statusLabel === "Đang chuẩn bị câu trả lời…".
  // complete(answer="Fallback") -> assert committed message has animateReveal: true.
});

it("sets statusLabel='Đang xử lý…' on button confirm and animateReveal=true on non-streamed button complete", () => {
  // confirm("approve", id) -> assert statusLabel === "Đang xử lý…".
  // complete(answer="Dạ em đã đặt xong…") -> assert committed message has animateReveal: true synchronously.
});

it("clears streamingText defensively when tool_started arrives after preamble token", () => {
  // send() -> token("Để em xem") -> tool_started(...) -> assert streamingText === "", phase === "tool".
});

// frontend/src/components/MessageBubble.test.tsx
it("progressively reveals words when animateReveal=true and cleans up timer on unmount", () => {
  // vi.useFakeTimers(); render(<MessageBubble role="bot" text="Dạ em đã đặt xong lịch rồi ạ." animateReveal />);
  // Initially partial text + aria-label equals full text; after advancing timers ~600ms, full text visible and caret gone.
});

it("renders full text immediately when prefers-reduced-motion is active", () => {
  // stub matchMedia("(prefers-reduced-motion: reduce)").matches = true -> full text immediately on first render.
});
```

- [ ] **Step 2: Run Vitest on hook & bubble tests to verify they fail**

Run: `cd frontend && npx vitest run src/hooks/useAgentStream.test.ts src/components/MessageBubble.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement `useAgentStream.ts` and `MessageBubble.{tsx,css}`**

- In `frontend/src/hooks/useAgentStream.ts`:
  - Update `Phase = "idle" | "thinking" | "tool" | "streaming"`, add `animateReveal?: boolean` to `ChatMessage`.
  - Add `streamingText` state (`""`), `statusLabel` state (`string | null`), `phaseRef = useRef<Phase>("idle")`, `hadLiveStreamRef = useRef(false)`, and `updatePhase = useCallback((next: Phase) => { phaseRef.current = next; setPhase(next); }, [])`.
  - Update `beginTurn(kind: "message" | "button" = "message")`: resets `steps`, `streamingText`, `hadLiveStreamRef.current = false`, `failed`, sets `statusLabel = kind === "button" ? "Đang xử lý…" : "Đang đọc tin nhắn…"`, calls `updatePhase("thinking")`. Pass `request.event === "confirm_proposal" ? "button" : "message"` from `startRequest` / `onConnect` / `onTurnStarted` (using `active.current?.request.event`).
  - Register `"status"`, `"token"`, `"stream_reset"` handlers in `handlers` array (and clean them up on unmount):
    - `onStatus`: if `isActive(data)` and `phaseRef.current !== "streaming"`, `setStatusLabel(data?.label || null)`.
    - `onToolStarted`: `updatePhase("tool")`, `setStatusLabel(null)`, `setStreamingText("")`, `hadLiveStreamRef.current = false`, append raw step 1-to-1.
    - `onToken`: if `isActive(data)` and `typeof data?.text === "string"` and `data.text.length > 0`, `hadLiveStreamRef.current = true`, `updatePhase("streaming")`, `setStatusLabel(null)`, `setStreamingText((prev) => prev + data.text)`.
    - `onStreamReset`: if `isActive(data)`, `hadLiveStreamRef.current = false`, `setStreamingText("")`, `setStatusLabel("Đang chuẩn bị câu trả lời…")`, if `phaseRef.current === "streaming"` `updatePhase("thinking")`.
    - `onComplete`: synchronously commit `{ id: data.turn_id, role: "bot", text: data.answer, ...(hadLiveStreamRef.current ? {} : { animateReveal: true }) }`, reset `hadLiveStreamRef.current = false`, `streamingText = ""`, `statusLabel = null`, `steps = []`, `updatePhase("idle")`.
    - `onError`: reset `hadLiveStreamRef.current = false`, `streamingText = ""`, `statusLabel = null`, `steps = []`, `updatePhase("idle")`.
- In `frontend/src/components/MessageBubble.tsx` & `MessageBubble.css`:
  - Add `streaming?: boolean` and `animateReveal?: boolean` to `MessageBubbleProps`.
  - When `animateReveal` is `true` and `!prefersReducedMotion()`: split `text` into word+whitespace chunks and advance via `setInterval` (~28ms/chunk), resetting cleanly on `text` change or unmount; show `<span className="bubble__caret" aria-hidden="true" />` while `streaming || revealing`, and set `aria-label={revealing ? text : undefined}` on the `<p>`.
  - Add `.bubble__caret` CSS with blinking animation disabled under `@media (prefers-reduced-motion: reduce)`.

- [ ] **Step 4: Run Vitest to verify Task 5 tests pass**

Run: `cd frontend && npx vitest run src/hooks/useAgentStream.test.ts src/components/MessageBubble.test.tsx`
Expected: PASS (0 failures, all 68 existing `complete` tests untouched & passing).

- [ ] **Step 5: Commit Task 5**

```bash
git add frontend/src/hooks/useAgentStream.ts frontend/src/hooks/useAgentStream.test.ts frontend/src/components/MessageBubble.tsx frontend/src/components/MessageBubble.css frontend/src/components/MessageBubble.test.tsx
git commit -m "feat(ui): add streaming token/status hook state and smooth template reveal on MessageBubble"
```

---

### Task 6: Frontend `ToolProgress` Per-Domain Dedupe, `ChatScreen` Integration & Full Verification Gate

**Files:**
- Modify: `frontend/src/components/ToolProgress.tsx`
- Modify: `frontend/src/screens/ChatScreen.tsx`
- Modify: `frontend/src/screens/ChatScreen.css`
- Test: `frontend/src/components/ToolProgress.test.tsx`, `frontend/src/screens/ChatScreen.test.tsx`

**Interfaces:**
- Consumes: `useAgentStream()` (`streamingText`, `statusLabel`, `phase`, `messages[].animateReveal`) and `MessageBubble` (`streaming`, `animateReveal`) from Task 5.
- Produces: Complete customer streaming & activity progress UX on `ChatScreen`.

- [ ] **Step 1: Write failing Vitest tests in `ToolProgress.test.tsx` and `ChatScreen.test.tsx`**

```tsx
// frontend/src/components/ToolProgress.test.tsx
it("omits parse_time and returns null when only parse_time ran", () => { ... });
it("hides specialist wrapper only when a leaf from its OWN domain exists (parallel-safe)", () => {
  // steps = [service_task(done), search_services(done), appointment_task(running), parse_time(running)]
  // Assert "Đang tìm dịch vụ…" (done) AND "Đang xem lịch hẹn…" (still spinning!) are BOTH visible!
});
it("never hides a failed specialist wrapper when no leaf in its domain failed", () => { ... });
it("collapses duplicate visible labels into one row done only when all instances finish", () => { ... });

// frontend/src/screens/ChatScreen.test.tsx
it("renders visible Vietnamese statusLabel without forbidden 'Con' during thinking and post-tool status", () => { ... });
it("renders live streaming MessageBubble when phase='streaming' and streamingText is non-empty, disabling ConfirmButtons", () => { ... });
it("passes animateReveal to committed MessageBubble and tolerates partial mock omitting streamingText", () => { ... });
it("skips forced auto-scroll when user scrolled more than 120px up from bottom", () => { ... });
```

- [ ] **Step 2: Run Vitest to verify new tests fail**

Run: `cd frontend && npx vitest run src/components/ToolProgress.test.tsx src/screens/ChatScreen.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement `ToolProgress.tsx` per-domain filtering/collapsing and `ChatScreen.{tsx,css}` streaming integration**

- In `frontend/src/components/ToolProgress.tsx`:
  - Define domain leaf sets (`appointment_task` → `find_free_slots | list_my_appointments | hold_slot | resolve_target`; `service_task` → `search_services | get_service | list_services`; `shop_info_task` → `get_shop_hours | get_shop_status | is_open_at`).
  - Filter out `parse_time`; hide a wrapper only when a leaf in its own domain exists AND not `(wrapper.done && !wrapper.ok && !domainHasFailedLeaf)`.
  - Collapse duplicate visible `label` entries into a single displayed row (`done = all done`, `ok = all ok`).
  - Return `null` if `visibleSteps.length === 0` **after** filtering.
- In `frontend/src/screens/ChatScreen.tsx` & `ChatScreen.css`:
  - Read `streamingText` and `statusLabel` from `useAgentStream()`.
  - Pass `animateReveal={m.animateReveal}` to `<MessageBubble />`.
  - Keep `ToolProgress`, the calm activity status row (`phase === "thinking" || (phase === "tool" && Boolean(statusLabel))`), and the live streaming `<MessageBubble role="bot" text={streamingText} streaming />` (guarded by `phase === "streaming" && Boolean(streamingText)`) contiguous before `ConfirmButtons`.
  - Replace `<span className="sr-only">Con đang đọc tin nhắn ạ</span>` with visible `>= 19px` text `{statusLabel ?? "Đang đọc tin nhắn…"}` and wrap the 3 `.dot` spans inside `<span className="thinking__dots" aria-hidden="true">` (updating `.dot:nth-of-type(1/2/3)` in `ChatScreen.css` cleanly).
  - Attach `ref={logRef}` to `<main className="chat__log">` and in the scroll effect (`[messages, steps, phase, statusLabel, streamingText]`): resolve the active scroll container (`const scroller = el && el.scrollHeight > el.clientHeight ? el : document.documentElement;`) and skip scrolling if `scroller.scrollHeight > 0 && scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight > 120` (falls through when `scrollHeight === 0` in jsdom); otherwise call `bottomRef.current?.scrollIntoView({ behavior: reduce || phase === "streaming" ? "auto" : "smooth" })`.
- Update the 3 `parse_time` expectations in `ToolProgress.test.tsx` and the legacy `"Con đang đọc tin nhắn ạ"` expectation in `ChatScreen.test.tsx`.

- [ ] **Step 4: Run full frontend AND backend verification gate**

Run:
```bash
.venv/bin/ruff check app tests
.venv/bin/pytest -q
cd frontend && npm test && npm run build
```
Expected: `ruff` 0 errors, backend `pytest -q` 100% PASS, frontend `npm test` 100% PASS, `npm run build` exits 0.

- [ ] **Step 5: Commit Task 6**

```bash
git add frontend/src/components/ToolProgress.tsx frontend/src/components/ToolProgress.test.tsx frontend/src/screens/ChatScreen.tsx frontend/src/screens/ChatScreen.css frontend/src/screens/ChatScreen.test.tsx
git commit -m "feat(ui): deduplicate ToolProgress by domain and integrate live streaming in ChatScreen"
```

---

## Optional Final Live Azure Eval (ONLY After Explicit Owner Approval)

Do **not** run live Azure LLM calls without explicit owner go-ahead. When approved:
1. Run the full 20-scenario live Azure eval (`evals/runner.py`) with exact cost & usage logging.
2. Verify **20/20 PASS**, `missing_usage_calls == 0`, zero hallucinated confirmations/prices/ISO dates, and compare total calls / latency / USD cost against the `d341dd8` baseline (207 calls, 431.35s, \$0.2726).
