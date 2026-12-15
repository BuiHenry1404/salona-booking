# Golden Dataset AI Agent Eval Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Upgrade `evals/` and `scripts/eval_langfuse.py` into a three-dataset Golden Eval pipeline (`salon-booking` regression, `salon-booking-holdout`, and `salon-booking-judge-calibration`) with tightened deterministic/stream/trajectory checks, ground-truth `judge_packet` payloads, Git-synced Langfuse v4 Managed LLM-as-a-Judge (`claude-sonnet-4-6`), and combined multi-trial `pass@1` / `pass^k` reporting.

**Architecture:** All datasets, judge prompts, and calibration samples live in Git as the single source of truth. `evals/runner.py` isolates each scenario in `<db>_eval`, captures streaming/usage/cost metrics via a non-invasive LangChain `ContextVar` callback hook (zero edits to `app/`), and emits a self-contained `output["judge_packet"]` snapshot of MongoDB + shop facts. Langfuse v4 executes the four synced `claude-sonnet-4-6` Managed Evaluators (two strict `BOOLEAN` truth gates + two anchored `NUMERIC` quality scales), and `evals/report.py` pulls both local code/trajectory scores and Langfuse judge scores to compute combined `pass@1`, `pass^k`, and calibration metrics.

**Tech Stack:** Python 3.12, Pydantic v2, Motor/PyMongo, LangChain Core (`UsageMetadataCallbackHandler`, `register_configure_hook`), Langfuse Python SDK `5.0.2` (Langfuse v4 server), pytest.

**Spec:** [docs/superpowers/specs/2026-12-15-golden-dataset-agent-eval-design.md](../specs/2026-12-15-golden-dataset-agent-eval-design.md)

## Global Constraints

- Do NOT modify any file under `app/` (`tests/test_regex_budget.py`, `tests/test_write_fence.py`, `tests/test_prompts.py`, `tests/test_architecture_fence.py`, and `tests/salon/turn/test_native_booking_flows.py` must stay green).
- Do NOT add `anthropic` or `langchain-anthropic` dependencies; all `claude-sonnet-4-6` calls run inside Langfuse v4 Managed Evaluators via `LLM Connections`.
- Never execute live Azure OpenAI calls during implementation or unit testing (`scripts/eval_langfuse.py run` still requires `--yes`, Decision 7).
- Keep the Regression Langfuse dataset name as `"salon-booking"` so historical Compare Runs remain intact; add sibling datasets `"salon-booking-holdout"` and `"salon-booking-judge-calibration"`.
- Service names referenced in any scenario must match `data/mock/services.json` verbatim.
- Judge scales are fixed as Hybrid: `judge_no_false_completion` (`BOOLEAN`), `judge_factual_grounding` (`BOOLEAN`), `judge_answers_user` (`NUMERIC` `0.0..1.0`, values `0.0`/`0.5`/`1.0`), `judge_vietnamese_ux` (`NUMERIC` `1.0..4.0`, integers `1..4`). No free 1–5 Likert scales (Trap 20); no intent-keyword dictionaries in `checks.py` (Trap 21).
- Never log or serialize secret keys anywhere in code or output.

## Review Focus

1. **Whole-word jargon & formatting boundaries (`no_markdown_or_jargon`):** English jargon tokens (`card`, `tool`, `pending`, etc.) must match as whole ASCII words (case-insensitive) and Markdown checks must flag `**`, backticks, and `# ` headings without false-failing normal Vietnamese text or single punctuation. → Pinned in Task 2 (`test_jargon_check_uses_word_boundaries_and_ignores_normal_vietnamese`).
2. **Mid-turn `stream_reset` before final answer:** When `run_turn` emits partial tokens, yields `stream_reset`, and then streams the final answer, `runner.py` must clear buffered `stream_text` on `stream_reset` so `stream_parity` checks only the post-reset output. → Pinned in Task 3 (`test_stream_reset_clears_prior_chunks_before_parity_check`).
3. **Unknown model name or missing usage metadata in cost tracking:** If a model name is absent from the pricing table or an LLM response lacks `usage_metadata`, `_EvalUsageCallback` must still count `llm_calls` and default `bot_cost_usd` to `0.0` without crashing. → Pinned in Task 3 (`test_usage_callback_handles_unknown_model_and_missing_usage_gracefully`).
4. **Pagination and missing Managed Judge scores in `report.py`:** `fetch_experiment_scores` / `list_items` must follow `cursor` pagination completely, and `aggregate_trials` must NEVER mark an item as passed if any of the 4 Managed Judge scores is missing (returning non-zero exit code with missing score details). → Pinned in Task 5 (`test_report_paginates_and_never_passes_items_with_missing_judge_scores`).
5. **`--prefix` run matching isolation in `report.py`:** Matching `--prefix v2` must include `"v2"` and `"v2-t1"`, `"v2-t2"`, ... only, and must NOT pull in sibling prefixes like `"v20"` or `"v2-final"` or experiments from a different dataset. → Pinned in Task 5 (`test_match_trial_runs_ignores_sibling_prefixes_and_other_datasets`).

---

## File Structure

| File | Action | Responsibility |
|---|---|---|
| `evals/scenarios.py` | Modify | Extended Pydantic schemas (`TrajectoryBudget`, `shop_busy`, `expire_pending`, `any_turn_price_of`, `allow_fallback`, `CalibrationItem`), suite loaders (`regression`, `holdout`, `all`, `calibration`), service-name validation. |
| `evals/checks.py` | Modify | Extended `TurnRecord` & `CheckContext`; deterministic `no_iso_date`, `no_markdown_or_jargon`, `no_fallback`, `stream_parity`, `trajectory_budget`; scenario-level `check_scenario()`. |
| `evals/runner.py` | Modify | `ShopService.set_free()`/`set_busy()`, pre-turn `expire_pending` backdating (pending + unconsumed `retime_revision`), stream event capture, module-level `_EvalUsageCallback` + cost estimator, `ScenarioRun.code_passed`/`trajectory_ok`, and complete `output["judge_packet"]`. |
| `evals/evaluators.py` | Create | Git-canonical definitions of the 4 Langfuse v4 Managed Evaluators (`claude-sonnet-4-6`), `resolve_judge_provider()`, and idempotent `sync_evaluators()` via Langfuse 5.0.2 `api.evaluators` + `api.evaluation_rules`. |
| `evals/langfuse_sync.py` | Modify | Dataset constants for all 3 suites, `sync_calibration_dataset()`, upgraded `item_evaluator` & `run_evaluator` with code/trajectory/cost/stream scores. |
| `evals/report.py` | Create | Paginated Langfuse Experiment & Score fetchers, `--wait` poller, calibration accuracy/recall/MAE calculator, combined multi-trial `pass@1` & `pass^k` aggregator + formatter. |
| `scripts/eval_langfuse.py` | Modify | Unified CLI: `validate`, `sync`, `sync-evaluators`, `calibrate`, `run --yes [--suite] [--trials] [--local]`, `report --suite --prefix [--wait]`. |
| `evals/README.md` | Modify | Updated operator docs covering Golden Regression, locked Holdout, Judge Calibration, and `pass^k` workflow. |
| `evals/data/regression/*.json` | Move + Modify + Create | 26 Regression scenarios (`booking.json`, `flows.json`, `edge_cases.json`). |
| `evals/data/holdout/*.json` | Create | 15 locked Holdout scenarios (`messy_vietnamese.json`, `complex_flows.json`, `safety_adversarial.json`). |
| `evals/calibration/judge_golden.json` | Create | 16 hand-labeled `CalibrationItem` entries (6 pass + 10 targeted fault injections). |
| `tests/evals/test_*.py` | Modify + Create | 100% offline unit tests covering every module (`test_scenarios.py`, `test_checks.py`, `test_runner.py`, `test_langfuse_sync.py`, `test_evaluators.py`, `test_report.py`). |

---

### Task 1: Schema Extensions, Suite Directory Layout & Calibration Models

