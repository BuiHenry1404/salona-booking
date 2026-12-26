# Design Spec: Pre-Verified DB Grounding & Real-Time Streaming (No Post-Hoc Guard)

- **Date:** 2026-12-13
- **Status:** APPROVED — Ready for Implementation Planning (Owner Approved 2026-12-13 after Builder Check + Adversarial Codebase Review)
- **Approach Selected:** Approach 1 — Single Orchestrator with Pre-Write Verified DB Grounding (`ContextMiddleware` upgrade + `streaming=True` + Activity Status), removing the post-hoc `verify_reply` LLM verifier & retry loop.
- **Scope:**
  - **Backend:** `app/agents/llm.py`, `app/services/proposal.py` (pure read-only `peek_live_pending`), `app/agents/salon/orchestrator/{agent,graph,prompt,state,verify}.py`, `app/agents/salon/orchestrator/middleware/{__init__,context,content_filter,tool_rules,turn_start,turns}.py`, `app/agents/salon/shared/{artifacts,context,schemas}.py`, `app/agents/salon/booking/contracts.py`, `app/agents/salon/turn/{events,stream,run,recovery,types}.py`, `app/realtime/socketio_service.py`
  - **Frontend:** `frontend/src/hooks/useAgentStream.ts`, `frontend/src/screens/ChatScreen.{tsx,css}`, `frontend/src/components/ToolProgress.tsx`, `frontend/src/components/MessageBubble.{tsx,css}`
  - **Tests:** `tests/fakes.py`, `tests/test_llm_limits.py`, `tests/test_socketio_chat.py`, `tests/salon/**`, `frontend/src/hooks/useAgentStream.test.ts`, `frontend/src/screens/ChatScreen.test.tsx`, `frontend/src/components/ToolProgress.test.tsx`

---

## 1. Intent & Why

Today, customer turns in `salona-booking` take a median of **16.8s** (up to **26.7s** on the 20-scenario live Azure eval) before a single word of the assistant's answer appears on screen. Three interlocking choices cause this:

1. Orchestrator runs with `streaming=False` (`app/agents/salon/orchestrator/agent.py`).
2. `stream_graph_events` (`app/agents/salon/turn/stream.py`) drops all `on_chat_model_stream` events and only emits `tool_started`/`tool_finished`, holding the entire answer until `complete`.
3. `verify_reply` (`app/agents/salon/orchestrator/verify.py`) runs **after** Orchestrator finishes drafting its entire reply — adding deterministic scans plus a conditional LLM Truth Verifier (~1.8s and 1 extra LLM call on booking/availability turns) that can discard and rewrite the draft.

The owner wants to **reorder the pipeline** from:
`1. Tools / propose_*` → `2. Write full reply` → `3. Compare reply against real DB (verify_reply)`

into:
`1. Tools / propose_*` → `2. Ground & verify real DB state cleanly into Orchestrator parameters` → `3. Stream reply directly to the customer (no post-hoc verification or text retraction)`

For the waiting period before text begins streaming, the owner explicitly decided **NOT** to stream model chain-of-thought ("thinking") — customers only need clear, calm Vietnamese indicators of **what the assistant is currently doing** ("hiện đang thực hiện gì").

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
1. **Pre-write DB truth grounding (zero ambiguity):** Before every Orchestrator model call (especially immediately after `propose_*` and subagents complete), inject a clean, authoritative `<verified_db_state>` block derived from live MongoDB + current-turn tool artifacts, separated from an `<internal_tool_inputs>` block containing IDs and ISO timestamps.
2. **Eliminate current parameter contradictions:** Fix the live bug where `Pending proposal: none` is shown in `<context>` immediately after `propose_*` creates a proposal in the same turn, and surface `unavailable_slots` and verified VND prices directly before the reply is written (while preserving deterministic trailing delivery of expired-queue / Option-B drop notices without ever retracting streamed text).
3. **Real-time Vietnamese text streaming (+ smooth template reveal):** Stream Orchestrator prose token-by-token (`token` event) over Socket.IO directly into the customer's chat UI once tools finish, removing the post-hoc LLM Truth Verifier (`verify_reply_truth`) and retry loop; smoothly reveal instant deterministic code/button replies (`button_reply`, `code_fallback_reply`, composer-lock refusal) word-by-word on the frontend (`animateReveal`) so the whole chat feels uniformly gentle with zero backend latency or LLM cost.
4. **Clear Vietnamese activity progress ("đang thực hiện gì"):** Show concise, non-redundant Vietnamese status updates from turn start through tool execution and pre-stream data verification so the UI never feels frozen while waiting.
5. **Preserve infrastructure safety & observability:** Keep Write Fence, `ContentFilterMiddleware` (extended to Azure streaming chunks), empty/invalid-tool code fallback, crash recovery, idempotent replay, reconnect catch-up, and accurate Langfuse/eval token accounting (`stream_usage=True`).

### Non-Goals
- **No model "thinking" / chain-of-thought streaming:** Do NOT expose reasoning summaries and do NOT migrate Azure OpenAI from Chat Completions API to Responses API.
- **No post-hoc reply verification or text replacement:** Do NOT run `TruthVerdict` after streaming, do NOT rewrite/retract a completed streamed reply, and do NOT run post-stream regex/price/NLP rewrites.
- **No backend changes to subagents or button fast-path:** Subagents (`appointment`, `service`, `shop_info`) and `HistorySummaryMiddleware` stay `streaming=False`; backend `decision` node continues returning deterministic `button_reply` immediately (zero artificial backend sleeps or extra Socket.IO frames — progressive word-by-word reveal for template replies happens purely in frontend `MessageBubble.tsx`).
- **No full UI redesign:** Stay within the existing `ChatScreen.tsx` / `ToolProgress.tsx` / `MessageBubble.tsx` structure and accessibility guarantees.

