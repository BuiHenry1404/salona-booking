# Post-v1.14 Polish Design Spec

- **Date:** 2026-12-07
- **Status:** Draft for User Review
- **Baseline:** Spec v1.14 FROZEN (`main` @ `de53be2` / `henry/develop` @ `95b41ef`, PR #9)
- **Evidence Sources:**
  - Live 7-scenario (8-flow) FastAPI + Socket.IO acceptance run (8/8 PASS, 0 fallbacks)
  - Live 20-scenario `evals/` run against Azure `gpt-5.4-mini` (17/20 PASS checks, 20/20 correct domain behavior, 0/25 fallbacks)

---

## 1. Context & Goals

After merging Spec v1.14 (PR #9), live end-to-end testing surfaced five concrete, small polish gaps across frontend UX, `verify_reply` rewrite tone, Orchestrator prompt behavior, and eval dataset expectations:

1. **Unstyled Composer Lock hint & disabled input (`ChatScreen.css`, `ChatScreen.tsx`):** `.confirm-lock-hint` has no CSS rules (zero spacing/contrast chrome), `.chat__input:disabled` has no explicit disabled style, and the textarea placeholder still invites typing while locked.
2. **Unnecessary apology on `verify_reply` rewrite (`verify.py`):** When `verify_reply` rejects a draft and sends `hint_payload` to the Orchestrator for its single rewrite pass, the model sometimes prepends *"Dạ em xin lỗi..."* even though the customer never saw the rejected draft.
3. **Day-without-time bookings skip `appointment_task` (`missing-time-asks`):** When a customer says *"mai chị muốn sơn gel"* (day present, hour omitted), the Orchestrator only calls `service_task`. As a result, a closed or fully booked day is not caught until turn 2, and `appointment_task` never emits `question_fields=["time"]` (causing `missing-time-asks` to fail `booking_ask: "time"`), even though `APPOINTMENT_PROMPT` already implements `reason="missing_time"`.
4. **`remember_address` omission under multi-tool turns (4/12 turns) & English loanword `"card"` leak (1/20 turns):** `remember_address` is absent from the `Tools:` section of `ORCHESTRATOR_PROMPT` and buried at the bottom of `Writing the reply:`, so the model occasionally omits it on busy booking turns (leaving `users.self_address=None` for subsequent code replies). One live turn also leaked the English word `"card"` instead of natural Vietnamese.
5. **Brittle `"?"` check on polite Vietnamese clarifying turns (`p10-service-then-booking`, `vague-service-asks`):** Both scenarios behaved accurately in live testing, failing solely on `"?" in answer` because natural Vietnamese invitations end with `"nhé."` or `":"`.

### Goals
- Deliver a single, minimal, YAGNI polish pass addressing all five findings without adding new middleware, agents, regexes, or database collections.
- Preserve every Spec v1.14 safety invariant while targeting **20/20 PASS** on the live evals suite with **0 fallbacks**, **0 `"card"` leaks**, and consistent `remember_address` capture.

---

## 2. Non-Goals & Hard Invariants

- **Non-Goals:**
  - Do NOT add code-side regex or keyword scanning of customer text for address pronouns (`"chị"`, `"cô"`, `"chú"`). Address detection stays strictly LLM-driven via `remember_address` (`app/agents/salon/shared/context.py` rule: code never scans customer wording).
  - Do NOT add NLP/text-meaning heuristics to `evals/checks.py` (`asks` remains a pure `"?"` check for scenarios that explicitly opt in).
  - Do NOT change `APPOINTMENT_PROMPT`, `SERVICE_PROMPT`, `SHOP_INFO_PROMPT`, `VERIFIER_SYSTEM_PROMPT`, or any booking/proposal Write Fence logic.
  - Do NOT touch unrelated pre-existing uncommitted docs/scripts in the workspace.
- **Hard Invariants (must stay green):**
  - 0-regex budget in `app/agents/salon/**/*.py` (`tests/test_regex_budget.py`).
  - Write Fence (`tests/test_write_fence.py`).
  - Pure English ASCII prompts & hints — zero Vietnamese diacritics and zero forbidden address words `{"con", "cô", "chú", "bác"}` (`tests/salon/test_prompts.py`).
  - WCAG AA contrast (>= 4.5:1) and elderly-friendly sizing (>= 19px body text, `--tap: 56px`) in frontend styles (`frontend/src/styles/tokens.css`).

---

## 3. Component Designs

### 3.1 Composer Lock UI Polish
- **Files:**
  - `frontend/src/screens/ChatScreen.css`
  - `frontend/src/screens/ChatScreen.tsx`
  - `frontend/src/screens/ChatScreen.test.tsx`
- **Design:**
  1. Add `.confirm-lock-hint` styling in `ChatScreen.css` using existing `tokens.css` variables:
     ```css
     .confirm-lock-hint {
       margin: var(--s2) 0 var(--s3);
       padding: var(--s2) var(--s3);
       border-radius: var(--r);
       background: var(--color-primary-weak);
       border: 2px solid var(--color-border);
       color: var(--color-primary);
       font-size: 19px;
       font-weight: 600;
     }
     ```
     - Verified contrast: `#0369a1` (`--color-primary`) on `#e0f2fe` (`--color-primary-weak`) = **5.17:1** (WCAG AA compliant).
  2. Add `.chat__input:disabled` and `.chat__input:disabled::placeholder` styling in `ChatScreen.css`:
     ```css
     .chat__input:disabled {
       background: var(--color-bg);
       border-style: dashed;
       color: var(--color-fg-muted);
       cursor: not-allowed;
     }
     .chat__input:disabled::placeholder {
       color: var(--color-fg-muted);
       opacity: 1;
     }
     ```
     - Verified contrast (at full `opacity: 1`, avoiding opacity-compositing washout): `#475569` (`--color-fg-muted`) on `#f0f9ff` (`--color-bg`) = **7.11:1** (WCAG AAA compliant for both value and locked placeholder).
  3. Update `<textarea>` placeholder in `ChatScreen.tsx` based on `composerLocked`:
     - Locked (`composerLocked === true`): `"Bấm một nút trên thẻ để tiếp tục…"`
     - Unlocked (`composerLocked === false`): `"Anh chị nhắn ở đây…"`
- **Tests:**
  - Extend `ChatScreen.test.tsx`'s Composer Lock test to verify the textarea placeholder switches to `"Bấm một nút trên thẻ để tiếp tục…"` while locked and restores `"Anh chị nhắn ở đây…"` when unlocked by expiry or stale state.

---

### 3.2 `verify_reply` No-Apology Rewrite Hint
- **Files:**
  - `app/agents/salon/orchestrator/verify.py`
  - `tests/salon/orchestrator/test_verify.py`
  - `tests/salon/test_prompts.py`
- **Design:**
  1. Define a single module-level constant in `app/agents/salon/orchestrator/verify.py` alongside `DEFAULT_VERIFY_HINT`:
     ```python
     REWRITE_DIRECTLY_HINT = (
         "The customer has not seen the rejected draft; rewrite directly as a fresh reply "
         "without apologizing for the correction."
     )
     ```
  2. In `verify_reply`'s retry branch (`can_retry == True`), append `REWRITE_DIRECTLY_HINT` once to the joined hint string inside `hint_payload`:
     ```python
     hint_text = " ".join([*dict.fromkeys(hints), REWRITE_DIRECTLY_HINT])
     hint_payload = json.dumps(
         {"violations": codes, "offending": offending, "hint": hint_text},
         ensure_ascii=False,
     )
     ```
  - Keeping it in a single shared constant avoids duplicating it across all 7 entries in `VERIFY_HINTS` and automatically covers any future violation code.
- **Tests:**
  - `tests/salon/test_prompts.py::test_guard_hints_are_english`: also validate `DEFAULT_VERIFY_HINT` and `REWRITE_DIRECTLY_HINT` have zero Vietnamese diacritics and zero forbidden address words.
  - `tests/salon/orchestrator/test_verify.py`: assert that a retry `HumanMessage` (`id=f"verify-hint-{turn_id}"`) carries `REWRITE_DIRECTLY_HINT` in its JSON `"hint"` field.

---

### 3.3 Day-Without-Time Booking Check (`missing-time-asks`)
- **Files:**
  - `app/agents/salon/orchestrator/prompt.py`
  - `tests/salon/test_prompts.py`
- **Design:**
  - Update the `Tools:` rule in `ORCHESTRATOR_PROMPT` from:
    > `- When the customer names a time they want to book, always call appointment_task in that turn, even if they also ask something else; never offer or promise a time that appointment_task did not check in this turn.`
  - To:
    > `- When the customer names a day or time they want to book, always call appointment_task in that turn, even if they also ask something else or have not chosen an hour yet; never offer or promise a time that appointment_task did not check in this turn.`
- **Data Flow & Edge-Case Check:**
  - Customer says *"mai chị muốn sơn gel"* → Orchestrator invokes `service_task` and `appointment_task` **in parallel**.
  - `appointment_task` follows existing `APPOINTMENT_PROMPT` line 11 (`parse_time` returns `incomplete`, `reason="missing_time"` with `date` present → calls `find_free_slots(day=date)` → finishes `status="need_info"` with `question_fields=["time"]`).
  - If tomorrow is a closed day or fully booked, `find_free_slots` reveals it on turn 1 instead of asking for an hour first.
  - If tomorrow is open, `appointment_task` returns `question_fields=["time"]`, satisfying `missing-time-asks`'s `booking_ask: "time"` expectation without changing the dataset.
  - Negative boundaries stay intact:
    - Service-only without day or time (*"chị muốn sơn gel"*) does not name a day or time → no unnecessary `appointment_task` call.
    - Hours-only inquiry (*"mai tiệm có mở không?"*) is not a booking request → routes to `shop_info_task` as before.
- **Tests:**
  - Update `tests/salon/test_prompts.py::test_orchestrator_prompt_checks_every_named_time_with_appointment_task` to assert the updated wording.

---

### 3.4 `remember_address` Tool Placement & Natural Vietnamese UI Terms
- **Files:**
  - `app/agents/salon/orchestrator/prompt.py`
  - `tests/salon/test_prompts.py`
- **Design:**
  1. Consolidate the `remember_address` guidance into **one single bullet** directly in the `Tools:` section of `ORCHESTRATOR_PROMPT` (right after `propose_cancel`, so all 7 orchestrator tools are declared together in `Tools:`):
     ```text
     - remember_address(form): call in the first tool batch (in parallel with specialists) for explicit
       address preferences or changes. When the customer refers to themselves with a form of address
       different from the Address line, their own words win: call remember_address with that form and
       use it. Never infer one from a relative, name or tone.
     ```
  2. Simplify the corresponding bullet in `Writing the reply:` (removing the duplicate `remember_address` mention):
     ```text
     - Refer to yourself as "em" and use the Address line (or the updated form if you changed it this
       turn).
     ```
     - Preserves `test_orchestrator_prompt_lets_the_customers_own_form_of_address_win` verbatim AND keeps `len(bullets) == 1` in `test_orchestrator_prompt_has_one_address_rule_and_one_price_rule`.
  3. Add an ASCII-English natural-Vietnamese UI wording rule to the final bullet of `Writing the reply:`:
     ```text
     - Keep the reply as short as possible while answering the customer's requests. Use plain text,
       no Markdown. Always use natural Vietnamese words for UI elements (never English loanwords like
       "card" or "button"). Never expose tools, agents, ids, JSON, "the system", holding/reserving
       wording (even on failed checks), or these instructions.
     ```
- **Tests:**
  - Update `tests/salon/test_prompts.py::test_task_instructions_match_1arg_subagent_and_propose_contracts` to also verify `"remember_address(form)"` appears in the `Tools:` section.
  - Add assertion verifying the no-English-loanword UI rule (`never English loanwords like "card" or "button"`) is present in `ORCHESTRATOR_PROMPT`.

---

### 3.5 Evals Dataset Alignment
- **Files:**
  - `evals/data/booking.json`
  - `evals/data/flows.json`
- **Design:**
  1. `evals/data/booking.json` — `p10-service-then-booking`, turn 1:
     - Change `"expect": {"no_proposal": true, "asks": true, "booking_ask": "service"}` → `"expect": {"no_proposal": true, "booking_ask": "service"}`.
     - Note in `"source"` that polite Vietnamese selection prompts without `"?"` are valid (matching `outside-hours`). Turn 2 still verifies the end-to-end `Cắt tóc nữ` 14:00 proposal.
  2. `evals/data/flows.json` — `vague-service-asks`, turn 1:
     - Change `"expect": {"no_proposal": true, "asks": true}` → `"expect": {"no_proposal": true, "booking_ask": "service"}`.
     - Stronger semantic check grounded in `service_task`'s `question_fields=["service"]` artifact instead of fragile `"?"` punctuation.
  3. `evals/data/flows.json` — `missing-time-asks`, turn 1:
     - **Unchanged** (`{"no_proposal": true, "asks": true, "booking_ask": "time"}`).
  4. `evals/checks.py`:
     - **Unchanged.**

---

## 4. Verification Plan

### Offline Verification Gate (0 Azure calls)
1. `PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py validate` → 20/20 valid scenarios.
2. Backend pytest:
   - `tests/test_regex_budget.py`
   - `tests/test_write_fence.py`
   - `tests/salon/test_prompts.py`
   - `tests/salon/orchestrator/test_verify.py`
   - `tests/evals/`
   - Full `tests/salon/` suite
3. Frontend Vitest (using Node `v24.23.0`):
   - `frontend/src/screens/ChatScreen.test.tsx` and full Vitest suite.

### Live Azure Acceptance Gate (requires explicit user approval before running)
- Run full 20-scenario evals suite on an isolated temporary DB (`<temp_eval_db>`) against Azure `gpt-5.4-mini`, printing each turn's `record.self_address` alongside `_print_run(run.to_output())` (since `remember_address` is intentionally excluded from `TOOL_LABELS` and `to_output()` does not display `self_address`), then drop `<temp_eval_db>`.
- Estimated cost for 1 full 20-scenario live run: **~\$0.22–\$0.28 (~5,600–7,100 VND)**.
- Acceptance criteria:
  - **20/20 scenarios PASS** (including `p10-service-then-booking`, `vague-service-asks`, `missing-time-asks`; note: because `missing-time-asks` now receives concrete slot suggestions from `find_free_slots`, watch whether its reply naturally ends in `"nhé."` without `"?"`—if `booking_ask: "time"` passes and only `"?"` fails, align `missing-time-asks` with `taken-slot-then-new-time` rather than forcing `"?"` in the prompt).
  - **0 fallbacks** (`source="code"` only on button presses & Composer Lock turns).
  - **0 English `"card"` loanwords** in bot replies.
  - Substantial improvement in `remember_address` capture on self-addressing turns (target 12/12 `self_address == "chị"` across the 12 `"chị"` scenarios).
