# Bug 1 (`vague-service-asks`), Whole-Word Service Search & `service_task` Purpose Guard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate false-positive substring matches in `ServiceCatalogService`, unify strict `full`-match service grounding across `lifecycle.py` and `middleware/context.py`, add server-stamped `purpose` (`"book" | "change_service" | "inquiry"`) to `service_task` with Check 4b fail-closed guards, add `service_query_unmatched` to `resolve_target`, register `"defender_for_ai"` in `KNOWN_FILTER_CATEGORIES`, clean up 65 leftover `salona_*` MongoDB databases, and sync `salon_booking` aliases.

**Architecture:** Replace raw bidirectional substring search with a pure-Python 0-regex whole-word contiguous token-sequence matcher returning `MatchType = Literal["full", "partial"]`. Share one grounding helper (`grounded_service_rows`) between `booking/lifecycle.py` and `orchestrator/middleware/context.py` so only `get_service` and 1-hit `full` `search_services` auto-ground. Add strict-schema `purpose` to `service_task`, stamp it onto `ToolMessage.artifact` in `run_subagent`, and scope Check 4b (`service_needs_clarification` / `service_lookup_failed`) by matching `kind` -> `want_purpose` so vague bookings and service changes cannot slip through with `service_ids=[]` without ever blocking price inquiries, `reschedule-own-appointment`, or mixed move+book turns.

**Tech Stack:** Python 3.12, Pydantic v2, Motor/PyMongo, LangChain / LangGraph, pytest-asyncio, ruff.

**Spec:** `docs/superpowers/specs/2026-12-12-bug1-service-search-clarification-design.md`

## Global Constraints

- **0 regexes** in `app/agents/salon/**/*.py` (`tests/test_regex_budget.py`) and **0 regexes** in `app/services/service_catalog.py`.
- **Write Fence** (`tests/test_write_fence.py`) MUST pass unmodified.
- **Pure English prompts & tool descriptions** (`tests/salon/test_prompts.py`): zero Vietnamese diacritics and zero forbidden address words (`{"con", "cô", "chú", "bác"}`) across every `*_PROMPT` constant and every orchestrator tool/arg description.
- **OpenAI `strict=True` tool schemas** (`tests/salon/orchestrator/test_tool_rules.py`): for every orchestrator tool, `set(params["required"]) == set(params["properties"])` and `"default"` must not appear in serialized parameters.
- **Sequential backend pytest** (tests share `chatbot_test_db`; never run parallel pytest processes against MongoDB).
- **Never run paid live Azure evals** (`scripts/eval_langfuse.py run`) without explicit user confirmation.
- **Database cleanup safety:** drop ONLY local MongoDB databases whose name starts with `"salona_"`; never touch `salon_booking`, `salon_booking_eval`, `chatbot_test_db`, `admin`, `config`, or `local`.

## Review Focus

1. **Compound-word diacritic contrast (`"cắt da tay"` vs `"Đá"`):** An accented query containing a naturally unaccented Vietnamese word (`"da"`, `"tay"`) must NOT match a differently-accented service (`"Đá"`, `"Tẩy"`). Pinned in Task 1 (`tests/test_service_catalog.py`).
2. **Legacy checkpoint artifact compatibility:** Pre-deploy checkpoint `ToolMessage`s without `"match_type"` on 1-hit `search_services` or without `"purpose"` on `service_task` must remain compatible (missing `"match_type"` defaults to `"full"`; `purpose=None` fires Check 4b only on `need_info(["service"])`). Pinned in Task 2 (`tests/salon/shared/test_artifacts.py`, `tests/salon/booking/test_submit_proposal.py`).
3. **Mixed move + vague book isolation (`reschedule-own-appointment` & 2-request turns):** A ready `propose_move(service_ids=[])` keeping existing services must NOT be refused when `service_task(purpose="book")` in the same turn returns `need_info(["service"])` or errors. Pinned in Task 2 (`tests/salon/booking/test_submit_proposal.py`).
4. **Inquiry isolation under Check 4b:** A `service_task(purpose="inquiry")` returning `need_info(["service"])` or erroring (`timeout`) must NEVER trigger `service_needs_clarification` or `service_lookup_failed` on an unrelated `propose_book(service_ids=[])` or `propose_move(service_ids=[])`. Pinned in Task 2 (`tests/salon/booking/test_submit_proposal.py`).
5. **Check 4b fallback & eval parity:** When `service_task(purpose="book")` returns `status="ok"` with zero grounded rows (e.g., `list_services` fallback on `"làm móng"`), Check 4b's `service_needs_clarification` refusal stamps `artifact["question_fields"] == ["service"]` and `verify.py:_fallback_hints_from_turn` yields `"service"`. Pinned in Task 2 (`tests/salon/booking/test_submit_proposal.py`, `tests/salon/orchestrator/test_verify.py`).