### Anti-Goals (Failures Even If Streaming Works)
- Streaming tool-call preamble text, subagent/summary tokens, raw MongoDB ObjectIds, or raw ISO timestamps (`YYYY-MM-DD`, `HH:MM:SS`) to the customer.
- Orchestrator claiming a booking/move/cancel is already completed when `approved` is `NONE`, claiming a confirmation card exists when none does, calling an unavailable slot free, inventing VND prices, or silently dropping required expiry/Option B notices.
- Duplicate bubbles, clipped/missing prefixes on Socket.IO reconnect mid-stream, or flickering transitions when `complete` finalizes a streamed bubble.
- Breaking token usage accounting (`missing_usage_calls` on live eval must remain `0`).

---

## 3. Hard Constraints & Repository Invariants

All existing repo invariants MUST stay green:
- **Write Fence (`tests/test_write_fence.py`):** Only `booking/lifecycle.py` creates proposals and `orchestrator/decide.py` approves them; no read tool writes to `appointments`. *(Note: `test_write_fence.py` AST-scans all `.create(`, `.cancel(`, `.reschedule(`, `.approve(` attribute calls across `app/agents/**/*.py` — never introduce new calls with those method names anywhere under `app/agents/`.)*
- **Zero-regex budget (`tests/test_regex_budget.py`):** Zero regex usage in `app/agents/salon/`.
- **Pure English prompts (`tests/salon/test_prompts.py`):** Every `*_PROMPT` constant in `app/agents/salon/` contains zero Vietnamese diacritics and zero forbidden address words (`con`, `cô`, `chú`, `bác`); `ORCHESTRATOR_PROMPT` still references `Address` and `no Markdown`.
- **One-way package DAG & zero `.repo.` bypass (`tests/salon/test_architecture_fence.py`):** `turn -> orchestrator -> {booking, subagents, memory} -> shared`; services never import `app.agents`.
- **Strict checkpoint serializer (`app/agents/checkpoint.py`):** `JsonPlusSerializer(allowed_msgpack_modules=None)` — state fields stay plain JSON-serializable primitives/lists/dicts/LangChain messages.
- **Azure `gpt-5.4-mini` Chat Completions constraint:** `model_kwargs` continues dropping `temperature` whenever `reasoning_effort` is set.
- **Elderly-friendly Vietnamese UX:** Calm Vietnamese copy, no English UI loanwords (`card`, `button`), no raw tool names, respects `prefers-reduced-motion`, composer lock during active confirmation card preserved identically.

---

## 4. Approaches Considered

### Approach 1 — Single Orchestrator with Pre-Write Verified DB Grounding + `streaming=True` *(Selected by Owner)*
- **How:** Upgrade `ContextMiddleware.awrap_model_call` (runs right before every Orchestrator call, including immediately after tools/`propose_*` finish) to query fresh read-only DB truth and inject `<verified_db_state>` + separated `<internal_tool_inputs>`. Harden `ORCHESTRATOR_PROMPT`, enable `streaming=True` + `stream_usage=True` on Orchestrator, replace `verify_reply` with a zero-LLM non-blocking `finalize_reply` node (handling broken empty/`invalid_tool_calls` exits and deterministic trailing drop notices without checking or retracting streamed replies), stream `token`/`status`/`stream_reset` over Socket.IO with multi-subscriber reconnect catch-up, and render live streaming + clean Vietnamese activity steps in `useAgentStream` / `ChatScreen`.
- **Trade-offs:**
  - *Pros:* Cuts 1 full LLM call (~1.8s + cost) on every booking turn; adds **0** LLM calls on simple greeting/inquiry turns; fixes the root `<context>` contradictions; minimal graph churn.
  - *Cons:* Because the single Orchestrator both calls tools and writes replies, tool inputs (ISO datetimes, ObjectIds) still appear in `<internal_tool_inputs>`, relying on clear block separation + prompt discipline rather than physical two-model isolation.

### Approach 2 — Explicit 2-LLM Split (`Action Orchestrator` → `Ground DB Node` → `Streaming Writer`) *(Rejected)*
- **How:** Run Orchestrator non-streaming with tools until it stops calling tools, run a pure-Python DB grounding node emitting spoken-Vietnamese-only data (zero ISO/IDs), then invoke a separate zero-tool streaming Writer LLM.
- **Trade-offs:**
  - *Pros:* Physically hides all ISO strings, ObjectIds, and tools from the streaming Writer.
  - *Cons:* A ReAct tool-loop still requires a final LLM turn to decide "stop calling tools", so adding a separate Writer adds **+1 LLM call on every turn** (equal call count to the old Verifier on booking turns, and slower/more expensive on greetings and inquiries) plus heavy graph/test churn.

**Why Approach 1 won:** It directly removes the ~1.8s post-hoc verifier bottleneck without introducing a new LLM round-trip, fixes the exact parameter contradictions causing Orchestrator confusion, and preserves our cached `SalonGraph` topology.

---

## 5. Detailed Design

### 5.1 Pre-Write DB Truth Grounding (`shared/context.py` + `orchestrator/middleware/context.py`)

Before every Orchestrator model call, `ContextMiddleware.awrap_model_call` builds the single system context block `<context>` using fresh MongoDB state (note: `propose_*` and `remember_address` already call `holder.mark_stale()`, so `await active_holder.current()` reflects newly written proposals and address changes).

#### Fixing the Same-Turn Proposal Contradiction (Read-Only, Zero Write Side Effects)
- Today `shared/context.py::_pending_view` hides any proposal with `proposal.created_at >= asked_at`, causing `Pending proposal: none` to appear right after `propose_book` succeeds in the same turn.
- **Design change:**
  - Add a pure read-only `ProposalService.peek_live_pending(user, thread_id=..., now=...)` in `app/services/proposal.py` (reads `self.repo.outstanding(...)` and returns it iff `status == "pending" and ensure_aware(expires_at) > ensure_aware(now)`, performing **zero** MongoDB expiry transition writes — unlike `get_live_pending`, which writes transitions and must NOT be called inside the read-only `load_snapshot` shared by subagents).
  - In `shared/schemas.py` and `shared/context.py::load_snapshot`: keep prior-turn `snapshot.pending` intact for subagents, AND populate `snapshot.live_pending` (a `LivePendingView` carrying `id`, `kind`, `at`, `expires_at`, `created_this_turn`, `target_id`, `previous_at` from `target_snapshot.start_at`, resolved `service_names` including target-appointment fallback for `move`/`cancel`, resolved `next_requests` spoken summaries, plus `service_prices`: resolved `(name, price_min, price_max)` for services on `live_pending` and `retime_revision`).
  - Inside `ContextMiddleware.awrap_model_call`, re-check `ensure_aware(live.expires_at) > now_utc()` against current wall clock so a proposal that expires mid-turn during a slow read-only subagent call (which did not call `mark_stale()`) is never shown as active right before `prepare_approval` returns `None`.

