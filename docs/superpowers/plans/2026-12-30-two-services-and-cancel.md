# Two Services In One Booking, Reliable Cancel: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One message naming two services at one time yields one proposal with both; a cancel whose booking was found by the customer's own day, time or service is not reported as failed.

**Architecture:** Two prompt sentences steer the specialists. One deterministic rule in `_normalize_subagent_output` corrects a mistaken result on cancel. No change to proposals, the queue or the database.

**Tech Stack:** Python, LangChain agents, pytest with scripted fake models, MongoDB test database.

**Spec:** `docs/superpowers/specs/2026-12-30-two-services-and-cancel-design.md`

## Global Constraints

- Work on branch `fix/two-services-and-cancel`, created from `henry/develop`. Never commit to `main`.
- Commit messages in English, ending with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
- `git add` only the files each task names; the tree holds unrelated uncommitted files.
- Prompts are pure English: no Vietnamese diacritics (`tests/salon/test_prompts.py`).
- Ceilings: `SERVICE_PROMPT` <= 900 (raised from 700), `APPOINTMENT_PROMPT` <= 3500 (unchanged).
- No regex in `app/agents/salon/`.
- No Azure call before Task 3, and none there without the owner's explicit yes.

## Review Focus

1. The customer is choosing ("nhuom hay son gel"): still asked, never both booked. Task 3.
2. "Cancel tomorrow's" when the only booking is another day: the specialist's `need_info` survives. Task 1.
3. The only booking found without any filter: the specialist's "no such booking" survives. Task 1.
4. Two different bookings resolved in one cancel task: not collapsed into one `ok`. Task 1.
5. No booking matches (`target` null), or a timeout after the booking was found: stays failed. Task 1.

---

### Task 1: Cancel is not reported as failed once the booking is found

**Files:**
- Modify: `app/agents/salon/subagents/dispatch.py` (`_normalize_subagent_output`)
- Modify: `app/agents/salon/subagents/appointment/prompt.py`
- Test: `tests/salon/subagents/test_dispatch.py`, `tests/salon/test_prompts.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Produces: no new public name. `_normalize_subagent_output("appointment", "cancel", ...)` gains the rule.

- [ ] **Step 1: Write the failing tests**

In `tests/salon/subagents/test_dispatch.py`:

```python
_READ_ONLY = {
    "status": "failed",
    "summary": "No cancel action tool is available in this read-only workflow.",
    "question_fields": ["service"],
    "question_text": "x",
    "error_code": "READ_ONLY",
}


def _resolved(appointment_id, filters=("service_query",)):
    target = appointment_id and {
        "appointment_id": appointment_id,
        "previous_at": {"iso": "2026-12-31T09:00:00+07:00", "spoken": "Thứ Năm 31/12, 9 giờ sáng"},
    }
    return {"source_tool": "resolve_target", "result": {"target": target, "applied_filters": list(filters)}}


@pytest.mark.parametrize("status", ["failed", "ok"])
@pytest.mark.parametrize("results", [[_resolved("a1")], [_resolved("a1"), _resolved("a1")]])
def test_normalize_cancel_reports_the_found_booking(results, status):
    said = {**_READ_ONLY, "status": status}
    out = _normalize_subagent_output("appointment", "cancel", said, results, None)
    assert out == {
        "status": "ok",
        "summary": "Resolved the booking to cancel: Thứ Năm 31/12, 9 giờ sáng.",
        "question_fields": [],
        "question_text": None,
        "error_code": None,
    }
    assert said["summary"] == _READ_ONLY["summary"]


@pytest.mark.parametrize("results", [
    [],
    [_resolved(None)],
    [_resolved("a1"), _resolved(None)],
    [_resolved("a1"), _resolved("a2")],
    [_resolved("a1", filters=())],
    [_resolved("a1"), _resolved("a1", filters=())],
])
def test_normalize_cancel_keeps_failed_without_one_clear_target(results):
    out = _normalize_subagent_output("appointment", "cancel", _READ_ONLY, results, None)
    assert out == _READ_ONLY