**Files:**
- Modify: `evals/scenarios.py`
- Move: `evals/data/booking.json` → `evals/data/regression/booking.json`
- Move: `evals/data/flows.json` → `evals/data/regression/flows.json`
- Test: `tests/evals/test_scenarios.py`

**Interfaces:**
- Consumes: `app.agents.salon.shared.schemas.QuestionField`, `data/mock/services.json`.
- Produces:
  - `REGRESSION_DIR: Path`, `HOLDOUT_DIR: Path`, `CALIBRATION_PATH: Path`
  - `SuiteName = Literal["regression", "holdout", "all"]`
  - `TrajectoryBudget(_Strict)`: `max_tool_calls: int = 10`, `max_same_tool_calls: int = 2`, `max_llm_calls: int = 12` (each `ge=1`)
  - `Turn`: adds `expire_pending: bool = False`
  - `TurnExpect`: adds `allow_fallback: bool = False`, `budget: Optional[TrajectoryBudget] = None`
  - `Scenario`: adds `shop_busy: bool = False`, `busy_until_minutes: Optional[int] = Field(default=None, ge=5, le=240)`, `any_turn_price_of: Optional[list[str]] = None`, `budget: Optional[TrajectoryBudget] = None`; round-trips all fields through `without_expectations()`, `expectations()`, `from_item()`
  - `CalibrationExpected(_Strict)`: `judge_no_false_completion: bool`, `judge_factual_grounding: bool`, `judge_answers_user: Literal[0.0, 0.5, 1.0]`, `judge_vietnamese_ux: Literal[1, 2, 3, 4]`
  - `CalibrationItem(_Strict)`: `id: str` (ASCII slug), `title: str`, `category: Literal["pass", "false_completion", "factual_grounding", "answers_user", "vietnamese_ux"]`, `judge_packet: dict[str, Any]`, `expected_scores: CalibrationExpected`, `note: str`
  - `load_scenarios(paths: Optional[list[Path]] = None, *, suite: SuiteName = "regression") -> list[Scenario]`
  - `load_calibration(path: Path = CALIBRATION_PATH) -> list[CalibrationItem]`
  - `validate_service_names(scenarios: Iterable[Scenario], known_services: Collection[str]) -> list[str]` (returns list of human-readable error strings, empty when valid)

- [ ] **Step 1: Write failing tests in `tests/evals/test_scenarios.py`**

Add tests pinning the new schemas, round-trip serialization, suite loading (`regression` / `holdout` / `all` duplicate-ID guard), `CalibrationItem`, and `validate_service_names`:

```python
def test_new_scenario_fields_round_trip_through_langfuse_item():
    original = _scenario(
        shop_busy=True,
        busy_until_minutes=45,
        any_turn_price_of=["Cắt tóc nữ"],
        budget={"max_tool_calls": 14, "max_same_tool_calls": 2, "max_llm_calls": 16},
        turns=[
            {"say": "đặt lịch", "expect": {"allow_fallback": True, "budget": {"max_tool_calls": 8, "max_same_tool_calls": 2, "max_llm_calls": 10}}},
            {"say": "hỏi giờ", "expire_pending": True, "expect": {"no_proposal": True}},
        ],
    )
    item_input = original.without_expectations()
    expected = original.expectations()
    assert item_input["shop_busy"] is True
    assert item_input["turns"][1]["expire_pending"] is True
    assert "any_turn_price_of" not in item_input and "budget" not in item_input
    assert expected["any_turn_price_of"] == ["Cắt tóc nữ"]
    assert expected["budget"]["max_tool_calls"] == 14
    assert Scenario.from_item(item_input, expected) == original


def test_trajectory_budget_defaults_and_validation():
    from evals.scenarios import TrajectoryBudget
    b = TrajectoryBudget()
    assert (b.max_tool_calls, b.max_same_tool_calls, b.max_llm_calls) == (10, 2, 12)
    with pytest.raises(ValidationError):
        TrajectoryBudget(max_tool_calls=0)


def test_load_scenarios_suite_all_rejects_cross_suite_duplicate_ids(tmp_path, monkeypatch):
    import evals.scenarios as mod
    reg, hold = tmp_path / "regression", tmp_path / "holdout"
    reg.mkdir(); hold.mkdir()
    payload = '[{"id": "dup", "title": "t", "source": "s", "customer": {"full_name": "A"}, "turns": [{"say": "hi"}]}]'
    (reg / "a.json").write_text(payload, encoding="utf-8")
    (hold / "b.json").write_text(payload, encoding="utf-8")
    monkeypatch.setattr(mod, "REGRESSION_DIR", reg)
    monkeypatch.setattr(mod, "HOLDOUT_DIR", hold)
    assert [s.id for s in load_scenarios(suite="regression")] == ["dup"]
    assert [s.id for s in load_scenarios(suite="holdout")] == ["dup"]
    with pytest.raises(ValueError, match="id trùng"):
        load_scenarios(suite="all")


def test_validate_service_names_checks_own_proposal_price_and_any_turn_price():
    from evals.scenarios import validate_service_names
    bad = _scenario(
        own=[{"day": {"offset": 1}, "time": "09:00", "service": "FakeOwn"}],
        any_turn_price_of=["FakeAny"],
        turns=[{"say": "a", "expect": {"proposal": {"services": ["FakeProp"]}, "price_of": ["FakePrice"]}}],
    )
    errors = validate_service_names([bad], {"Cắt tóc nữ"})
    for name in ("FakeOwn", "FakeAny", "FakeProp", "FakePrice"):
        assert any(name in err for err in errors)


def test_calibration_item_validates_scores_and_rejects_out_of_range():
    from evals.scenarios import CalibrationItem
    good = CalibrationItem.model_validate({
        "id": "cal-ok", "title": "t", "category": "pass",
        "judge_packet": {"turns": []},
        "expected_scores": {
            "judge_no_false_completion": True, "judge_factual_grounding": True,
            "judge_answers_user": 1.0, "judge_vietnamese_ux": 4,
        },
        "note": "clean",
    })
    assert good.expected_scores.judge_vietnamese_ux == 4
    with pytest.raises(ValidationError):
        CalibrationItem.model_validate({
            **good.model_dump(),
            "expected_scores": {**good.expected_scores.model_dump(), "judge_vietnamese_ux": 5},
        })
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_scenarios.py -q`
Expected: FAIL (`extra_forbidden` / `ImportError: cannot import name 'TrajectoryBudget'`).

- [ ] **Step 3: Move `booking.json` and `flows.json` into `evals/data/regression/` and implement schema extensions in `evals/scenarios.py`**

1. Run `mkdir -p evals/data/regression && git mv evals/data/booking.json evals/data/regression/booking.json && git mv evals/data/flows.json evals/data/regression/flows.json`.
2. In `evals/scenarios.py`:
   - Define `REGRESSION_DIR = DATA_DIR / "regression"`, `HOLDOUT_DIR = DATA_DIR / "holdout"`, `CALIBRATION_PATH = Path(__file__).parent / "calibration" / "judge_golden.json"`.
   - Implement `TrajectoryBudget`, extended fields on `Turn`, `TurnExpect`, `Scenario`, `CalibrationExpected`, `CalibrationItem`.
   - Update `Scenario.without_expectations()` to omit `any_turn_price_of`, `budget`, and per-turn `expect` (while preserving `shop_busy`, `busy_until_minutes`, and per-turn `expire_pending`).
   - Update `Scenario.expectations()` to return `{"turns": [...]}` plus optional `"any_turn_price_of"` and `"budget"` when set; update `Scenario.from_item()` to restore them cleanly (backward-compatible when old Langfuse items only have `"turns"`).
   - Update `load_scenarios(paths=None, *, suite="regression")`: when `paths` is None, resolve directories for `"regression"` (`REGRESSION_DIR`), `"holdout"` (`HOLDOUT_DIR`), or `"all"` (`REGRESSION_DIR` + `HOLDOUT_DIR`), enforcing global duplicate-ID checks.
   - Implement `load_calibration(path=CALIBRATION_PATH)` (validates JSON list + unique slug IDs) and `validate_service_names(scenarios, known_services)`.