#### XML Tag Sanitization (Preventing Tag Stripping & Tag Forging)
- Today `context_block(lines)` in `orchestrator/middleware/context.py:73-79` runs `_untagged(lines)` (stripping every `<` and `>`) across the entire string before wrapping `<context>...</context>`. Passing `<verified_db_state>` and `<internal_tool_inputs>` through `context_block()` would silently strip their XML delimiters!
- **Design change:** Sanitize every untrusted/rendered **zone body** individually with `_untagged(...)` **before** wrapping it in the trusted structural tags (`<context>`, `<verified_db_state>`, `<internal_tool_inputs>`), preserving XML injection protection against untrusted customer/note/memory fields while keeping structural tags intact.

#### Exact Two-Zone `<context>` Layout for `audience="orchestrator"`
Keep `shared/context.py::_render_today(now)` (ISO date) and `_AUDIENCE_BLOCKS` **100% untouched for subagents** (`appointment`, `shop_info`, `service`) so subagent grounding and `test_context.py` subagent tests stay intact. For `audience="orchestrator"` ONLY, split `<context>` into two clearly demarcated zones (and remove the contradictory old `_render_pending` line from orchestrator output):

1. **Zone A — Customer & Shop Snapshot + `<verified_db_state>` (Spoken Vietnamese & Reply Rules — NO raw ISO, NO hex IDs):**
   - `Today:` spoken-Vietnamese date/weekday + `HH:MM` (e.g., `Thứ Bảy 13/12/2026, 14:15` — rendered exclusively for orchestrator Zone A; ISO calendar stays strictly in Zone B).
   - `Address:` customer address phrase (+ `Staff note` if present).
   - `Shop hours / status:` spoken hours, closed weekday names, current free/busy status.
   - `<verified_db_state>` (computed fresh on every Orchestrator model call in `orchestrator/middleware/context.py` from `snapshot` + current-turn & recent `ToolMessage` artifacts — **zero** extra serial MongoDB queries per model call!):
     - `Approved action this turn:`
       - On typed turns entering `orchestrator`, the Write Fence guarantees no booking/move/cancel approval can happen without a button turn (`decision` node), so this is deterministically `NONE — no booking, move, or cancellation is completed yet; customer must tap a confirmation button.` *(Do NOT issue a dead serial `TurnLedger.decision_for_turn` DB query per model call.)*
     - `Active confirmation card NOW:`
       - `NONE` when `live_pending is None` (or `live_pending.expires_at <= now_utc()`).
       - Otherwise: `{kind_vi}` + `{services_vi}` (if any) + `{when_spoken}` + `(from {previous_at_spoken})` (for `move`) + `(created this turn — waiting for customer button tap)` or `(still pending from earlier — waiting for customer button tap)`.
     - `Queued follow-up requests:`
       - `NONE` or spoken list of `next_requests` on `live_pending` (`{kind_vi} {services_vi} {when_spoken}`).
     - `Unavailable slots (DO NOT claim free):`
       - Built using the exact same `safe_isos` exclusion logic currently in `build_verifier_state` (`verify.py:311-351`): includes `find_free_slots` non-`free` (`taken`, `yours`, `off_grid`, `outside_hours`, `closed_day`, `time_passed`, `past_time`) and refused `propose_*` slots, **excluding** any slot that is `free`/`held` or `proposed`/`queued` in this turn. Formatted as `{when_spoken} ({reason})`.
     - `Verified prices (ONLY quote these VND ranges):`
       - Extracted explicitly from **all three** service tools — `get_service`, `search_services` (including multi-match lists!), AND `list_services` — across `recent_artifacts(messages, turn_id, turns=3)` (skipping `error`/`stale` entries), merged with `snapshot.service_prices` (for `live_pending` / `retime_revision`), deduplicated by canonical service ID and formatted via `spoken_price(price_min, price_max)`. *(IMPORTANT: Do **NOT** reuse `grounded_service_rows`, which intentionally filters out `list_services` and multi-match `search_services`!)*
       - When empty: `NONE (call service_task before quoting any price)`.
   - `Customer memory:` (if present, wrapped with `MEMORY_LABEL` as today).
   - *(Note: Expired-queue `dropped_notices` and Option-B drop notices are intentionally NOT injected into `<verified_db_state>` — they are deterministically stream-appended by `finalize_reply` after the LLM finishes so they are never duplicated and never silently lost before `mark_dropped_reported` permanently marks them reported in MongoDB; see §5.3.)*

2. **Zone B — `<internal_tool_inputs>` (ONLY for calling tools — NEVER copy into customer reply):**
   - `Calendar (14 days):` weekday/date = `YYYY-MM-DD` mapping (needed for calendar grounding; kept out of Zone A).
   - `Upcoming appointments (for target_id / service_ids):` `{id}: {spoken} ({iso}) — {services} services=[{ids}]`.
   - `Recently verified tool handles:` `services={name} ({id})`, `times={spoken} ({iso})`, `targets={id} ({spoken})`.
   - `Re-time available:` `kind`, `day`, `target_id`, `service_ids` (when active).
   - `Turn tool facts:` non-contradictory summary of current-turn tool results needed for follow-up tool calls (e.g., `propose_*` arguments).

#### Removing Retry/Verify Dead State from Context, Middleware & Graph Entry
- Remove `verify_retries`, `verify_route`, `allow_propose_on_retry`, `rewrite_propose_already_ran`, `hint_codes`, and `offered_tools(..., rewriting=...)` from:
  - `app/agents/salon/orchestrator/state.py`
  - `app/agents/salon/booking/contracts.py`
  - `app/agents/salon/orchestrator/graph.py` (`turn_entry` drops `"verify_retries": 0, "verify_route": "done"`)
  - `app/agents/salon/orchestrator/middleware/context.py`
  - `app/agents/salon/orchestrator/middleware/tool_rules.py`
  - `app/agents/salon/orchestrator/middleware/turns.py`
  - `app/agents/salon/orchestrator/middleware/__init__.py` (drop `VERIFY_HINT_MARK` re-export, and update `tests/salon/orchestrator/test_middleware.py`)
  - `app/agents/salon/orchestrator/middleware/turn_start.py` (drop `state.get("verify_retries")` check; pass `drop_verify_hints=True` unconditionally)