---

### Task 1: Whole-Word Service Search (`search_with_match`) & Catalog Alias Cleanup

**Files:**
- Modify: `data/mock/services.json`
- Modify: `app/services/service_catalog.py`
- Test: `tests/test_service_catalog.py`

**Interfaces:**
- Consumes: `normalize_for_match`, `strip_diacritics` from `app/core/text.py`; `Service` from `app/models/service.py`.
- Produces:
  - `MatchType = Literal["full", "partial"]` in `app/services/service_catalog.py`.
  - `ServiceCatalogService.search_with_match(self, text: str) -> list[tuple[Service, MatchType]]`.
  - `ServiceCatalogService.search(self, text: str) -> list[Service]` (returns `[svc for svc, _ in await self.search_with_match(text)]`).

- [ ] **Step 1: Write failing tests in `tests/test_service_catalog.py`**

Update `test_search_table` (changing `("sơn móng tay", ["Sơn thường"])` to `("sơn móng tay", [])` so `catalog.search()` explicitly pins the alias removal) and add `test_search_with_match_whole_word_diacritics_and_precedence`:

```python
@pytest.mark.parametrize(
    "text, expected",
    [
        ("sơn thường", [("Sơn thường", "full")]),
        ("son thuong", [("Sơn thường", "full")]),
        ("sơn móng thường", [("Sơn thường", "full")]),
        ("sơn móng tay", []),
        ("son mong tay", []),
        ("chị muốn làm móng", []),
        ("làm móng", []),
        ("móng tay", []),
        ("sơn gel", [("Sơn gel", "full")]),
        ("son gel", [("Sơn gel", "full")]),
        ("sơn móng gel", [("Sơn gel", "full")]),
        ("gel", [("Sơn gel", "partial")]),
        ("cắt tóc", [("Cắt tóc nam", "partial"), ("Cắt tóc nữ", "partial")]),
        ("cat toc", [("Cắt tóc nam", "partial"), ("Cắt tóc nữ", "partial")]),
        ("cắt tóc nam", [("Cắt tóc nam", "full")]),
        ("hấp dầu", [("Hấp dầu, phục hồi", "full")]),
        ("phục hồi", [("Hấp dầu, phục hồi", "full")]),
        ("úp móng", [("Úp móng / đắp bột", "full")]),
        ("cắt da", [("Cắt da, sửa móng", "full")]),
        ("móng chân", [("Chăm sóc móng chân", "partial")]),
        ("gội", [("Gội sấy", "partial")]),
        ("sơn thường và cắt tóc nữ", [("Sơn thường", "full"), ("Cắt tóc nữ", "full")]),
        ("   /// , ", []),
    ],
)
async def test_search_with_match_whole_word_diacritics_and_precedence(test_db, text, expected):
    catalog, _ = await _seeded(test_db)
    hits = await catalog.search_with_match(text)
    assert [(svc.name, level) for svc, level in hits] == expected


async def test_search_accented_query_does_not_strip_unaccented_words(test_db):
    catalog, _ = await _seeded(test_db)
    await catalog.upsert_many([
        _service(category="nail", name="Đá", aliases=[], price_min=20000, price_max=20000),
    ])
    hits = await catalog.search_with_match("cắt da tay")
    assert [(svc.name, level) for svc, level in hits] == [("Cắt da, sửa móng", "full")]
```

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `.venv/bin/pytest tests/test_service_catalog.py -q`
Expected: FAIL (`AttributeError: 'ServiceCatalogService' object has no attribute 'search_with_match'` and `"sơn móng tay"` mismatch).