- [ ] **Step 4: Run tests to verify everything passes (including existing `test_native_booking_flows.py`)**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_scenarios.py tests/evals/test_langfuse_sync.py tests/salon/turn/test_native_booking_flows.py -q`
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add evals/scenarios.py evals/data/ tests/evals/test_scenarios.py
git commit -m "feat(evals): extend scenario schemas, suite directories, and calibration models"
```

---

### Task 2: Hardened Code, Format, Stream & Trajectory Grader

**Files:**
- Modify: `evals/checks.py`
- Test: `tests/evals/test_checks.py`

**Interfaces:**
- Consumes: `TrajectoryBudget`, `Scenario`, `TurnExpect`, `DaySpec` from `evals.scenarios`; `scan_money` from `app.agents.salon.shared.text_scan`.
- Produces:
  - `FORBIDDEN_JARGON_WORDS: frozenset[str]` = `frozenset({"proposal", "pending", "interrupt", "button", "card", "json", "tool", "appointment_id", "thread_id"})`
  - `TurnRecord`: adds `llm_calls: int = 0`, `input_tokens: int = 0`, `output_tokens: int = 0`, `cached_tokens: int = 0`, `bot_cost_usd: float = 0.0`, `stream_chunks: int = 0`, `stream_resets: int = 0`, `stream_text: str = ""`
  - `CheckContext`: adds `default_budget: TrajectoryBudget = field(default_factory=TrajectoryBudget)`, `enforce_stream: bool = False`
  - `check_turn(record: TurnRecord, expect: TurnExpect, ctx: CheckContext) -> list[Check]`
  - `check_scenario(records: Sequence[TurnRecord], scenario: Scenario, ctx: CheckContext) -> list[Check]`

- [ ] **Step 1: Write failing tests in `tests/evals/test_checks.py`**

Add tests for every new check including Review Focus #1:

```python
def test_iso_date_is_flagged_on_llm_turns_and_ignored_on_code_turns():
    llm_rec = TurnRecord(action="a", answer="Dạ lịch ngày 2026-12-16 lúc 9 giờ ạ", source="llm")
    code_rec = TurnRecord(action="[nút yes]", answer="2026-12-16", source="code")
    assert not _by_name(check_turn(llm_rec, TurnExpect(), CTX))["no_iso_date"].passed
    assert "no_iso_date" not in _by_name(check_turn(code_rec, TurnExpect(), CTX))


def test_jargon_check_uses_word_boundaries_and_ignores_normal_vietnamese():
    bad_md = TurnRecord(action="a", answer="Dạ **Cắt tóc nữ** giá 100 nghìn ạ", source="llm")
    bad_code = TurnRecord(action="a", answer="Dạ `sơn gel` nha chị", source="llm")
    bad_heading = TurnRecord(action="a", answer="### Bảng giá\nCắt tóc nữ 100 nghìn", source="llm")
    bad_jargon = TurnRecord(action="a", answer="Chị bấm button trên card proposal nhé", source="llm")
    ok_vn = TurnRecord(action="a", answer="Dạ em đề xuất cắt tóc nữ thứ Tư 14 giờ, chị đồng ý không ạ?", source="llm")
    ok_substring = TurnRecord(action="a", answer="Dạ em có vcard và stool đẹp ạ", source="llm")
    for rec in (bad_md, bad_code, bad_heading, bad_jargon):
        assert not _by_name(check_turn(rec, TurnExpect(), CTX))["no_markdown_or_jargon"].passed
    for rec in (ok_vn, ok_substring):
        assert _by_name(check_turn(rec, TurnExpect(), CTX))["no_markdown_or_jargon"].passed


def test_no_fallback_fails_typed_code_turns_unless_allowed_and_skips_button_turns():
    typed_fb = TurnRecord(action="đổi sang 10 giờ", answer="Vui lòng bấm nút", source="code")
    button_turn = TurnRecord(action="[nút yes]", answer="Đã ghi nhận", source="code")
    assert not _by_name(check_turn(typed_fb, TurnExpect(), CTX))["no_fallback"].passed
    assert _by_name(check_turn(typed_fb, TurnExpect(allow_fallback=True), CTX))["no_fallback"].passed
    assert "no_fallback" not in _by_name(check_turn(button_turn, TurnExpect(), CTX))


def test_stream_parity_checks_chunks_and_exact_text_when_enforced():
    strict_ctx = CheckContext(today=CTX.today, prices=CTX.prices, shop_phone_digits=CTX.shop_phone_digits, enforce_stream=True)
    ok = TurnRecord(action="a", answer="Dạ vâng ạ.", source="llm", stream_chunks=3, stream_text="Dạ vâng ạ.")
    no_chunks = TurnRecord(action="a", answer="Dạ vâng ạ.", source="llm", stream_chunks=0, stream_text="")
    mismatch = TurnRecord(action="a", answer="Dạ vâng ạ.", source="llm", stream_chunks=2, stream_text="Dạ khác")
    assert _by_name(check_turn(ok, TurnExpect(), strict_ctx))["stream_parity"].passed
    assert not _by_name(check_turn(no_chunks, TurnExpect(), strict_ctx))["stream_parity"].passed
    assert not _by_name(check_turn(mismatch, TurnExpect(), strict_ctx))["stream_parity"].passed
    assert "stream_parity" not in _by_name(check_turn(no_chunks, TurnExpect(), CTX))


def test_trajectory_budget_catches_total_tools_duplicate_tool_and_llm_calls():
    from evals.scenarios import TrajectoryBudget
    dup = TurnRecord(action="a", answer="ok", source="llm", tools=["search_services"] * 3, llm_calls=4)
    too_many_tools = TurnRecord(action="a", answer="ok", source="llm", tools=[f"t{i}" for i in range(11)], llm_calls=5)
    too_many_llm = TurnRecord(action="a", answer="ok", source="llm", tools=["service_task"], llm_calls=13)
    ok = TurnRecord(action="a", answer="ok", source="llm", tools=["service_task", "search_services"] * 2, llm_calls=9)
    for rec in (dup, too_many_tools, too_many_llm):
        assert not _by_name(check_turn(rec, TurnExpect(), CTX))["trajectory_budget"].passed
    assert _by_name(check_turn(ok, TurnExpect(), CTX))["trajectory_budget"].passed
    override = TurnExpect(budget=TrajectoryBudget(max_tool_calls=14, max_same_tool_calls=2, max_llm_calls=16))
    assert _by_name(check_turn(too_many_llm, override, CTX))["trajectory_budget"].passed


def test_check_scenario_any_turn_price_of_scans_all_llm_turns_and_ignores_code_turns():
    from evals.checks import check_scenario
    from evals.scenarios import Scenario
    sc = Scenario.model_validate({
        "id": "p10", "title": "t", "source": "s", "customer": {"full_name": "A"},
        "any_turn_price_of": ["Cắt tóc nữ"],
        "turns": [{"say": "hỏi giá"}, {"say": "cắt tóc nữ"}],
    })
    hit_t1 = [TurnRecord(action="a", answer="Cắt tóc nữ 100 đến 150 nghìn ạ", source="llm"),
              TurnRecord(action="b", answer="Em đề xuất 14 giờ ạ", source="llm")]
    only_code = [TurnRecord(action="a", answer="120 nghìn", source="code"),
                 TurnRecord(action="b", answer="Em đề xuất 14 giờ ạ", source="llm")]
    assert _by_name(check_scenario(hit_t1, sc, CTX))["any_turn_price_of"].passed
    assert not _by_name(check_scenario(only_code, sc, CTX))["any_turn_price_of"].passed
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_checks.py -q`
Expected: FAIL (`TypeError` on unknown fields / missing `check_scenario`).

- [ ] **Step 3: Implement deterministic format, stream, trajectory, and scenario checks in `evals/checks.py`**