- **Historical checkpoint compatibility:** Keep the 2-line read-only `VERIFY_HINT_MARK` / `is_verify_hint` check inside `app/agents/salon/shared/artifacts.py` (used by `opens_turn` and `turn_start.py` / `history_for_model`) so any legacy thread checkpoint persisted before rollout still ignores old verify-hint `HumanMessage`s cleanly.

---

### 5.2 `ORCHESTRATOR_PROMPT` Tightening (`app/agents/salon/orchestrator/prompt.py`)

Keep `ORCHESTRATOR_PROMPT` pure English (zero Vietnamese diacritics, zero forbidden address words; preserve all existing structural invariants asserted by `tests/salon/test_prompts.py`, including keeping `"Recently verified"`, `"Re-time available"`, `"pending proposal"` in `"What you receive:"` without putting `"Never claim"` / `"Never mention"` there, and keeping `"Prices are ranges"` once + `"report only verified services and prices"` in `"Writing the reply:"`). Update it to bind strictly to the new two-zone `<context>`:

1. **Context contract:** Explain that `<verified_db_state>` is the **single source of truth** for everything told to the customer, while `<internal_tool_inputs>` exists **solely** to pass arguments to tools and must **never** be copied into the Vietnamese reply.
2. **No preamble during tool calls (critical for streaming):** Explicitly instruct: *"When calling any tool, emit ONLY tool calls with no assistant message text. Write the Vietnamese reply ONLY after all needed tools have finished."*
3. **Strict truth rules (replacing `verify_reply`):**
   - **Never claim completion:** When `Approved action this turn` is `NONE`, never use completed-action phrasing for booking/move/cancel. When `Active confirmation card NOW` is present, frame it clearly as a proposal awaiting the customer's button tap in natural Vietnamese (never English loanwords like `card` or `button`).
   - **Never reference a missing card:** When `Active confirmation card NOW` is `NONE`, never mention a confirmation prompt/buttons or claim a proposal was created. If all details for a booking/move/cancel are already verified, call `propose_book`/`propose_move`/`propose_cancel` first before replying.
   - **Never promise unavailable slots:** Never state that any slot in `Unavailable slots` is free or bookable; state honestly why it is unavailable and offer only verified free alternatives.
   - **Strict price grounding:** Only quote VND price ranges listed in `Verified prices`; never invent, estimate, or sum unverified VND numbers.
   - **No machine timestamps or IDs:** Never output ISO dates (`YYYY-MM-DD`), ISO datetimes, `HH:MM:SS`, or hex IDs in the reply; always use natural spoken Vietnamese dates and times.

---

### 5.3 Graph Topology & `finalize_reply` Node (`orchestrator/graph.py` & `verify.py`)

#### New `SalonGraph` Flow
```text
START ─► turn_entry ─┬─► orchestrator (streaming=True) ─► finalize_reply ─► prepare_approval ─► approval_gate ─► turn_entry
                     ├─► decision ───────────────────────────────────────► prepare_approval / END
                     ├─► prepare_approval (prepare_only=True)
                     └─► END
```

#### What `finalize_reply` Does (Zero LLM, Zero Post-Hoc Check or Retraction)
- Runs in `< 1 ms` after `orchestrator` exits. *(Note: `SalonGraphState.messages` is a plain `list` with **no** reducer — any `messages` update returned by `finalize_reply` MUST return the full snapshot list `[*messages[:-1], updated_last]`, never a 1-element delta!)*
- Wrap `adispatch_custom_event` in a tiny helper `_emit_custom_event(name, payload)` that suppresses `RuntimeError` when no parent callback run exists (so direct unit tests awaiting `finalize_reply` or middleware outside `graph.ainvoke`/`astream_events` never crash).
- Checks only the last message in the current turn segment:
  1. **Normal streamed reply (or `ContentFilterMiddleware` code fallback):** If `isinstance(last, AIMessage)` and `not last.tool_calls` and `not last.invalid_tool_calls` and `(last.text or "").strip()`:
     - Never checks, scores, rewrites, or retracts the streamed text.
     - Computes deterministic system drop notices (`state.get("dropped_notices") or []` + `evaluate_option_b_drop_notice(...)`, only when `last.additional_kwargs.get("salon_source") != "code"` since `code_fallback_reply` already includes them).
     - If no notices exist → **return `{}` (no-op)!**
     - If notices exist → build `suffix = f"\n\n{' '.join(notices)}"`, update `last` via `last.model_copy(update={"content": f"{last.text.strip()}{suffix}"})` (using `last.text`, safe even if `content` is a list of blocks), return `{"messages": [*messages[:-1], updated_last]}`, **and** emit `await _emit_custom_event("salon_token", {"text": suffix})` (which `stream_graph_events` forwards as a trailing `AgentEvent("token", {"text": suffix})` right before `complete`). This guarantees 100% delivery before `mark_dropped_reported` permanently sets `dropped_reported = True` in MongoDB, with **zero text retraction** and **zero duplicate notices**.
  2. **Broken exit (missing/empty `AIMessage` or `invalid_tool_calls`):**
     - Dispatch `await _emit_custom_event("salon_stream_reset", {})` first (defensive guard in case the model emitted preamble text before malformed `invalid_tool_calls`!).
     - Strip any broken draft message in this turn and return the full `messages` snapshot with `AIMessage(content=await code_fallback_reply(...), id=f"reply-{ctx.turn_id}", additional_kwargs={"salon_source": "code"})` appended.