- [ ] **Step 3: Update `data/mock/services.json`**

Edit the 4 alias lists in `data/mock/services.json`:
- `"Sơn thường"`: `"aliases": ["sơn móng thường"]` (remove `"sơn móng tay"`).
- `"Úp móng / đắp bột"`: `"aliases": ["úp móng", "đắp bột", "úp bột"]`.
- `"Cắt da, sửa móng"`: `"aliases": ["cắt da", "cắt da tay", "sửa móng"]`.
- `"Hấp dầu, phục hồi"`: `"aliases": ["hấp dầu", "phục hồi", "phục hồi tóc"]`.

- [ ] **Step 4: Implement whole-word `search_with_match` (0 regexes) in `app/services/service_catalog.py`**

Replace `_match_keys` / `_candidates_match` with the spec §4.1 pure-Python token-sequence helpers (`MatchType = Literal["full", "partial"]`, `_tokens`, `_has_diacritics`, `_contains_subseq`, `_match_level`):
- `_tokens(text)` splits `normalize_for_match(text)` on non-`isalnum()` characters (handles `/`, `,`, whitespace without regex).
- `use_bare = not any(_has_diacritics(tok) for tok in q_toks)` so accented queries never collapse `"da"` into `"đá"` or `"tay"` into `"tẩy"`.
- `_match_level` scans ALL `[service.name, *service.aliases]`, returning `"full"` immediately if any candidate token list is a contiguous subsequence of `qq`, else remembering `partial = True` if `qq` is a contiguous subsequence of any candidate token list.
- Add `async def search_with_match(self, text: str) -> list[tuple[Service, MatchType]]` iterating `await self.repo.find_active()` (preserving deterministic `(category, name)` order) and implement `async def search(self, text: str) -> list[Service]` by delegating to `search_with_match`.

- [ ] **Step 5: Run tests and lint**

Run: `.venv/bin/pytest tests/test_service_catalog.py -q && .venv/bin/ruff check app/services/service_catalog.py tests/test_service_catalog.py`
Expected: All tests in `tests/test_service_catalog.py` PASS, `ruff check` 0 errors, and `grep -n "import re" app/services/service_catalog.py` returns nothing.

- [ ] **Step 6: Commit**

```bash
git add data/mock/services.json app/services/service_catalog.py tests/test_service_catalog.py
git commit -m "feat(catalog): replace substring search with 0-regex whole-word full/partial matcher and clean aliases"
```

---

### Task 2: Subagent Signals (`match_type`, `service_query_unmatched`), Dispatch (`purpose`, `defender_for_ai`), Unified Grounding & Check 4b

**Files:**
- Modify: `app/agents/salon/subagents/service/tools.py`
- Modify: `app/agents/salon/subagents/appointment/tools.py`
- Modify: `app/agents/salon/subagents/dispatch.py`
- Modify: `app/agents/salon/shared/artifacts.py`
- Modify: `app/agents/salon/booking/lifecycle.py`
- Modify: `app/agents/salon/orchestrator/middleware/context.py`
- Modify: `app/agents/salon/orchestrator/verify.py`
- Test: `tests/salon/shared/test_artifacts.py`, `tests/salon/subagents/test_service.py`, `tests/salon/subagents/test_dispatch.py`, `tests/salon/subagents/test_appointment.py`, `tests/salon/booking/test_submit_proposal.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_verify.py`

**Interfaces:**
- Consumes: `ServiceCatalogService.search_with_match` and `MatchType` from Task 1.
- Produces:
  - `search_services(query: str) -> str` emitting `"services": [{**_view(svc), "match_type": match_type}, ...]`.
  - `resolve_target(...) -> str` emitting `"service_query_unmatched": bool`.
  - `KNOWN_FILTER_CATEGORIES` containing `"defender_for_ai"` in `app/agents/salon/subagents/dispatch.py`.
  - `run_subagent(..., purpose: str | None = None) -> ToolMessage` injecting `f"Purpose: {purpose}"` before `f"Orchestrator request: {request}"` in `base_parts` and stamping `artifact["purpose"] = purpose` when `purpose is not None`.
  - `grounded_service_rows(artifact: dict) -> list[dict]` in `app/agents/salon/shared/artifacts.py`.
  - Check 4b refusals `service_needs_clarification` (with `artifact["question_fields"] == ["service"]`) and `service_lookup_failed` in `booking/lifecycle.py:submit_proposal`.
  - `_fallback_hints_from_turn` in `orchestrator/verify.py` mapping `reason == "service_needs_clarification"` -> `"service"`.