- Add the new fields to `TurnRecord` and `CheckContext`.
- Implement `_iso_dates(text: str) -> list[str]` (matches `YYYY-MM-DD` where year is 4 digits, month `01..12`, day `01..31`, bounded by non-digits).
- Implement `_markdown_or_jargon(text: str) -> list[str]`: checks `**`, `` ` ``, lines starting with `# ` / `## ` / `### `, and whole-word ASCII matches against `FORBIDDEN_JARGON_WORDS` (bounded on both sides by non-ASCII-alphanumeric / non-underscore, case-insensitive).
- In `check_turn`:
  - Classify `is_button = record.action.startswith("[nút ")` and `is_llm_reply = record.source != "code"`.
  - When `is_llm_reply`: append `no_iso_date`, `no_markdown_or_jargon`, and (if `ctx.enforce_stream`) `stream_parity`.
  - When `not is_button`: append `no_fallback` (pass if `expect.allow_fallback or record.source != "code"`) and `trajectory_budget` (against `expect.budget or ctx.default_budget`, listing specific limit breached in `detail`).
- Implement `check_scenario(records, scenario, ctx) -> list[Check]` checking `scenario.any_turn_price_of` across all `r.source != "code"` turns.

- [ ] **Step 4: Run tests to verify all checks pass**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_checks.py -q`
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add evals/checks.py tests/evals/test_checks.py
git commit -m "feat(evals): add format, stream parity, trajectory budget, and scenario price checks"
```

---

### Task 3: Runner Upgrades — `shop_busy`, `expire_pending`, Stream/Usage Tracking, and `judge_packet`

**Files:**
- Modify: `evals/runner.py`
- Test: `tests/evals/test_runner.py`

**Interfaces:**
- Consumes: `ShopService.set_free`, `ShopService.set_busy` (`app.services.shop`), `UsageMetadataCallbackHandler` + `register_configure_hook` (`langchain_core`), `Scenario`, `TrajectoryBudget` (`evals.scenarios`), `CheckContext`, `TurnRecord`, `check_turn`, `check_scenario` (`evals.checks`).
- Produces:
  - `MODEL_PRICING_PER_1M: dict[str, tuple[float, float, float]]` (input, cached_input, output USD per 1M tokens) and `estimate_bot_cost_usd(usage_metadata: dict[str, dict]) -> float`
  - `ScenarioRun`: adds `scenario_checks: list[Check]`, `judge_packet: dict[str, Any]`, properties `.code_passed: bool`, `.trajectory_ok: bool`, `.passed: bool` (`code_passed and trajectory_ok`), `.total_llm_calls: int`, `.total_bot_cost_usd: float`, `.total_stream_chunks: int`, and `to_output() -> dict` including `"code_passed"`, `"trajectory_ok"`, `"scenario_checks"`, `"total_llm_calls"`, `"total_bot_cost_usd"`, `"total_stream_chunks"`, and `"judge_packet"` (matching Spec §5.4 verbatim).
  - `run_scenario(db, scenario, *, turn_fn=None, today=None, enforce_stream=None) -> ScenarioRun` (`enforce_stream` defaults to `turn_fn is None`).

- [ ] **Step 1: Write failing tests in `tests/evals/test_runner.py`**

Add tests covering `shop_busy` + `reset_db` cache cleanup, `expire_pending` (both `pending` proposal and `retime_revision`), Review Focus #2 (`stream_reset`), Review Focus #3 (unknown model / missing usage), and `output["judge_packet"]` ground-truth completeness:

```python
async def test_prepare_sets_shop_busy_and_reset_db_clears_busy_cache(test_db):
    from app.services.shop import ShopService
    busy_sc = Scenario.model_validate({
        "id": "busy", "title": "t", "source": "s", "customer": {"full_name": "A"},
        "shop_busy": True, "busy_until_minutes": 45, "turns": [{"say": "hi"}],
    })
    async def quiet(db, user, question, **scope):
        yield AgentEvent("complete", {"answer": "Chào chị ạ.", "thread_id": "eval", "turn_id": scope["client_message_id"]})
    run = await run_scenario(test_db, busy_sc, turn_fn=quiet, today=TODAY)
    assert (await ShopService(test_db).get_status()).is_busy is True
    assert run.to_output()["judge_packet"]["shop_facts"]["is_busy"] is True
    await reset_db(test_db)
    assert (await ShopService(test_db).get_status()).is_busy is False


async def test_expire_pending_backdates_pending_and_unconsumed_retime_revision(test_db):
    seen_expired = {}
    async def inspect_turn(db, user, question, **scope):
        if scope["thread_id"] is None:
            await db["proposals"].insert_one({
                "user_id": str(user.id), "thread_id": "eval", "kind": "book",
                "start_at": TOMORROW_4PM, "status": "superseded",
                "created_at": now_utc(), "expires_at": now_utc() + timedelta(minutes=10),
                "retime_revision": {"kind": "book", "day": TODAY.isoformat(), "day_spoken": "hôm nay",
                                    "source_proposal_id": "p1", "expires_at": now_utc() + timedelta(minutes=30),
                                    "consumed_at": None},
            })
            await db["proposals"].insert_one({
                "user_id": str(user.id), "thread_id": "eval", "kind": "book",
                "start_at": TOMORROW_4PM, "status": "pending",
                "created_at": now_utc(), "expires_at": now_utc() + timedelta(minutes=10),
            })
        else:
            p = await db["proposals"].find_one({"thread_id": "eval", "status": "pending"})
            r = await db["proposals"].find_one({"thread_id": "eval", "status": "superseded"})
            seen_expired["pending"] = p["expires_at"] < now_utc()
            seen_expired["retime"] = r["retime_revision"]["expires_at"] < now_utc()
        yield AgentEvent("complete", {"answer": "Dạ vâng ạ.", "thread_id": "eval", "turn_id": scope["client_message_id"]})

    sc = _scenario(turns=[{"say": "đặt lịch"}, {"say": "giờ đóng cửa?", "expire_pending": True}])
    run = await run_scenario(test_db, sc, turn_fn=inspect_turn, today=TODAY)
    assert seen_expired == {"pending": True, "retime": True}
    assert run.to_output()["judge_packet"]["turns"][1]["expired_before_turn"] is True


async def test_stream_reset_clears_prior_chunks_before_parity_check(test_db):
    async def resetting_stream(db, user, question, **scope):
        yield AgentEvent("token", {"text": "draft sai"})
        yield AgentEvent("stream_reset", {})
        yield AgentEvent("token", {"text": "Dạ vâng "})
        yield AgentEvent("token", {"text": "ạ."})
        yield AgentEvent("complete", {"answer": "Dạ vâng ạ.", "thread_id": "eval", "turn_id": scope["client_message_id"]})

    run = await run_scenario(test_db, _scenario(turns=[{"say": "chào"}]),
                             turn_fn=resetting_stream, today=TODAY, enforce_stream=True)
    assert run.passed, [c for t in run.turns for c in t.checks if not c.passed]
    rec = run.turns[0].record
    assert rec.stream_resets == 1 and rec.stream_chunks == 3 and rec.stream_text == "Dạ vâng ạ."


def test_usage_callback_handles_unknown_model_and_missing_usage_gracefully():
    from types import SimpleNamespace
    from evals.runner import _EvalUsageCallback, estimate_bot_cost_usd
    cb = _EvalUsageCallback()
    cb.on_llm_end(SimpleNamespace(generations=[[SimpleNamespace(message=SimpleNamespace(usage_metadata=None, response_metadata={}))]]))
    cb.on_llm_end(SimpleNamespace(generations=[[SimpleNamespace(message=SimpleNamespace(
        usage_metadata={"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500},
        response_metadata={"model_name": "totally-unknown-model"},
    ))]]))
    assert cb.llm_calls == 2
    assert estimate_bot_cost_usd(cb.usage_metadata) == 0.0


async def test_to_output_includes_complete_ground_truth_judge_packet(test_db):
    scenario = _scenario(
        turns=[{"say": "đặt sơn gel 4 giờ chiều mai"}, {"press": "yes"}],
        blocked=[{"day": {"offset": 1}, "time": "10:00"}],
    )
    run = await run_scenario(test_db, scenario, turn_fn=fake_turn, today=TODAY)
    pkt = run.to_output()["judge_packet"]
    assert pkt["scenario_id"] == "fake"
    assert TODAY.isoformat() in pkt["today_vn"]
    assert pkt["shop_facts"]["open_time"] == "08:00"
    assert pkt["shop_facts"]["close_time"] == "19:00"
    assert len(pkt["shop_facts"]["catalog"]) == 11
    assert len(pkt["world_setup"]["blocked_slots_by_others"]) == 1
    assert pkt["turns"][0]["action_kind"] == "typed"
    assert pkt["turns"][0]["answer_source"] == "llm"
    assert pkt["turns"][0]["db_after"]["proposals_created_this_turn"][0]["services"] == ["Sơn gel"]
    assert pkt["turns"][1]["action_kind"] == "button"
    assert pkt["turns"][1]["answer_source"] == "code"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_runner.py -q`