- **Deleted completely:** `TruthVerdict`, `VERIFIER_SYSTEM_PROMPT`, `verify_reply_truth`, `should_run_verifier`, `VERIFY_HINTS`, `REWRITE_DIRECTLY_HINT`, `verify_route`, and the `verify_reply -> orchestrator` retry edge.
- **Recovery update (`turn/recovery.py`):** Update `recover_fallback` line `as_node="verify_reply"` to `as_node="finalize_reply"` (and drop `state["verify_route"] = "done"`).
- **Backward-compatibility with in-flight checkpoints:** Because `SalonGraph` runs single-turn invocations (interrupts only pause at `approval_gate`, never at `verify_reply`), no idle live thread rests at `verify_reply`.

---

### 5.4 Streaming Model & Azure Content Filter Safety (`app/agents/llm.py`, `orchestrator/agent.py`, `middleware/content_filter.py`)

1. **`build_chat_model` & `model_kwargs` (`app/agents/llm.py`):**
   - Add optional `stream_usage: Optional[bool] = None` parameter to `build_chat_model` and `model_kwargs` (included in kwargs only when not `None`).
   - `build_orchestrator` (`app/agents/salon/orchestrator/agent.py`) calls:
     ```python
     build_chat_model(
         tags=["orchestrate"],
         streaming=True,
         stream_usage=True,
         max_retries=0,
         reasoning_effort="medium",
     )
     ```
   - Subagents (`subagents/dispatch.py`), summary (`middleware/__init__.py`), and memory stay `streaming=False`.

2. **Streaming Azure `content_filter` capture (`_SalonAzureChatOpenAI` in `app/agents/llm.py` — Concurrency-Safe Singleton!):**
   - Today `_SalonAzureChatOpenAI` overrides `_create_chat_result` (which only runs for non-streaming). Because `get_salon_graph` caches **one** `_SalonAzureChatOpenAI` instance across all concurrent customer turns, **NO per-request state may ever be stored on `self`**.
   - Override `_SalonAzureChatOpenAI._convert_chunk_to_generation_chunk`:
     - **Before calling `super()`** (important: `BaseChatOpenAI._convert_chunk_to_generation_chunk` returns `None` early when `choice["delta"] is None`, which Azure can send on completion-filtered chunks, and Azure chunk 0 + final `stream_usage=True` chunk both have `choices: []` — never index `choices[0]` blindly!), iterate `for choice in chunk.get("choices") or ():`:
       - If `isinstance(choice, dict) and choice.get("finish_reason") == "content_filter"`, raise `ValueError(_AZURE_CONTENT_FILTER_MSG)` with `_salon_response_metadata` set to `{"finish_reason": "content_filter", "content_filter_results": choice.get("content_filter_results"), "prompt_filter_results": chunk.get("prompt_filter_results")}` (note: `extract_content_filter_info` only needs `content_filter_results` for completion filters, and Azure prompt-level filters return HTTP 400 `BadRequestError` before streaming starts, already caught by `is_content_filter`).
   - Also keep `ContentFilterMiddleware` checking both exception path and `finish_reason == "content_filter"` on aggregated `AIMessage` (defensive coverage for both Azure and OpenAI-compatible providers).
   - **Critical mid-stream reset hook in `ContentFilterMiddleware._fallback_end`:** Because `ContentFilterMiddleware.awrap_model_call` catches `ValueError(_AZURE_CONTENT_FILTER_MSG)` and `aafter_model` exits `orchestrator` cleanly without raising (`on_chat_model_error` is NOT emitted in `astream_events`), `_fallback_end` MUST call `await _emit_custom_event("salon_stream_reset", {})` so `stream_graph_events` immediately wipes any partial flagged tokens from the customer's UI before `prepare_approval` and `_publish` run!

---

### 5.5 Realtime Events, Streaming Filter, Activity Status & Reconnect (`turn/{events,stream,run,types}.py`, `socketio_service.py`)

#### Event Types (Scoped with `client_message_id` except `complete`)
| Event | Payload | When Emitted |
|---|---|---|
| `turn_started` | `{}` | Turn admitted (unchanged) |
| `status` *(new)* | `{"label": str}` | Non-tool activity transitions (e.g., `"Đang kiểm tra dữ liệu…"` when tools finish and Orchestrator prepares the reply) |
| `tool_started` | `{"name": str, "label": str}` | When a visible tool begins |
| `tool_finished` | `{"name": str, "label": str, "ok": bool}` | When that tool ends |
| `token` *(new)* | `{"text": str}` | Each non-empty text delta from Orchestrator's streaming reply |
| `stream_reset` *(new)* | `{}` | Only when an in-progress streamed draft must be discarded (transient `ModelRetryMiddleware` retry after partial tokens, mid-stream `content_filter`, or fallback recovery after partial tokens) |
| `complete` | `{answer, client_message_id, turn_id, thread_id, thread_day, interrupt}` | Durable final reply (unchanged schema!) |
| `error` | `{message, code?}` | Unrecoverable turn error (unchanged) |

#### Exact Streaming & Filtering Rules (`turn/events.py` & `turn/stream.py`)
1. **Token extraction (`token_event` — stateful whitespace preservation):**
   - Handle `raw.get("event") == "on_chat_model_stream"` where `"orchestrate"` is in `(raw.get("tags") or ())`. (Subagent and summary models do not carry `"orchestrate"`, and are `streaming=False` anyway.)
   - Also handle `raw.get("event") == "on_custom_event"` with `raw.get("name") == "salon_token"` (used by `finalize_reply` to stream trailing deterministic expired-queue / Option-B drop notices seamlessly before `complete`).
   - Extract `chunk = (raw.get("data") or {}).get("chunk")` for `on_chat_model_stream`, extracting plain text delta cleanly (supporting both `str` content and list-of-text-blocks content).
   - **Stateful whitespace rule:** Skip empty/whitespace-only deltas **only** while `emitted_tokens` is `False` (before the first visible character of this model call); once `emitted_tokens` is `True`, preserve whitespace-only tokens (`" "`, `"\n"`) verbatim so word spacing and paragraph breaks are never dropped!