- [ ] **Step 1: Write failing tests across the 7 test files**

1. `tests/salon/shared/test_artifacts.py` — `test_grounded_service_rows_enforces_single_full_search_and_get_service`:
   - `get_service` yields the service dict.
   - 1-hit `search_services` with `match_type="full"` yields the row; 1-hit with `match_type="partial"` yields `[]`; 1-hit with missing `match_type` (legacy checkpoint) yields the row.
   - Multi-hit `search_services` (even with `subagent_status="ok"` and all `"full"`) yields `[]`; `list_services` yields `[]`; error/stale entries are skipped.
2. `tests/salon/subagents/test_service.py` — `test_search_services_returns_match_type`:
   - `search_services("sơn gel")` returns 1 row with `"match_type": "full"`.
   - `search_services("cắt tóc")` returns 2 rows each with `"match_type": "partial"`.
   - `search_services("làm móng")` returns `{"query": "làm móng", "services": []}`.
3. `tests/salon/subagents/test_dispatch.py`:
   - `test_defender_for_ai_is_known_non_benign_zero_retry`: `extract_content_filter_info` extracts `triggers=("defender_for_ai",)` (not `"other"`), and `_retry_mode("service", info)` returns `None`.
   - `test_run_subagent_purpose_injected_into_base_parts_and_stamped_on_artifact`: calling `run_subagent(SERVICE, ..., purpose="book")` puts `"Purpose: book"` before `"Orchestrator request:"` on both Attempt 1 and Attempt 2 (`jailbreak_stripped`), and stamps `message.artifact["purpose"] == "book"` on both success and timeout/model_error.
4. `tests/salon/subagents/test_appointment.py` — extend `test_resolve_target_service_query_and_selected_day`:
   - `service_query="massage chân"` -> `res_none["service_query_unmatched"] is True` (both multi-booking and solo-booking users).
   - `service_query="sơn gel"` -> `res["service_query_unmatched"] is False`.
   - `selected_service_id=<id>` (with or without `service_query`) or empty `service_query` -> `service_query_unmatched is False`.
5. `tests/salon/booking/test_submit_proposal.py` — extend `_svc_msg(..., purpose: str | None = None, question_fields: list[str] | None = None)` (stamping `"purpose"` only when `purpose is not None` so existing tests keep exercising legacy `purpose=None` artifacts) and add `test_check_4b_and_strict_grounding_rules`:
   - 1-hit `search_services` with `match_type="partial"` -> `propose_book(sids=[id])` refused with `unverified_service`.
   - Multi-hit `search_services` with `subagent_status="ok"` -> `propose_book(sids=[id])` refused with `unverified_service`.
   - `service_task(purpose="book")` returning `list_services` with `status="ok"` (0 grounded rows) -> `propose_book(sids=[])` refused with `service_needs_clarification` AND `artifact["question_fields"] == ["service"]`.
   - `service_task(purpose="book")` returning `status="need_info", question_fields=["service"]` (even if one other service was grounded in same call) -> `propose_book(sids=[])` refused with `service_needs_clarification`, while `propose_book(sids=[grounded_id])` succeeds (`"proposed"`).
   - `service_task(purpose="change_service")` with `list_services`/`need_info` -> `propose_move(sids=[])` refused with `service_needs_clarification`.
   - **Review Focus #3 (Move isolation):** `service_task(purpose="book")` returning `need_info(["service"])` OR erroring (`status="error"`) -> `propose_move(target_id=..., sids=[])` SUCCEEDS (`"proposed"`).
   - **Review Focus #4 (Inquiry isolation):** `service_task(purpose="inquiry")` returning `status="ok"` (list), `need_info(["service"])`, OR `status="error"` -> `propose_book(sids=[])` and `propose_move(sids=[])` SUCCEED (`"proposed"`).
   - **Review Focus #2 (Legacy artifact):** `service_task` artifact with `purpose` omitted + `need_info(["service"])` -> `propose_book(sids=[])` refused with `service_needs_clarification`; `purpose` omitted + `status="ok"` (list) -> NOT refused.
   - Errored `service_task(purpose="book", status="error", artifact={"turn_id": t1, "domain": "service", "purpose": "book", "error": "timeout"})` -> `propose_book(sids=[])` refused with `service_lookup_failed`; `ToolRulesMiddleware` `bad_args` (`artifact=None`) does NOT trigger `service_lookup_failed`.