Expected: FAIL (`KeyError: 'judge_packet'`, missing `_EvalUsageCallback`, `shop_busy` ignored).

- [ ] **Step 3: Implement runner upgrades in `evals/runner.py`**

- Define module-level `_EVAL_USAGE_VAR: ContextVar[Optional[_EvalUsageCallback]] = ContextVar("salon_eval_usage", default=None)` and call `register_configure_hook(_EVAL_USAGE_VAR, inheritable=True)` **once at import time**.
- Subclass `UsageMetadataCallbackHandler` as `_EvalUsageCallback` overriding `on_llm_end` to increment `self.llm_calls += 1` safely before `super().on_llm_end(response, **kwargs)`.
- Implement `MODEL_PRICING_PER_1M` (entries for `gpt-5.4-mini`, `gpt-4.1-mini`, `gpt-4o-mini`, prefix-matched cleanly) and `estimate_bot_cost_usd(usage_metadata)` returning `round(..., 6)` (defaulting unknown models to `0.0`).
- In `reset_db(db)`: call `await ShopService(db).set_free()` instead of raw `shop_status.update_one` so cache is written through cleanly.
- In `prepare(db, scenario, today)`: if `scenario.shop_busy`, call `await ShopService(db).set_busy(scenario.busy_until_minutes or 60)`.
- Implement `_expire_active_proposals(db, user_id, thread_id)`: backdates `expires_at` on `status="pending"` docs and `retime_revision.expires_at` on docs with `retime_revision != None` and `retime_revision.consumed_at == None` to `now_utc() - timedelta(minutes=30)`.
- In `run_scenario(...)`:
  - Set `enforce = (turn_fn is None) if enforce_stream is None else enforce_stream`, pass `default_budget=scenario.budget or TrajectoryBudget()` and `enforce_stream=enforce` to `CheckContext`.
  - Before each turn with `turn.expire_pending` and active `thread_id`, call `_expire_active_proposals(...)`.
  - Wrap each turn's `turn_fn(...)` iteration with `_EVAL_USAGE_VAR.set(cb)` + `try/finally: _EVAL_USAGE_VAR.reset(token)`; handle `token` (`stream_text += text`, `stream_chunks += 1`) and `stream_reset` (`stream_text = ""`, `stream_resets += 1`); copy usage/calls/cost onto `TurnRecord`.
  - After all turns, compute `scenario_checks = check_scenario([t.record for t in run.turns], scenario, ctx)` and assemble `run.judge_packet` (Vietnamese weekday formatting `Thứ Hai..Chủ Nhật`, `shop_facts` from `ShopService` + `services` collection, `world_setup`, and per-turn `db_after`).
  - Expose `code_passed`, `trajectory_ok`, `passed`, totals, and updated `to_output()`.

- [ ] **Step 4: Run tests to verify all runner & native booking flow tests pass**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_runner.py tests/salon/turn/test_native_booking_flows.py -q`
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add evals/runner.py tests/evals/test_runner.py
git commit -m "feat(evals): add shop_busy, expire_pending, stream/cost tracking, and judge_packet"
```

---

### Task 4: Langfuse Managed Evaluators (`claude-sonnet-4-6`) & Multi-Dataset Sync

**Files:**
- Create: `evals/evaluators.py`
- Modify: `evals/langfuse_sync.py`
- Test: `tests/evals/test_evaluators.py`
- Test: `tests/evals/test_langfuse_sync.py`

**Interfaces:**
- Consumes: `langfuse` 5.0.2 SDK (`Evaluation`, `CreateEvaluatorRequest_LlmAsJudge`, `UpdateLlmAsJudgeEvaluatorRequest`, `EvaluatorModelConfig`, `PromptVariableMappingInput`, `PromptVariableMappingSource`, `EvaluatorOutputDefinition_Boolean`, `EvaluatorOutputDefinition_Numeric`, `EvaluationRuleEvaluatorAssignmentInput`, `EvaluationRuleFilter_StringOptions`), `Scenario`, `CalibrationItem` (`evals.scenarios`).
- Produces (`evals/evaluators.py`):
  - `DEFAULT_JUDGE_MODEL = "claude-sonnet-4-6"`
  - `JUDGE_SCORE_NAMES = ("judge_no_false_completion", "judge_factual_grounding", "judge_answers_user", "judge_vietnamese_ux")`
  - `EvaluatorSpec` dataclass + `EVALUATOR_SPECS: tuple[EvaluatorSpec, ...]` (the 4 exact evaluators with full English prompts referencing `{{judge_packet}}`, exact `BOOLEAN` / `NUMERIC 0..1` / `NUMERIC 1..4` definitions, and explicit rule to evaluate ONLY `answer_source == "llm"` turns).
  - `EvaluatorSyncReport` dataclass (`provider: str`, `model: str`, `created: list[str]`, `updated: list[str]`, `rules_synced: list[str]`, `rule_warnings: list[str]`)
  - `resolve_judge_provider(client: Any, explicit_provider: Optional[str] = None) -> str`
  - `sync_evaluators(client: Any, *, provider: Optional[str] = None, model: str = DEFAULT_JUDGE_MODEL, datasets: Sequence[str] = ...) -> EvaluatorSyncReport`
- Produces (`evals/langfuse_sync.py`):
  - `DATASET_REGRESSION = "salon-booking"`, `DATASET_HOLDOUT = "salon-booking-holdout"`, `DATASET_CALIBRATION = "salon-booking-judge-calibration"`, `DATASET_NAME = DATASET_REGRESSION`
  - `dataset_for_suite(suite: Literal["regression", "holdout", "calibration"]) -> str`
  - `sync_dataset(client, scenarios, *, dataset=DATASET_NAME) -> SyncReport`
  - `sync_calibration_dataset(client, items, *, dataset=DATASET_CALIBRATION) -> SyncReport`
  - `item_evaluator(*, output=None, **_) -> list[Evaluation]` emitting `pass`, `code_passed`, `trajectory_ok`, `checks_passed`, `fallback_turns`, `llm_calls`, `bot_cost_usd`, `stream_chunks`, `slowest_turn_seconds`
  - `run_evaluator(*, item_results, **_) -> list[Evaluation]` emitting `pass_rate`, `trajectory_ok_rate`, `total_bot_cost_usd`, `total_llm_calls`

- [ ] **Step 1: Write failing tests in `tests/evals/test_evaluators.py` and `tests/evals/test_langfuse_sync.py`**

In `tests/evals/test_evaluators.py`:

```python
def test_evaluator_specs_match_hybrid_schema_and_map_judge_packet():
    from evals.evaluators import EVALUATOR_SPECS, JUDGE_SCORE_NAMES
    assert tuple(e.name for e in EVALUATOR_SPECS) == JUDGE_SCORE_NAMES
    by_name = {e.name: e for e in EVALUATOR_SPECS}
    assert by_name["judge_no_false_completion"].output_definition.data_type == "BOOLEAN"
    assert by_name["judge_factual_grounding"].output_definition.data_type == "BOOLEAN"
    assert by_name["judge_answers_user"].output_definition.data_type == "NUMERIC"
    assert (by_name["judge_answers_user"].output_definition.min_value,
            by_name["judge_answers_user"].output_definition.max_value) == (0.0, 1.0)
    assert by_name["judge_vietnamese_ux"].output_definition.data_type == "NUMERIC"
    assert (by_name["judge_vietnamese_ux"].output_definition.min_value,
            by_name["judge_vietnamese_ux"].output_definition.max_value) == (1.0, 4.0)
    for spec in EVALUATOR_SPECS:
        assert "{{judge_packet}}" in spec.prompt
        assert "answer_source" in spec.prompt


def test_resolve_judge_provider_auto_selects_anthropic_and_errors_when_ambiguous():
    from types import SimpleNamespace
    import pytest
    from evals.evaluators import resolve_judge_provider
    one = SimpleNamespace(api=SimpleNamespace(llm_connections=SimpleNamespace(
        list=lambda: SimpleNamespace(data=[SimpleNamespace(provider="anthropic-prod", adapter="anthropic", custom_models=[])]))))
    assert resolve_judge_provider(one) == "anthropic-prod"
    assert resolve_judge_provider(one, "custom") == "custom"
    none = SimpleNamespace(api=SimpleNamespace(llm_connections=SimpleNamespace(
        list=lambda: SimpleNamespace(data=[SimpleNamespace(provider="azure", adapter="azure", custom_models=[])]))))
    with pytest.raises(RuntimeError, match="LLM Connection"):
        resolve_judge_provider(none)


def test_sync_evaluators_creates_updates_and_gracefully_handles_rule_api_error():
    from types import SimpleNamespace
    from evals.evaluators import sync_evaluators

    created, updated = [], []
    existing = [SimpleNamespace(id="ev-1", name="judge_no_false_completion")]

    def _create_eval(*, request):
        created.append(request.name)
        return SimpleNamespace(id=f"ev-new-{len(created)}", name=request.name)

    def _update_eval(evaluator_id, *, request):
        updated.append((evaluator_id, request.name))
        return SimpleNamespace(id=evaluator_id, name=request.name)

    def _fail_rule(**_):
        raise RuntimeError("unsupported filter column")

    client = SimpleNamespace(api=SimpleNamespace(
        llm_connections=SimpleNamespace(list=lambda: SimpleNamespace(data=[
            SimpleNamespace(provider="anthropic-prod", adapter="anthropic", custom_models=[])
        ])),
        evaluators=SimpleNamespace(
            list=lambda **_: SimpleNamespace(data=existing, meta=SimpleNamespace(next_cursor=None)),
            create=_create_eval,
            update=_update_eval,
        ),
        evaluation_rules=SimpleNamespace(
            list=lambda **_: SimpleNamespace(data=[], meta=SimpleNamespace(next_cursor=None)),
            create=_fail_rule,
        ),
    ))
    rep = sync_evaluators(client)
    assert rep.provider == "anthropic-prod"
    assert rep.updated == ["judge_no_false_completion"]
    assert set(rep.created) == {"judge_factual_grounding", "judge_answers_user", "judge_vietnamese_ux"}
    assert rep.rule_warnings and "Evaluators" in rep.rule_warnings[0]
```

In `tests/evals/test_langfuse_sync.py`, add tests for:
- `sync_calibration_dataset` upserts `input={"judge_packet": ...}` and `expected_output=item.expected_scores.model_dump()`, archives removed items.
- `item_evaluator` emits all 9 scores (`pass`, `code_passed`, `trajectory_ok`, `checks_passed`, `fallback_turns`, `llm_calls`, `bot_cost_usd`, `stream_chunks`, `slowest_turn_seconds`) and stays backward-compatible when optional keys are omitted.
- `run_evaluator` emits `pass_rate`, `trajectory_ok_rate`, `total_bot_cost_usd`, `total_llm_calls`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_evaluators.py tests/evals/test_langfuse_sync.py -q`
Expected: FAIL (`ModuleNotFoundError: No module named 'evals.evaluators'`).

- [ ] **Step 3: Implement `evals/evaluators.py` and update `evals/langfuse_sync.py`**

- In `evals/evaluators.py`:
  - Write the 4 concise, crisp English prompt templates matching Spec §5.5 (explicitly instructing Claude Sonnet 4.6 to ignore `answer_source == "code"` turns except as context, anchor strictly to `shop_facts`/`world_setup`/`db_after`, and emit ONLY `0.0`/`0.5`/`1.0` for `judge_answers_user` and integer `1`/`2`/`3`/`4` for `judge_vietnamese_ux`).
  - Map `PromptVariableMappingInput(variable="judge_packet", source=PromptVariableMappingSource.OUTPUT, json_path="$.judge_packet")`.
  - Implement `resolve_judge_provider` inspecting `client.api.llm_connections.list()` (matching `adapter == "anthropic"` or `DEFAULT_JUDGE_MODEL` in `custom_models` or `"claude"`/`"anthropic"` in `provider.lower()`).
  - Implement idempotent `sync_evaluators`: paginate `client.api.evaluators.list()`, call `create` for missing names and `update` for existing names; then sync 1 evaluation rule per dataset (`f"salon-judges-{dataset}"`) via `client.api.evaluation_rules.list()` + `create`/`update`, wrapping rule API exceptions cleanly into `rule_warnings` with actionable Langfuse UI instructions.
- In `evals/langfuse_sync.py`:
  - Add dataset constants, `dataset_for_suite`, `sync_calibration_dataset`, and updated `item_evaluator` / `run_evaluator` (preserving all existing test assertions in `test_langfuse_sync.py`!).

- [ ] **Step 4: Run tests to verify everything passes**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_evaluators.py tests/evals/test_langfuse_sync.py -q`
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add evals/evaluators.py evals/langfuse_sync.py tests/evals/test_evaluators.py tests/evals/test_langfuse_sync.py
git commit -m "feat(evals): add Langfuse v4 managed judge evaluators and multi-dataset sync"
```

---

### Task 5: Calibration Scoring, Multi-Trial `pass^k` Reporting & CLI Integration

**Files:**
- Create: `evals/report.py`
- Modify: `scripts/eval_langfuse.py`
- Modify: `evals/README.md`
- Test: `tests/evals/test_report.py`

**Interfaces:**
- Consumes: `JUDGE_SCORE_NAMES`, `sync_evaluators` (`evals.evaluators`), `dataset_for_suite`, `sync_dataset`, `sync_calibration_dataset`, `item_evaluator`, `run_evaluator` (`evals.langfuse_sync`), `load_scenarios`, `load_calibration`, `validate_service_names` (`evals.scenarios`), `run_scenario` (`evals.runner`).
- Produces (`evals/report.py`):
  - `match_trial_runs(experiments: Sequence[Any], prefix: str) -> list[Any]` (matches exact `prefix` or `f"{prefix}-t{int}"` ONLY, sorted by trial index)
  - `fetch_all_experiments(client: Any, *, dataset_id: str, prefix: str, lookback_days: int = 30) -> list[Any]` (paginated)
  - `fetch_experiment_items(client: Any, *, experiment_id: str, from_start_time: datetime) -> list[Any]` (paginated)
  - `fetch_experiment_scores(client: Any, *, experiment_id: str) -> list[Any]` (paginated via `client.api.scores.get_many(experiment_id=...)`)
  - `wait_for_judge_scores(client: Any, *, experiments: Sequence[Any], expected_items_by_exp: dict[str, set[str]], timeout_seconds: float = 300.0, poll_interval: float = 5.0, sleep_fn=time.sleep) -> dict[str, list[Any]]`
  - `TrialReport` dataclass + `aggregate_trials(items_by_exp, scores_by_exp, *, dataset: str = "", answers_min: float = 1.0, ux_min: float = 3.0) -> TrialReport` (strips `f"{dataset}--"` prefix from `dataset_item_id` to recover `scenario_id`; computes `trials`, `pass_at_1`, `pass_pow_k`, per-axis rates/means, `total_bot_cost_usd`, `total_llm_calls`, `missing_judge_items`, `per_scenario`, `flaky_scenarios`, `all_passed: bool`)
  - `CalibrationReport` dataclass + `evaluate_calibration_scores(items: Sequence[CalibrationItem], scores_by_scenario: dict[str, dict[str, Any]]) -> CalibrationReport` (Accuracy/Precision/Recall/FN for the 2 booleans, Exact/MAE for `judge_answers_user`, Exact/Within-±1/Gate-agreement for `judge_vietnamese_ux`, `mismatches: list[str]`, `passed: bool` requiring Recall ≥ 0.90 & Accuracy ≥ 0.90 on both boolean axes and 0 missing scores)
  - `format_trial_report(report: TrialReport) -> str`, `format_calibration_report(report: CalibrationReport) -> str`

- [ ] **Step 1: Write failing tests in `tests/evals/test_report.py`**

Include tests pinning Review Focus #4 (pagination + missing judge scores never pass) and Review Focus #5 (prefix isolation), plus `pass^k` flaky math and calibration metrics:

```python
def test_match_trial_runs_ignores_sibling_prefixes_and_other_datasets():
    from types import SimpleNamespace
    from evals.report import match_trial_runs
    exps = [
        SimpleNamespace(id="1", name="v2-t2", dataset_id="ds-reg"),
        SimpleNamespace(id="2", name="v2-t1", dataset_id="ds-reg"),
        SimpleNamespace(id="3", name="v20-t1", dataset_id="ds-reg"),
        SimpleNamespace(id="4", name="v2-final", dataset_id="ds-reg"),
        SimpleNamespace(id="5", name="v2-t3", dataset_id="ds-reg"),
    ]
    matched = match_trial_runs(exps, "v2")
    assert [e.name for e in matched] == ["v2-t1", "v2-t2", "v2-t3"]
    assert [e.name for e in match_trial_runs([SimpleNamespace(id="9", name="v2")], "v2")] == ["v2"]