2. **`stream_reset` triggers (4 complete paths — zero blind spots):**
   - Track `emitted_tokens: bool` in `stream_graph_events`:
     1. **Preamble before tool call (immediate wipe, zero 3–5s stall):** If a chunk carries non-empty `tool_call_chunks` OR `on_tool_start` fires while `emitted_tokens` is `True`, emit `AgentEvent("stream_reset", {})` immediately and set `emitted_tokens = False`.
     2. **Mid-stream `ModelRetryMiddleware` retry:** If a new `on_chat_model_start` with tag `"orchestrate"` fires while `emitted_tokens` is `True`, emit `AgentEvent("stream_reset", {})` **first** (before any `"status"` event so the frontend exits `"streaming"` cleanly!) and set `emitted_tokens = False`.
     3. **Mid-stream `ContentFilterMiddleware` or `finalize_reply` fallback:** Translate `on_custom_event` (`name == "salon_stream_reset"`) into `AgentEvent("stream_reset", {})` whenever `emitted_tokens` is `True`, and set `emitted_tokens = False`.
     4. **Guaranteed safety net in `turn/run.py::_graph_turn`:** If `running.streamed_text` is non-empty when `answer.source == "code"` OR inside `except Exception` (before `recover_fallback` / `error`), emit `AgentEvent("stream_reset", {})`.
3. **Clean Activity Progress ("đang thực hiện gì") — Preserving Wire Telemetry & Filtering Display Noise in Frontend:**
   - **Keep backend `TOOL_LABELS` and `tool_started`/`tool_finished` wire events 100% intact** (`turn/events.py`): `evals/runner.py:215` populates `TurnRecord.tools` exclusively from `tool_started` events, and existing backend/Socket.IO tests rely on full tool events. Preserving them on the wire keeps eval diagnostics, Langfuse/test visibility, and wire compatibility untouched.
   - **Fill the post-tool waiting gap on the backend (`status` event):** When `on_chat_model_start` fires with tag `"orchestrate"` **after** at least one tool has run in this turn, emit `AgentEvent("status", {"label": "Đang đối chiếu dữ liệu…"})` (after any `stream_reset` if retrying). As soon as either the next `tool_started` OR the first `token` arrives, the frontend clears `statusLabel`.
   - **Deduplicate & calm visual display purely in frontend `ToolProgress.tsx`:** Keep `useAgentStream.ts`'s raw `steps` array 1-to-1 per `tool_started`/`tool_finished` invocation (preserving existing per-invocation regression guarantees in `useAgentStream.test.ts`), and let `ToolProgress.tsx` derive the clean customer-facing list:
     - Omit internal `parse_time` rows from visual display.
     - **Per-domain wrapper hiding (parallel-safe & failure-safe):** Hide a specialist wrapper ONLY when a concrete leaf tool from its **own domain** exists in `steps`:
       - `appointment_task` ↔ `find_free_slots | list_my_appointments | hold_slot | resolve_target`
       - `service_task` ↔ `search_services | get_service | list_services`
       - `shop_info_task` ↔ `get_shop_hours | get_shop_status | is_open_at`
       - **Never hide a failed wrapper (`done && !ok`)** unless a leaf in its own domain also failed. (Ensures parallel subagents keep spinning independently and pre-leaf failures stay visible.)
     - Collapse duplicate visible labels (e.g., two parallel `propose_*` calls both labeled `"Đang chuẩn bị đề xuất…"`) into one calm row: marked done only when all matching invocations finish, and failed if any failed.
     - Check `visibleSteps.length === 0` **after** filtering so `ToolProgress` returns `null` rather than an empty `<ul className="tools" />`.

#### Multi-Subscriber Fan-Out & Reconnect Mid-Stream Catch-Up (`turn/run.py` + `turn/types.py`)
- Today `turn/run.py::_execute` writes to a single `events: asyncio.Queue`, and a reconnecting subscriber attaching to `_RUNNING[turn_id]` gets `queue = None` (skipping the streaming loop entirely).
- **Design change:** Upgrade `RunningTurn` in `turn/types.py` to own live subscriber fan-out and replay state cleanly without race conditions:
  - Fields on `RunningTurn`: `queues: set[asyncio.Queue]`, `steps: list[dict]` (each `{name, label, done, ok}`), `status_label: str | None`, `streamed_text: str`.
  - Synchronous `RunningTurn.publish(event: AgentEvent) -> None`:
    - Updates replay state atomically:
      - `tool_started`: appends `{name, label, done: False, ok: True}`, sets `status_label = None`.
      - `tool_finished`: marks last matching unfinished step `done = True, ok = event.data.get("ok", True)`.
      - `status`: sets `status_label = event.data.get("label")` iff `not streamed_text`.
      - `token`: appends `event.data["text"]` to `streamed_text`, sets `status_label = None`.
      - `stream_reset`: clears `streamed_text = ""`, sets `status_label = None`.
    - Pushes `event` (`put_nowait`) to every queue currently in `self.queues`.
  - In `finished()` callback (`run.py`): push `None` sentinel to every queue in `running.queues` (and clear/mark closed).
  - **Race-free subscriber attach (`run_turn`):**
    1. For an attaching/reconnecting subscriber, wait for `await running.admitted.wait()` first, then emit `turn_started` **before** catch-up replay (never after!).
    2. In **one synchronous block with ZERO `await`** (guaranteed atomic on the asyncio event loop): check `if not running.task.done():` — ONLY then create `sub_queue = asyncio.Queue()`, seed it in strict order:
       - (a) for each step in `running.steps`, push `tool_started` and (if `step["done"]`) immediately `tool_finished`,
       - (b) if `running.status_label and not running.streamed_text`, push `status`,
       - (c) if `running.streamed_text`, push a single catch-up `token`,
       and add `sub_queue` to `running.queues`. *(If `running.task.done()` is already `True`, skip subscribing — avoids the infinite-hang race where `finished()` already ran during `admitted.wait()`!)*
    3. Always wrap the drain loop in `try ... finally: running.queues.discard(sub_queue)` so disconnected sockets never leak queues.
- `socketio_service.py` requires **zero special-case logic** because `_stream` already forwards every `event.type` with `{**event.data, **scope}` (and `complete` unchanged)!

---

### 5.6 Frontend Streaming & Activity UI (`frontend/src/hooks/useAgentStream.ts`, `ChatScreen.tsx`, `ToolProgress.tsx`)