6. `tests/salon/orchestrator/test_middleware.py` — add assertion in `test_context_middleware_projects_recently_verified` (or sibling test):
   - 1-hit `search_services` with `match_type="partial"` and multi-hit `search_services` with `subagent_status="ok"` do NOT appear in `Recently verified: services=...`, while `get_service` and 1-hit `match_type="full"` (or missing `match_type`) DO appear.
7. `tests/salon/orchestrator/test_verify.py` — `test_fallback_hints_maps_service_needs_clarification_to_service`:
   - `_fallback_hints_from_turn` on a turn containing a `service_needs_clarification` refusal returns `([], ["service"])`.

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `.venv/bin/pytest tests/salon/shared/test_artifacts.py tests/salon/subagents/test_service.py tests/salon/subagents/test_dispatch.py tests/salon/subagents/test_appointment.py tests/salon/booking/test_submit_proposal.py tests/salon/orchestrator/test_middleware.py tests/salon/orchestrator/test_verify.py -q`
Expected: FAIL on the new assertions.

- [ ] **Step 3: Implement Task 2 changes**

1. `app/agents/salon/subagents/service/tools.py`:
   - In `search_services(query: str)`: call `hits = await catalog.search_with_match(query)` and return `_dumps({"query": query, "services": [{**_view(service), "match_type": match_type} for service, match_type in hits]})`.
   - Update `search_services` description (pure English) noting each item includes `match_type` (`"full"` or `"partial"`) and to search one service per call when multiple services are named.
2. `app/agents/salon/subagents/appointment/tools.py`:
   - In `resolve_target`: track `service_query_unmatched = False`, set `service_query_unmatched = True` inside `elif cleaned_query is not None:` when `not found`, and include `"service_query_unmatched": service_query_unmatched` in the returned JSON payload.
3. `app/agents/salon/subagents/dispatch.py`:
   - Add `"defender_for_ai"` to `KNOWN_FILTER_CATEGORIES`.
   - Add `purpose: str | None = None` keyword param to `run_subagent(...)`. When `purpose is not None`: append `f"Purpose: {purpose}"` to `base_parts` right before `f"Orchestrator request: {request}"`, and set `artifact["purpose"] = purpose`.
4. `app/agents/salon/shared/artifacts.py`:
   - Add `grounded_service_rows(artifact: dict) -> list[dict]` (0 regexes): return `[]` immediately if `artifact.get("domain") != "service"`; skip non-dict / `error` / `stale` / non-success entries; return `[res["service"]]` for `get_service` with truthy `id`, and `[rows[0]]` for `search_services` ONLY when `len(rows) == 1` and `rows[0].get("id")` and `rows[0].get("match_type", "full") == "full"`.
5. `app/agents/salon/booking/lifecycle.py`:
   - Refactor `_services_grounded` to use `grounded_service_rows(art)`.
   - Add optional `question_fields: Sequence[str] | None = None` to `_refusal(...)` (setting `artifact["question_fields"] = list(question_fields)` when provided).
   - Add Check 4b right after `if sids:` for `kind in {"book", "move"} and not sids` per spec §4.3 (`want_purpose = "book" if kind == "book" else "change_service"`, `service_needs_clarification` with `question_fields=["service"]`, then raw `ToolMessage` scan checking `turn_id`, `domain == "service"`, `purpose == want_purpose`, `not msg.artifact.get("stale")`, and `msg.status == "error" or msg.artifact.get("error")` -> `service_lookup_failed`).
6. `app/agents/salon/orchestrator/middleware/context.py`:
   - Refactor `_render_recently_verified` `dom == "service"` branch to iterate `grounded_service_rows(art)` and key `seen_svcs` by `canonical_service_id(s["id"])` (preventing case-variant duplicates across turns).