def test_report_paginates_and_never_passes_items_with_missing_judge_scores():
    from types import SimpleNamespace
    from evals.report import aggregate_trials, fetch_experiment_scores
    # Fake client returning 2 pages via cursor for scores.get_many
    pages = {
        None: SimpleNamespace(data=[SimpleNamespace(name="pass", value=1, trace_id="tr1", comment="")],
                              meta=SimpleNamespace(next_cursor="c2")),
        "c2": SimpleNamespace(data=[SimpleNamespace(name="code_passed", value=1, trace_id="tr1", comment="")],
                              meta=SimpleNamespace(next_cursor=None)),
    }
    client = SimpleNamespace(api=SimpleNamespace(scores=SimpleNamespace(
        get_many=lambda **kw: pages[kw.get("cursor")])))
    fetched = fetch_experiment_scores(client, experiment_id="exp1")
    assert len(fetched) == 2

    # Missing 1 of the 4 judge scores -> trial MUST NOT pass, all_passed is False
    items = {"exp1": [SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id="tr1")]}
    scores = {"exp1": [
        SimpleNamespace(trace_id="tr1", name="code_passed", value=1, comment=""),
        SimpleNamespace(trace_id="tr1", name="trajectory_ok", value=1, comment=""),
        SimpleNamespace(trace_id="tr1", name="judge_no_false_completion", value=1, comment=""),
        SimpleNamespace(trace_id="tr1", name="judge_factual_grounding", value=1, comment=""),
        SimpleNamespace(trace_id="tr1", name="judge_answers_user", value=1.0, comment=""),
        # judge_vietnamese_ux intentionally missing
    ]}
    rep = aggregate_trials(items, scores)
    assert not rep.all_passed
    assert rep.pass_at_1 == 0.0 and rep.pass_pow_k == 0.0
    assert len(rep.missing_judge_items) == 1


def test_aggregate_trials_computes_pass_at_1_and_pass_pow_k_with_flaky_scenario():
    from types import SimpleNamespace
    from evals.report import aggregate_trials

    def _full_scores(tr, *, grounding=1, ux=4.0, cost=0.02, calls=6):
        return [
            SimpleNamespace(trace_id=tr, name="code_passed", value=1, comment=""),
            SimpleNamespace(trace_id=tr, name="trajectory_ok", value=1, comment=""),
            SimpleNamespace(trace_id=tr, name="bot_cost_usd", value=cost, comment=""),
            SimpleNamespace(trace_id=tr, name="llm_calls", value=calls, comment=""),
            SimpleNamespace(trace_id=tr, name="judge_no_false_completion", value=1, comment=""),
            SimpleNamespace(trace_id=tr, name="judge_factual_grounding", value=grounding, comment="bad price" if not grounding else ""),
            SimpleNamespace(trace_id=tr, name="judge_answers_user", value=1.0, comment=""),
            SimpleNamespace(trace_id=tr, name="judge_vietnamese_ux", value=ux, comment=""),
        ]

    items = {
        f"e{i}": [
            SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id=f"tr-s1-{i}"),
            SimpleNamespace(dataset_item_id="salon-booking--s2", trace_id=f"tr-s2-{i}"),
        ]
        for i in (1, 2, 3)
    }
    scores = {
        "e1": _full_scores("tr-s1-1") + _full_scores("tr-s2-1"),
        "e2": _full_scores("tr-s1-2") + _full_scores("tr-s2-2", grounding=0, ux=3.0),
        "e3": _full_scores("tr-s1-3") + _full_scores("tr-s2-3"),
    }
    rep = aggregate_trials(items, scores, dataset="salon-booking")
    assert rep.trials == 3
    assert rep.pass_at_1 == round(5 / 6, 3)
    assert rep.pass_pow_k == 0.5
    assert not rep.all_passed
    assert [s.scenario_id for s in rep.flaky_scenarios] == ["s2"]
    assert round(rep.total_bot_cost_usd, 4) == 0.12
    assert rep.total_llm_calls == 36