#### `useAgentStream.ts` State & Transitions (Zero Stale Closures)
- Extend `Phase`: `export type Phase = "idle" | "thinking" | "tool" | "streaming";`
- Maintain `phaseRef = useRef<Phase>("idle")` kept in sync via a small `updatePhase(next: Phase)` helper (`phaseRef.current = next; setPhase(next);`) so Socket.IO handlers registered inside `useEffect([beginTurn, sendNext])` NEVER read a stale React `phase` state!
- Maintain `hadLiveStreamRef = useRef(false)`: reset to `false` on `beginTurn()` and `onStreamReset()`, set to `true` on `onToken()`.
- Add optional `animateReveal?: boolean` on `ChatMessage` (never set on user messages, live-streamed bot messages, or past history messages).
- Expose two new fields alongside existing return values (backward-compatible additions):
  - `streamingText: string` (live accumulated text of the currently streaming reply; `""` when not streaming)
  - `statusLabel: string | null` (current Vietnamese activity label, e.g. `"Đang đối chiếu dữ liệu…"`)
- Register handlers for `"status"`, `"token"`, and `"stream_reset"` (all guarded by `isActive(data)` just like `tool_started`/`tool_finished`!):
  - `beginTurn(kind?: "message" | "button")`: resets `steps = []`, `streamingText = ""`, `hadLiveStreamRef.current = false`, `statusLabel = kind === "button" ? "Đang xử lý…" : "Đang đọc tin nhắn…"`, `failed = false`, `updatePhase("thinking")`.
  - `onStatus(data)`: if `isActive(data)` and `phaseRef.current !== "streaming"`, set `statusLabel = data.label || null`.
  - `onToolStarted(data)`: `updatePhase("tool")`, `statusLabel = null`, defensively clear `setStreamingText("")` and `hadLiveStreamRef.current = false` (in case a preamble preceded a tool call), append `{ name: data.name, label, done: false, ok: true }` to raw `steps` (keeping 1-to-1 per-invocation tracking intact; visual grouping/deduplication happens in `ToolProgress.tsx`).
  - `onToolFinished(data)`: marks matching step `done: true, ok: data.ok ?? true` (unchanged semantics).
  - `onToken(data)`: if `isActive(data)` and `typeof data.text === "string"` and `data.text.length > 0`, `hadLiveStreamRef.current = true`, `updatePhase("streaming")`, `statusLabel = null`, `setStreamingText((prev) => prev + data.text)`.
  - `onStreamReset(data)`: if `isActive(data)`, `hadLiveStreamRef.current = false`, set `streamingText = ""`, `statusLabel = "Đang chuẩn bị câu trả lời…"`, if `phaseRef.current === "streaming"` call `updatePhase("thinking")`.
  - `onComplete(data)`: atomically and **synchronously** commits `{ id: data.turn_id, role: "bot", text: data.answer, ...(hadLiveStreamRef.current ? {} : { animateReveal: true }) }` into `messages` (keeping all existing synchronous `useAgentStream.test.ts` assertions green!), resets `hadLiveStreamRef.current = false`, clears `streamingText = ""`, `statusLabel = null`, `steps = []`, `updatePhase("idle")`, and sets `interrupt = data.interrupt` — React batches these updates into a single render so a live streaming bubble seamlessly becomes the committed message with **zero flicker and zero duplication**, while a non-streamed template/code reply (`button_reply`, `code_fallback_reply`, composer-lock refusal) triggers smooth frontend progressive reveal.
  - `onError(data)`: resets `hadLiveStreamRef.current = false`, clears `streamingText = ""`, `statusLabel = null`, `steps = []`, `updatePhase("idle")`, sets `failed = true`.

#### `ChatScreen.tsx`, `MessageBubble.tsx` & `ToolProgress.tsx` Rendering
- **Contiguous live activity region:** Render `ToolProgress`, the calm activity status indicator, and the live streaming `MessageBubble` together (avoid splitting `ToolProgress` and activity status across `ConfirmButtons`).
- **While `phase === "thinking"` or (`phase === "tool"` with `statusLabel`):**
  - Show the calm bot activity indicator (`BotAvatar` + visible `>= 19px` Vietnamese `statusLabel ?? "Đang đọc tin nhắn…"` — replacing the legacy `<span className="sr-only">Con đang đọc tin nhắn ạ</span>` which used forbidden `"Con"` — + subtle 3-dot pulse wrapped cleanly so `.dot` CSS animation selectors stay intact, with `role="status"`).
- **While `phase === "streaming"` and `Boolean(streamingText)`** *(defensive `Boolean(streamingText)` check so partial test mocks never throw)*:
  - Keep completed `ToolProgress` above (cleared on `complete`), and render a live `<MessageBubble role="bot" text={streamingText} streaming />` (add `streaming?: boolean` and `animateReveal?: boolean` to `MessageBubbleProps`; subtle blinking caret disabled under `prefers-reduced-motion: reduce`; `MessageBubble.css` already has `white-space: pre-wrap`, preserving `\n\n` drop notices cleanly).
  - Keep `ConfirmButtons` disabled whenever `phase !== "idle"` (already covers `"streaming"`).
  - Auto-scroll effect includes `[messages, steps, phase, statusLabel, streamingText]`, uses `behavior: reduce || phase === "streaming" ? "auto" : "smooth"`, and skips forced scroll if the customer intentionally scrolled up (>120px from bottom, with `scrollHeight === 0` fallback for jsdom tests).
- **Smooth template/code reveal in `MessageBubble.tsx` (`animateReveal === true`):**
  - Passed ONLY from `ChatScreen.tsx` (`animateReveal={m.animateReveal}` — `PastChatScreen.tsx` never passes it, so chat history never animates).
  - When `animateReveal` is `true` and `prefers-reduced-motion: reduce` is NOT active: progressively reveal `text` in smooth word/2-word chunks (~25–30ms per tick, completing a typical 15-word Vietnamese confirmation sentence in ~0.4–0.5s) with the same subtle blinking caret while revealing, then drop the caret once complete (clean up timers on unmount or `text` change; if `prefers-reduced-motion: reduce` is active, render full `text` immediately on first paint).
  - Set `aria-label={text}` while mid-reveal (or wait until done) so screen readers always have the full accessible sentence, and ensure existing `MessageBubble.test.tsx` / `ChatScreen.test.tsx` tests (which do not pass `animateReveal: true`) render synchronously with zero breakage.