7. `app/agents/salon/orchestrator/verify.py`:
   - In `_fallback_hints_from_turn`: append `"service"` to `qfields` when `art.get("reason") == "service_needs_clarification"` (if not already present).

- [ ] **Step 4: Run tests, guard checks, and lint**

Run:
```bash
.venv/bin/pytest tests/salon/shared/test_artifacts.py tests/salon/subagents/test_service.py tests/salon/subagents/test_dispatch.py tests/salon/subagents/test_appointment.py tests/salon/booking/test_submit_proposal.py tests/salon/orchestrator/test_middleware.py tests/salon/orchestrator/test_verify.py tests/test_regex_budget.py tests/test_write_fence.py -q
.venv/bin/ruff check app/agents/salon/subagents/service/tools.py app/agents/salon/subagents/appointment/tools.py app/agents/salon/subagents/dispatch.py app/agents/salon/shared/artifacts.py app/agents/salon/booking/lifecycle.py app/agents/salon/orchestrator/middleware/context.py app/agents/salon/orchestrator/verify.py
```
Expected: All PASS, `ruff check` 0 errors.

- [ ] **Step 5: Commit**

```bash
git add app/agents/salon/subagents/service/tools.py app/agents/salon/subagents/appointment/tools.py app/agents/salon/subagents/dispatch.py app/agents/salon/shared/artifacts.py app/agents/salon/booking/lifecycle.py app/agents/salon/orchestrator/middleware/context.py app/agents/salon/orchestrator/verify.py tests/salon/shared/test_artifacts.py tests/salon/subagents/test_service.py tests/salon/subagents/test_dispatch.py tests/salon/subagents/test_appointment.py tests/salon/booking/test_submit_proposal.py tests/salon/orchestrator/test_middleware.py tests/salon/orchestrator/test_verify.py
git commit -m "feat(salon): unify strict service grounding, add Check 4b guards, resolve_target signal, and defender_for_ai"
```

---

### Task 3: `service_task(request, purpose)` Strict Schema, Prompts & Integration Tests

**Files:**
- Modify: `app/agents/salon/orchestrator/tools.py`
- Modify: `app/agents/salon/orchestrator/prompt.py`
- Modify: `app/agents/salon/subagents/service/prompt.py`
- Modify: `app/agents/salon/subagents/appointment/prompt.py`
- Test: `tests/salon/test_prompts.py`, `tests/salon/orchestrator/test_tool_rules.py`, `tests/salon/orchestrator/test_graph.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/turn/test_run.py`, `tests/salon/turn/test_native_booking_flows.py`

**Interfaces:**
- Consumes: `run_subagent(..., purpose=...)` from Task 2.
- Produces:
  - `service_task(request: Annotated[str, Field(description=_SERVICE_REQUEST_DESCRIPTION)], purpose: Annotated[Literal["book", "change_service", "inquiry"], Field(...)], runtime: ...) -> ToolMessage` with OpenAI `strict=True` invariant (`required == {"request", "purpose"}`, no `"default"`).
  - Updated pure-English `SERVICE_PROMPT`, `ORCHESTRATOR_PROMPT`, and `APPOINTMENT_PROMPT` matching spec §4.4.

- [ ] **Step 1: Update & add failing tests for prompts, tool rules, and end-to-end turns**

1. `tests/salon/test_prompts.py`:
   - Update `test_service_prompt_identifies_a_single_search_match` to assert `match_type="full"`, `Purpose`, `need_info` with `question_fields ["service"]`, `get_service`, and `inquiry`.
   - Update `test_task_instructions_match_1arg_subagent_and_propose_contracts` to assert `"service_task(request, purpose)"`, `"service_needs_clarification"`, and `"service_lookup_failed"` in `ORCHESTRATOR_PROMPT`.
   - Assert `"service_query_unmatched"` is documented in `APPOINTMENT_PROMPT`.
2. `tests/salon/orchestrator/test_tool_rules.py`:
   - Update `_SVC = {"request": "Look up gel polish", "purpose": "book"}`.
   - Keep `"purpose": "catalog"` as `bad_args_invalid_purpose_svc`, add `bad_args_missing_purpose_svc` (`{"request": "Look up gel polish"}`), add `bad_args_extra_key_svc` (`{**_SVC, "extra": 1}`), update `blank_request_svc` / `hhmmss_in_svc_request` to include `"purpose": "inquiry"`, and add valid cases for `"change_service"` and `"inquiry"`.