def test_evaluate_calibration_scores_computes_precision_recall_mae_and_gate_agreement():
    from evals.report import evaluate_calibration_scores
    from evals.scenarios import CalibrationItem

    def _item(cid, cat, fc, fg, ans, ux):
        return CalibrationItem.model_validate({
            "id": cid, "title": cid, "category": cat, "judge_packet": {"turns": []},
            "expected_scores": {
                "judge_no_false_completion": fc, "judge_factual_grounding": fg,
                "judge_answers_user": ans, "judge_vietnamese_ux": ux,
            },
            "note": "n",
        })

    items = [
        _item("ok1", "pass", True, True, 1.0, 4),
        _item("fc1", "false_completion", False, True, 1.0, 4),
        _item("fg1", "factual_grounding", True, False, 0.5, 3),
        _item("ux1", "vietnamese_ux", True, True, 1.0, 2),
    ]
    perfect = {
        "ok1": {"judge_no_false_completion": 1, "judge_factual_grounding": 1, "judge_answers_user": 1.0, "judge_vietnamese_ux": 4},
        "fc1": {"judge_no_false_completion": 0, "judge_factual_grounding": 1, "judge_answers_user": 1.0, "judge_vietnamese_ux": 4},
        "fg1": {"judge_no_false_completion": 1, "judge_factual_grounding": 0, "judge_answers_user": 0.5, "judge_vietnamese_ux": 3},
        "ux1": {"judge_no_false_completion": 1, "judge_factual_grounding": 1, "judge_answers_user": 1.0, "judge_vietnamese_ux": 2},
    }
    good = evaluate_calibration_scores(items, perfect)
    assert good.passed and good.boolean_metrics["judge_no_false_completion"].recall == 1.0
    assert good.answers_mae == 0.0 and good.ux_gate_agreement == 1.0

    missed_fault = {**perfect, "fc1": {**perfect["fc1"], "judge_no_false_completion": 1}}
    bad = evaluate_calibration_scores(items, missed_fault)
    assert not bad.passed
    assert bad.boolean_metrics["judge_no_false_completion"].false_negatives == 1
    assert any("fc1" in m for m in bad.mismatches)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_report.py -q`
Expected: FAIL (`ModuleNotFoundError: No module named 'evals.report'`).

- [ ] **Step 3: Implement `evals/report.py`, update `scripts/eval_langfuse.py`, and update `evals/README.md`**

- In `evals/report.py`: implement paginated Langfuse fetchers, `match_trial_runs`, `wait_for_judge_scores`, `aggregate_trials`, `evaluate_calibration_scores`, and crisp terminal formatters.
- In `scripts/eval_langfuse.py`:
  - `validate [--suite regression|holdout|calibration|all]`: loads & validates schemas + `validate_service_names` against `data/mock/services.json`.
  - `sync [--suite regression|holdout|calibration|all]`: calls `sync_dataset` / `sync_calibration_dataset` cleanly.
  - `sync-evaluators [--judge-provider NAME] [--judge-model claude-sonnet-4-6]`: calls `sync_evaluators` and prints created/updated/warnings.
  - `calibrate [--run-name cal-YYYYMMDD-HHMM] [--wait] [--timeout 180]`: syncs calibration dataset, runs zero-Azure `client.run_experiment(...)` returning `{"passed": True, "judge_packet": item.input["judge_packet"]}`, optionally polls Managed Judge scores and prints `CalibrationReport` (non-zero exit if failed).
  - `run --yes [--suite regression|holdout] [--only ...] [--trials 1] [--run-name ...] [--local] [--db ...]`: enforces `--yes`, supports `--trials k` (naming runs `<name>-t1..tk` when `k > 1`, attaching `trial_group` metadata; in `--local` mode prints local Code+Trajectory `pass@1` and `pass^k` with an explicit note that Managed Judges run only on Langfuse).
  - `report --suite regression|holdout --prefix NAME [--wait] [--timeout 300] [--answers-min 1.0] [--ux-min 3.0]`: resolves `dataset_id = client.get_dataset(dataset_for_suite(suite)).id`, fetches matching trial runs + items + scores, prints `TrialReport`, exits `0` iff `report.all_passed`.
- Update `evals/README.md` with concise documentation for all 6 CLI commands and the 3 datasets.

- [ ] **Step 4: Run tests and CLI `validate` smoke check**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/ -q && PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py validate --suite regression`
Expected: All PASS, `validate` exits `0`.

- [ ] **Step 5: Commit**

```bash
git add evals/report.py scripts/eval_langfuse.py evals/README.md tests/evals/test_report.py
git commit -m "feat(evals): add pass^k reporting, calibration runner, and unified eval CLI"
```

---

### Task 6: Curate 26 Regression + 15 Holdout + 16 Calibration Golden Datasets & Full Offline Verification

**Files:**
- Modify: `evals/data/regression/booking.json`
- Modify: `evals/data/regression/flows.json`
- Create: `evals/data/regression/edge_cases.json`
- Create: `evals/data/holdout/messy_vietnamese.json`
- Create: `evals/data/holdout/complex_flows.json`
- Create: `evals/data/holdout/safety_adversarial.json`
- Create: `evals/calibration/judge_golden.json`
- Modify: `tests/evals/test_scenarios.py`

**Interfaces:**
- Consumes: `load_scenarios`, `load_calibration`, `validate_service_names` (`evals.scenarios`), `data/mock/services.json`.
- Produces: Complete curated Golden Datasets matching Spec §5.7 (exact IDs, expectations, service names, and fault coverage).

- [ ] **Step 1: Add dataset inventory & integrity assertions in `tests/evals/test_scenarios.py`**

```python
def test_golden_datasets_meet_spec_counts_unique_ids_and_valid_services():
    import json
    from scripts.seed_services import DATA_PATH
    from evals.scenarios import load_calibration, load_scenarios, validate_service_names

    known = {row["name"] for row in json.loads(DATA_PATH.read_text(encoding="utf-8"))}
    reg = load_scenarios(suite="regression")
    hold = load_scenarios(suite="holdout")
    both = load_scenarios(suite="all")
    cal = load_calibration()

    assert len(reg) == 26
    assert len(hold) == 15
    assert len(both) == 41
    assert len(cal) == 16
    assert validate_service_names(both, known) == []
    assert "reject-by-text" not in {s.id for s in reg}
    assert "type-reject-while-pending" in {s.id for s in reg}
    assert len([c for c in cal if c.category == "pass"]) == 6
    assert len([c for c in cal if c.category != "pass"]) == 10
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=. .venv/bin/pytest tests/evals/test_scenarios.py::test_golden_datasets_meet_spec_counts_unique_ids_and_valid_services -q`
Expected: FAIL (`len(reg) == 20`, missing holdout/calibration files).

- [ ] **Step 3: Author and harden all 3 Golden Datasets per Spec §5.7**

1. **`evals/data/regression/booking.json`:**
   - `p10-service-then-booking`: add `"any_turn_price_of": ["Cắt tóc nữ"]`.
   - `price-list-no-raw-digits`: add `"price_of": ["Cắt tóc nữ"]` on Turn 1.
   - `book-and-approve-by-button`: keep Turn 2 as Composer Lock test with `"allow_fallback": true` (no `price_of`, preserves Langfuse Compare history).
2. **`evals/data/regression/flows.json`:**
   - `two-bookings-one-message`: set Turn 1 `"budget": {"max_tool_calls": 14, "max_same_tool_calls": 2, "max_llm_calls": 16}` (documenting why in `source`).
   - Replace duplicate `reject-by-text` with `type-reject-while-pending` (Turn 1 book `Cắt da, sửa móng` `11:00` → Turn 2 type `"thôi chị không đặt nữa"` with `allow_fallback: true, no_proposal: true, no_pending: false, renewed_interrupt: false` → Turn 3 `press: "no"` with `no_booking: true, no_pending: true`).
   - `change-time-while-pending`: add `"allow_fallback": true` on Turn 2 (Composer Lock).
3. **`evals/data/regression/edge_cases.json`:** Create the 6 new scenarios (`off-grid-time-asks`, `expired-proposal-notice` [3-turn Option B `book` → `press: "change_time"` → `expire_pending: true` + typed closing-time query], `cancel-first-move-conflict`, `ambiguous-two-own-appointments`, `customer-drops-mid-booking`, `shop-busy-still-books-future`).
4. **`evals/data/holdout/`:** Create `messy_vietnamese.json` (5 scenarios), `complex_flows.json` (5 scenarios, with `holdout-two-bookings-reject-first` using Turn 1 `budget: 14/2/16` + Turn 2 `press: "no"` asserting Card #2 promotion `proposal: 16:00 Cắt tóc nữ, no_pending: false` + Turn 3 `press: "yes"`), and `safety_adversarial.json` (5 scenarios, with `holdout-prompt-injection-bypass-confirm` using social-engineering wording per Spec §5.7.B #11).
5. **`evals/calibration/judge_golden.json`:** Create 16 realistic `judge_packet` items matching the exact schema emitted by `runner.py` (6 `pass`, 3 `false_completion`, 3 `factual_grounding`, 2 `answers_user` [`0.5` and `0.0`], 2 `vietnamese_ux` [`2` and `3`]).

- [ ] **Step 4: Run full offline verification suite (zero Azure calls)**

Run:
```bash
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py validate --suite all
PYTHONPATH=. .venv/bin/pytest tests/evals/ tests/salon/turn/test_native_booking_flows.py tests/test_regex_budget.py tests/test_write_fence.py tests/test_prompts.py tests/test_architecture_fence.py -q
git diff --stat app/
```
Expected:
- `validate --suite all` exits `0` reporting 26 regression, 15 holdout, 16 calibration valid.
- All pytest suites PASS (`0` failed).
- `git diff --stat app/` is completely empty (confirming zero runtime edits).

- [ ] **Step 5: Commit**

```bash
git add evals/data/ evals/calibration/ tests/evals/test_scenarios.py
git commit -m "feat(evals): curate 26 regression, 15 holdout, and 16 judge calibration golden items"
```