- **On `complete`:** `streamingText` resets to `""`, `steps` clears, the committed `MessageBubble` stays in place (or smoothly reveals if `animateReveal: true`), and if `interrupt` is non-null, `ConfirmButtons` + composer lock appear immediately below it as today.

---

## 6. Decisions Made vs. Left to the Builder

### Owner Decisions (Locked)
- Swap verification before writing (`Tools → Ground & Verify DB → Stream`), **no post-hoc verification** and **no text retraction** for normal turns.
- **No model thinking / CoT** — only show clear Vietnamese activity status ("đang thực hiện gì").
- **Approach 1** (single Orchestrator + upgraded pre-write DB grounding in `ContextMiddleware` + tightened prompt + `streaming=True`).
- **Smooth progressive reveal (`animateReveal`) for instant template/code replies** (`button_reply`, `code_fallback_reply`, composer-lock refusal) purely on the frontend, keeping backend `decision` node instant (~0.1s, 0 LLM cost, 0 artificial sleeps).

### Architect Calls (For Owner Confirmation While Reading)
1. **Keep a zero-LLM `finalize_reply` node** strictly to catch broken exits (empty reply or `invalid_tool_calls`, emitting `salon_stream_reset` first in case preamble text preceded malformed tool JSON), anchor `recover_fallback`, and deterministically stream-append expired-queue / Option-B drop notices, while never checking, rewriting, or retracting a single character of a valid streamed reply.
2. **Deterministic trailing stream-append for expired-queue & Option-B drop notices:** Because `evals/data/{booking,flows}.json` has 0 scenarios exercising expiry/Option-B drops and `turn/run.py` permanently sets `dropped_reported = True` after every typed turn, `finalize_reply` emits `\n\n{notices}` as a final `token` chunk via `adispatch_custom_event("salon_token", ...)` (and keeps them out of `<verified_db_state>` to avoid duplicates) — 0% retraction, 100% delivery guarantee.
3. **Keep backend `tool_started`/`tool_finished` wire events intact and filter/dedupe purely in `ToolProgress.tsx`:** Preserves `evals/runner.py` tool diagnostics (`TurnRecord.tools`), backend Socket.IO contracts, and `useAgentStream.test.ts` per-invocation tracking while still giving elderly customers a calm, deduplicated 2–3 line progress list (omitting `parse_time` and generic parent wrappers once leaf tools appear) plus the backend `status` event (`"Đang đối chiếu dữ liệu…"`).
4. **Keep a 2-line read-only `is_verify_hint` compatibility filter** so any historical thread checkpoints persisted before rollout never misclassify old hint messages as customer turns.
5. **Multi-subscriber fan-out & atomic mid-stream reconnect catch-up** on `RunningTurn` (single synchronous seed + subscribe block guarded by `not running.task.done()`) so a client that briefly drops Wi-Fi/4G mid-stream never misses tokens, gets stuck spinners, or hangs on a finished turn.

### Left to the Builder
- Exact file organization when slimming `app/agents/salon/orchestrator/verify.py` (whether to keep `code_fallback_reply` + `has_machine_timestamp` + DB-state builders in a renamed `grounding.py` / `fallback.py` or slim `verify.py` in place, while keeping 1-way DAG green).
- Exact CSS styling for the subtle streaming caret and activity status line (staying within existing WCAG AA/AAA tokens and `prefers-reduced-motion`).
- Exact unit/integration test layout and fake streaming model fixtures.

---

## 7. Verification Plan

1. **Offline Automated Verification (Mandatory before completion):**
   - Backend: `.venv/bin/ruff check app tests` (0 errors) and `.venv/bin/pytest -q` (100% pass, including:
     - `tests/test_write_fence.py`, `tests/test_regex_budget.py`, `tests/salon/test_architecture_fence.py`, `tests/test_llm_limits.py`
     - `tests/salon/test_prompts.py` (drop `VERIFIER_SYSTEM_PROMPT` & `test_guard_hints_are_english`, keep all English & `ORCHESTRATOR_PROMPT` invariants)
     - `tests/test_socketio_chat.py` (remove `TruthVerdict` import and update the legacy `assert "token" not in events` check to verify `token`/`status`/`stream_reset` forwarding)
     - `tests/fakes.py` (`ScriptedChatModel._astream` preserves `response_metadata` and `invalid_tool_calls`)
     - New/updated tests for: two-zone `<context>` XML tag preservation + `_untagged` injection resistance, read-only `peek_live_pending` + same-turn pending card, `Verified prices` covering `get_service`/`search_services`/`list_services`, stateful whitespace `token` streaming + preamble/retry/`content_filter`/`finalize_reply` `stream_reset`, multi-subscriber fan-out & race-free reconnect catch-up, Azure streaming `content_filter` on singleton `_SalonAzureChatOpenAI`, and `finalize_reply` trailing drop notices + full-history snapshot return).
   - Frontend: `cd frontend && npm test` and `npm run build` (100% pass, including updated/new tests in `useAgentStream.test.ts` [stale-closure `onStatus`, `token`, `stream_reset`, button `beginTurn`, `animateReveal` flag set only when no live tokens streamed], `MessageBubble.test.tsx` [progressive word reveal, `prefers-reduced-motion` instant render, timer cleanup], `ChatScreen.test.tsx` [remove `"Con"` assertion, add `"streaming"` disable check & scroll-up guard], `ToolProgress.test.tsx` [per-domain wrapper hiding, parallel subagents, pre-leaf failure, `parse_time` filtering]).
2. **Live Azure Eval Verification (Only after explicit owner approval):**
   - Run the full 20-scenario live Azure eval and compare against the `d341dd8` baseline (20/20 PASS, 207 calls, 431.35s, \$0.2726, `0` missing usage calls): verify **20/20 PASS** with zero hallucinated confirmations/prices/ISO dates, `0` missing usage calls, lower total LLM calls, lower latency, and lower cost.