def test_normalize_cancel_keeps_need_info_and_system_errors():
    ask = {**_READ_ONLY, "status": "need_info", "error_code": None}
    assert _normalize_subagent_output("appointment", "cancel", ask, [_resolved("a1")], None) == ask
    late = {**_READ_ONLY, "error_code": "timeout"}
    assert _normalize_subagent_output("appointment", "cancel", late, [_resolved("a1")], "timeout") == late


def test_normalize_failed_with_target_is_only_corrected_for_cancel():
    out = _normalize_subagent_output("appointment", "move", _READ_ONLY, [_resolved("a1")], None)
    assert out["status"] == "failed"
```

In `tests/salon/test_prompts.py`:

```python
def test_appointment_prompt_leaves_cancelling_to_the_receptionist():
    flat = _flat(APPOINTMENT_PROMPT)
    assert "Once uniquely resolved, finish ok: the receptionist proposes the cancellation" in flat
    assert "never report it as unsupported or failed" in flat
```

In `tests/salon/turn/test_run.py`, next to `test_list_and_cancel_after_a_price_list_are_allowed`:

```python
async def test_cancel_is_proposed_when_the_specialist_calls_itself_read_only(test_db, monkeypatch):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    appt = await gel_at_10(test_db, user)
    main = orchestrator(monkeypatch, [
        tool_call("appointment_task", {"request": "Cancel the sơn gel appointment.", "purpose": "cancel"}),
        tool_call("propose_cancel", {"target_id": str(appt.id)}),
        AIMessage(CANCEL_10_TEXT),
    ])
    subagents(monkeypatch, [
        tool_call("resolve_target", {"service_query": "sơn gel"}),
        result(status="failed", summary="Read-only.", error_code="READ_ONLY"),
    ])

    done = completed(await turn(test_db, user, "huỷ lịch sơn gel giúp chị"))

    assert done["proposal"]["kind"] == "cancel"
    [task] = [m for m in main.calls[1] if isinstance(m, ToolMessage) and m.name == "appointment_task"]
    assert json.loads(task.content)["status"] == "ok"
    assert "READ_ONLY" not in task.content
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/salon/subagents/test_dispatch.py tests/salon/test_prompts.py tests/salon/turn/test_run.py -q -k "cancel"`
Expected: the "reports the found booking", prompt and whole-turn tests FAIL. The "keeps" tests already pass; they guard the limits of the rule.

- [ ] **Step 3: Add the rule and the prompt sentence**

In `_normalize_subagent_output`, before the final `return out`, add a branch for `spec_name == "appointment" and purpose == "cancel" and out.get("status") in {"failed", "ok"}`. Collect `result["target"]` of every `resolve_target` entry. Apply the correction only if the list is non-empty, every target is a dict with an `appointment_id`, there is one distinct id, and every one of those results has a non-empty `applied_filters`. Otherwise return `out` unchanged. The summary uses `previous_at["spoken"]` of the last target.

In `APPOINTMENT_PROMPT`, append to the `- cancel:` line:

```
 Once uniquely resolved, finish ok: the receptionist proposes the cancellation, so never report it as unsupported or failed.
```

- [ ] **Step 4: Run the three files in full**

Run: `.venv/bin/python -m pytest tests/salon/subagents/test_dispatch.py tests/salon/test_prompts.py tests/salon/turn/test_run.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add app/agents/salon/subagents/dispatch.py app/agents/salon/subagents/appointment/prompt.py tests/salon/subagents/test_dispatch.py tests/salon/test_prompts.py tests/salon/turn/test_run.py
git commit -m "fix(agent): stop reporting a found booking as impossible to cancel" -m "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
```

---

### Task 2: Two services wanted together are both booked

**Files:**
- Modify: `app/agents/salon/subagents/service/prompt.py`
- Test: `tests/salon/test_prompts.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Consumes: nothing from Task 1.

- [ ] **Step 1: Write the tests**

In `tests/salon/test_prompts.py`, change the service ceiling to `900` and add:

```python
def test_service_prompt_separates_services_together_from_a_choice():
    from app.agents.salon.subagents.service.prompt import SERVICE_PROMPT

    flat = _flat(SERVICE_PROMPT)
    assert "several services to do together, search each one separately" in flat
    assert "if every search has one full hit, finish ok with all of them" in flat
    assert "or the customer is choosing between services, finish need_info" in flat
```

In `tests/salon/turn/test_run.py`:

```python
async def test_two_services_at_one_time_make_one_proposal(test_db, monkeypatch):
    await default_hours(test_db)
    ids = await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    both = [ids["Nhuộm"], ids["Sơn gel"]]
    orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "nhuộm tóc với sơn gel", "purpose": "book"}),
        tool_call("appointment_task", {"request": "Book tomorrow at 9am.", "purpose": "book"}),
        tool_call("propose_book", {"start_at": ISO9, "service_ids": both}),
        AIMessage(OFFER_9_DYE_TEXT),
    ])
    subagents(monkeypatch, [
        tool_call("search_services", {"query": "nhuộm tóc"}),
        tool_call("search_services", {"query": "sơn gel"}),
        result(status="ok"),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 9, "part_of_day": "sang", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": ISO9}), result(status="ok"),
    ])

    done = completed(await turn(test_db, user, "đặt nhuộm tóc với sơn gel 9 giờ sáng mai"))

    assert done["proposal"]["when_spoken"] == S9
    proposal = await ProposalService(test_db).latest(user, thread_id=done["thread_id"])
    assert (proposal.service_ids, proposal.duration_minutes) == (both, 165)
```

- [ ] **Step 2: Run them**

Run: `.venv/bin/python -m pytest tests/salon/test_prompts.py tests/salon/turn/test_run.py -q -k "service"`
Expected: the prompt test FAILS. The whole-turn test already PASSES: a fake model cannot show the prompt problem, so it only guards the booking path. If it fails, stop and report, because the spec's claim about that path is wrong.

- [ ] **Step 3: Replace the sentence in `SERVICE_PROMPT`**

Replace `If partial, multiple, or list_services candidates stay ambiguous, finish need_info with question_fields ["service"] naming them (never ok).` with exactly:

```
When the request names several services to do together, search each one separately; if every search has one full hit, finish ok with all of them. If one wording gives partial, several, or list_services candidates, or the customer is choosing between services, finish need_info with question_fields ["service"] naming them (never ok).
```

- [ ] **Step 4: Run both files in full**

Run: `.venv/bin/python -m pytest tests/salon/test_prompts.py tests/salon/turn/test_run.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add app/agents/salon/subagents/service/prompt.py tests/salon/test_prompts.py tests/salon/turn/test_run.py
git commit -m "fix(agent): book services wanted together instead of asking for one" -m "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
```

---

### Task 3: Verify

- [ ] **Step 1: Run every backend test**

Run: `.venv/bin/python -m pytest -q`, split into independent parts run at the same time, each with its own `TEST_DB_NAME=chatbot_test_db_<part>`; parts sharing one name break each other. Drop those databases afterwards.
Expected: 0 failed.

- [ ] **Step 2: Ask the owner before calling the real AI**

State the 6 cases and the 0.4 USD limit from the spec. Stop here without a yes.

- [ ] **Step 3: Run the spec's real-AI table**

Use a throwaway script outside the repository and a temporary MongoDB container, never the dev database. The cancel row must be the third request of one chat (book, confirm, move, confirm, cancel): single-message cancels passed 12 of 12 even before the fix. Record for each run: the proposal with its services, each `service_task`/`appointment_task` request, each specialist's raw result before `_normalize_subagent_output`, the reply and the cost. Stop at 0.4 USD.
Expected: every row meets its "Đạt khi" column. If one does not, report the transcript and do not merge.

- [ ] **Step 4: Report, then merge into `henry/develop` when the owner agrees**

Report results, cost, and that 6 of 6 cancels does not prove an occasional fault is gone.