3. Update `service_task` call args to include `"purpose"` in:
   - `tests/salon/orchestrator/test_graph.py` (lines 230, 456)
   - `tests/salon/orchestrator/test_middleware.py` (line 534)
   - `tests/salon/turn/test_native_booking_flows.py` (lines 254, 307)
   - `tests/salon/turn/test_run.py` (`DYE_PRICE` -> `"inquiry"`, `DYE` -> `"book"`, `HAIR_LIST` -> `"inquiry"`, plus inline calls at lines 824, 901, 952, 1063).
   - Add an end-to-end turn test in `tests/salon/turn/test_run.py` (`test_vague_nail_booking_blocked_by_check_4b_even_if_service_task_returns_ok`): customer says `"mai 10 giờ chị qua làm móng nhé"`, `service_task(..., purpose="book")` returns `list_services("nail")` with `status="ok"`, Orchestrator tries `propose_book(start_at=..., service_ids=[])` -> Check 4b refuses with `service_needs_clarification`, `done["proposal"] is None` and 0 DB proposals exist, and inspecting the saved LangGraph checkpoint messages (`checkpoint.get_checkpointer().aget_tuple(...)`, matching `evals/runner.py:169-177`) confirms `"service"` is present in current-turn `artifact["question_fields"]`.

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `.venv/bin/pytest tests/salon/test_prompts.py tests/salon/orchestrator/test_tool_rules.py tests/salon/orchestrator/test_graph.py tests/salon/turn/test_run.py tests/salon/turn/test_native_booking_flows.py -q`
Expected: FAIL (`bad_args` on `purpose`, prompt substring assertions fail).

- [ ] **Step 3: Update orchestrator tools and the 3 prompts (pure English)**

1. `app/agents/salon/orchestrator/tools.py`:
   - Update module docstring on line 1 (`"Read-only domain specialist tools, direct propose_* tools, and address control."` — `service_task` now takes 2 required args).
   - Import `Literal` from `typing`.
   - Define `_SERVICE_REQUEST_DESCRIPTION` verbatim from spec §4.2.
   - Update `service_task` signature to accept `purpose: Annotated[Literal["book", "change_service", "inquiry"], Field(...)]` and forward `purpose=purpose` to `run_subagent(...)`.
   - Update `propose_book.service_ids` and `propose_move.service_ids` field descriptions verbatim from spec §4.2.
2. `app/agents/salon/subagents/service/prompt.py`:
   - Update `SERVICE_PROMPT` per spec §4.4 (multi-service separate search, 1-hit `match_type="full"` -> `ok`, `Purpose` `"book"` / `"change_service"` -> `list_services` fallback + `need_info(["service"])` when ambiguous + `get_service` for each clearly selected service, `Purpose` `"inquiry"` -> summarize & `ok`, untrusted data).
3. `app/agents/salon/orchestrator/prompt.py`:
   - Update `service_task(request, purpose)` bullet (`"book"` including combined book+price asks, `"change_service"` ONLY when replacing service on existing booking and never to locate an existing appointment, `"inquiry"` for standalone price lists/catalog questions).
   - Update `propose_book` / `propose_move` bullets and refusal-handling bullet (adding `service_needs_clarification` and `service_lookup_failed`).
4. `app/agents/salon/subagents/appointment/prompt.py`:
   - Append one pure-English sentence documenting `service_query_unmatched=true` (explain service wording did not match any catalog service and list `all_upcoming` to clarify).

- [ ] **Step 4: Run tests and lint**

Run:
```bash
.venv/bin/pytest tests/salon/test_prompts.py tests/salon/orchestrator/test_tool_rules.py tests/salon/orchestrator/test_graph.py tests/salon/orchestrator/test_middleware.py tests/salon/turn/test_run.py tests/salon/turn/test_native_booking_flows.py tests/test_regex_budget.py tests/test_write_fence.py -q
.venv/bin/ruff check app/agents/salon/orchestrator/tools.py app/agents/salon/orchestrator/prompt.py app/agents/salon/subagents/service/prompt.py app/agents/salon/subagents/appointment/prompt.py tests/salon/test_prompts.py tests/salon/orchestrator/test_tool_rules.py
```
Expected: All PASS, `ruff check` 0 errors.

- [ ] **Step 5: Commit**

```bash
git add app/agents/salon/orchestrator/tools.py app/agents/salon/orchestrator/prompt.py app/agents/salon/subagents/service/prompt.py app/agents/salon/subagents/appointment/prompt.py tests/salon/test_prompts.py tests/salon/orchestrator/test_tool_rules.py tests/salon/orchestrator/test_graph.py tests/salon/orchestrator/test_middleware.py tests/salon/turn/test_run.py tests/salon/turn/test_native_booking_flows.py
git commit -m "feat(orchestrator): require service_task purpose, tighten prompts, and add vague-booking Check 4b turn test"
```

---

### Task 4: Full Offline Verification Gate, Local `salona_*` DB Cleanup & Dev Seed Sync

**Files:**
- Verify only (no code edits expected unless fixing a regression found during full verification).

**Interfaces:**
- Consumes: All changes from Tasks 1–3; `scripts/seed_services.py --overwrite`; `scripts/eval_langfuse.py validate`.
- Produces: Verified green repo, clean local MongoDB (0 `salona_*` temp DBs), synced `salon_booking` service aliases preserving all existing `_id` values.

- [ ] **Step 1: Run full unfiltered backend pytest suite & eval validation**

Run sequentially:
```bash
.venv/bin/pytest -q
.venv/bin/python scripts/eval_langfuse.py validate
.venv/bin/ruff check $(git diff --name-only 528e91a..HEAD -- '*.py')
```
Expected: All backend tests PASS (0 failed), `20 kịch bản hợp lệ`, `ruff check` 0 errors on all changed Python files.

- [ ] **Step 2: Drop leftover local `salona_*` temporary databases**

Run a one-shot Python check that prints before/after DB lists and drops strictly `name.startswith("salona_")`:
```bash
.venv/bin/python -c '
import asyncio
from motor.motor_asyncio import AsyncIOMotorClient
from app.core.config import settings

async def main():
    client = AsyncIOMotorClient(str(settings.mongo_uri))
    try:
        names = sorted(await client.list_database_names())
        targets = [n for n in names if n.startswith("salona_")]
        print(f"dropping {len(targets)} salona_* DBs")
        for n in targets:
            await client.drop_database(n)
        remaining = sorted(await client.list_database_names())
        print(f"remaining DBs: {remaining}")
        assert not any(n.startswith("salona_") for n in remaining)
        assert "salon_booking" in remaining and "salon_booking_eval" in remaining
    finally:
        client.close()

asyncio.run(main())
'
```
Expected: `dropping 65 salona_* DBs`, 0 `salona_*` remaining, `salon_booking` and `salon_booking_eval` untouched.

- [ ] **Step 3: Sync `salon_booking` aliases while proving `_id` preservation**

Capture `{name: str(_id)}` from `salon_booking.services` before and after running `PYTHONPATH=. .venv/bin/python scripts/seed_services.py --overwrite`, and assert:
- Exact same `{name: str(_id)}` mapping before and after (zero `_id` churn).
- `"Sơn thường"` has `aliases == ["sơn móng thường"]`.
- `"Úp móng / đắp bột"` includes `"úp móng"`, `"Cắt da, sửa móng"` includes `"cắt da"`, `"Hấp dầu, phục hồi"` includes `"phục hồi"`.
- *(Note: `salon_booking_eval` does not need a manual seed sync because `evals/runner.py:reset_db` wipes and re-seeds `services` from `data/mock/services.json` before each eval scenario.)*

- [ ] **Step 4: Re-run startup & checkpoint tests against synced `salon_booking`**

Run: `.venv/bin/pytest tests/test_startup.py tests/test_checkpoint.py -q`
Expected: `19 passed`.

- [ ] **Step 5: Stop and ask user approval before paid live Azure eval**

Report the complete offline verification summary and ask the user whether to run `PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes` (which incurs Azure LLM calls) to confirm `20/20 PASS`.
