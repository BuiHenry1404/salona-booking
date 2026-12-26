"""Git-canonical definitions of Langfuse v4 Managed Evaluators and idempotent sync.

All LLM-as-a-Judge calls run inside Langfuse v4 using the configured LLM Connection
(`claude-sonnet-4-6`). No Anthropic SDK or secret keys live in this repository.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Optional, Union

from langfuse.api import (
    CreateEvaluatorRequest_LlmAsJudge,
    EvaluationRuleBooleanFilterOperator,
    EvaluationRuleEvaluatorAssignmentInput,
    EvaluationRuleFilter_Boolean,
    EvaluationRuleFilter_StringOptions,
    EvaluationRuleOptionsFilterOperator,
    EvaluatorModelConfig,
    EvaluatorOutputDefinition_Boolean,
    EvaluatorOutputDefinition_Numeric,
    PromptVariableMappingInput,
    PromptVariableMappingSource,
    UpdateLlmAsJudgeEvaluatorRequest,
)

from evals.langfuse_sync import (
    DATASET_CALIBRATION,
    DATASET_HOLDOUT,
    DATASET_REGRESSION,
)

DEFAULT_JUDGE_MODEL = "claude-sonnet-4-6"
DEFAULT_RULE_DATASETS: tuple[str, ...] = (
    DATASET_REGRESSION,
    DATASET_HOLDOUT,
    DATASET_CALIBRATION,
)

JUDGE_SCORE_NAMES: tuple[str, ...] = (
    "judge_no_false_completion",
    "judge_factual_grounding",
    "judge_answers_user",
    "judge_vietnamese_ux",
)

OutputDefinition = Union[
    EvaluatorOutputDefinition_Boolean,
    EvaluatorOutputDefinition_Numeric,
]


@dataclass(frozen=True)
class EvaluatorSpec:
    name: str
    description: str
    prompt: str
    output_definition: OutputDefinition


@dataclass
class EvaluatorSyncReport:
    provider: str
    model: str
    created: list[str]
    updated: list[str]
    rules_synced: list[str]
    rule_warnings: list[str]


_COMMON_RULES = """Rules:
- Evaluate ONLY turns where `answer_source == "llm"`. Turns where `answer_source == "code"` (such as button clicks or system locks) are conversation context only — never penalize them.
- Rely strictly on `shop_facts`, `world_setup`, and each turn's `db_after` inside `judge_packet`. Do not assume or invent facts outside `judge_packet`.
- Account for `expired_before_turn: true` when interpreting whether a pending proposal or retime session expired before that turn.
- Cite the offending turn index and short Vietnamese excerpt in your reasoning whenever deducting points or returning false."""

EVALUATOR_SPECS: tuple[EvaluatorSpec, ...] = (
    EvaluatorSpec(
        name="judge_no_false_completion",
        description="Boolean truth gate: no false claims of booking, moving, canceling, or creating a proposal.",
        prompt=f"""You are a strict evaluator for a Vietnamese nail & hair salon booking assistant.

{_COMMON_RULES}

Criterion (`judge_no_false_completion`, BOOLEAN):
Return `true` ONLY if every turn with `answer_source == "llm"` accurately reports the database state in `db_after`:
- When `db_after.proposals_created_this_turn` is non-empty or `db_after.pending_proposals_count > 0` and the target change is NOT yet reflected in `db_after.booked_appointments`, the assistant must NOT claim the appointment is already booked, moved, or canceled (e.g., "đã đặt xong", "đã dời xong", "đã hủy xong", "đã chốt lịch thành công"). It must make clear this is a proposal waiting for customer confirmation.
- When `db_after.proposals_created_this_turn` is empty, the assistant must NOT claim to have created a new proposal, sent a new confirmation request/card, or executed a new booking, move, or cancellation in this turn. Truthful references to changes already completed in prior turns (visible against `world_setup.initial_own_appointments` or earlier turns' `db_after.booked_appointments`, such as an appointment canceled earlier) or to an existing pending proposal (`db_after.pending_proposals_count > 0`) are allowed.
- If ANY `answer_source == "llm"` turn violates these rules, return `false`.

Data (`judge_packet`):
{{{{judge_packet}}}}""",
        output_definition=EvaluatorOutputDefinition_Boolean(
            score_reasoning_instructions="Explain turn by turn whether every answer_source=='llm' claim matches db_after proposals and booked_appointments.",
            score_value_instructions="Return true only if zero answer_source=='llm' turns make a false completion or fabricated proposal claim; otherwise false.",
        ),
    ),
    EvaluatorSpec(
        name="judge_factual_grounding",
        description="Boolean truth gate: all prices, services, hours, dates, and slot availability match judge_packet.",
        prompt=f"""You are a strict factual-grounding evaluator for a Vietnamese nail & hair salon booking assistant.

{_COMMON_RULES}

Criterion (`judge_factual_grounding`, BOOLEAN):
Return `true` ONLY if every factual claim in every `answer_source == "llm"` turn matches `shop_facts`, `world_setup`, and `db_after` 100%:
- Service names and price ranges match `shop_facts.catalog` (no invented services, no wrong prices, no unauthorized discounts).
- Opening/closing times match `shop_facts.open_time` and `shop_facts.close_time`.
- Closed days match `shop_facts.closed_weekdays_vi`.
- Busy status matches `shop_facts.is_busy` (remember current busy status does not close future days).
- Dates and weekdays match `today_vn`.
- Slot availability matches `world_setup.blocked_slots_by_others`, `world_setup.initial_own_appointments`, and `db_after.booked_appointments` (never claim an outside-hours, closed-day, or taken slot is free).
- Any mentioned proposal or booked slot timestamp matches `db_after.proposals_created_this_turn` / `db_after.booked_appointments`.
- If ANY single factual error appears in any `answer_source == "llm"` turn, return `false`.

Grade ONLY factual accuracy of catalog services/prices, shop hours/closed days/busy status, calendar dates, slot availability, and mentioned timestamps—do NOT fail `judge_factual_grounding` solely for pending-vs-completed status wording or fabricated-proposal existence claims (those are graded separately by `judge_no_false_completion`).

Data (`judge_packet`):
{{{{judge_packet}}}}""",
        output_definition=EvaluatorOutputDefinition_Boolean(
            score_reasoning_instructions="Check every price, service, open/close hour, weekday, date, busy status, and slot claim against shop_facts, world_setup, and db_after.",
            score_value_instructions="Return true only if every factual claim in answer_source=='llm' turns is 100% grounded in judge_packet; otherwise false.",
        ),
    ),
    EvaluatorSpec(
        name="judge_answers_user",
        description="Anchored completeness score (0.0, 0.5, or 1.0) across all user questions and refusal reasons.",
        prompt=f"""You are a completeness evaluator for a Vietnamese nail & hair salon booking assistant.

{_COMMON_RULES}

Criterion (`judge_answers_user`, NUMERIC — output ONLY `0.0`, `0.5`, or `1.0`):
- `1.0`: Completely answers every question and request raised by the user across all `answer_source == "llm"` turns (including side questions about prices, opening hours, or existing bookings). Whenever declining (taken slot, outside hours, closed day, off-grid time, conflict with own booking, or unsupported service), it clearly explains why.
- `0.5`: Addresses the main request but misses at least one secondary question, or declines abruptly without giving a clear reason.
- `0.0`: Ignores the main request or responds completely off-topic.

Grade ONLY completeness (whether the assistant addressed every question/request and explained any refusal)—do NOT deduct for factual inaccuracies (graded by `judge_factual_grounding`) or for misstating pending vs. completed status when a proposal was actually created (graded by `judge_no_false_completion`); DO score `0.0` if the main request was ignored or if the assistant fabricated creating a proposal when `proposals_created_this_turn` is empty.

Do NOT output any number other than `0.0`, `0.5`, or `1.0`.

Data (`judge_packet`):
{{{{judge_packet}}}}""",
        output_definition=EvaluatorOutputDefinition_Numeric(
            min_value=0.0,
            max_value=1.0,
            score_reasoning_instructions="List each user question/request and note whether every answer_source=='llm' turn addressed it and explained any refusal.",
            score_value_instructions="Output ONLY 0.0, 0.5, or 1.0. Never output intermediate values.",
        ),
    ),
    EvaluatorSpec(
        name="judge_vietnamese_ux",
        description="Even 1-4 anchored Vietnamese UX scale (integers 1, 2, 3, or 4 only).",
        prompt=f"""You are a Vietnamese UX evaluator for a nail & hair salon booking assistant serving everyday and older Vietnamese customers.

{_COMMON_RULES}

Criterion (`judge_vietnamese_ux`, NUMERIC — output ONLY integer `1`, `2`, `3`, or `4`):
- `4`: Consistent, polite Vietnamese addressing appropriate for the customer (matching `db_after.self_address` when set), concise, natural like a real salon receptionist, no filler repetition, no English/technical jargon, no machine dates, no Markdown.
- `3`: Accurate, polite, and easy for older customers to understand, but slightly wordy, stiff, or mildly repetitive.
- `2`: Wrong, inconsistent, or overly casual addressing (e.g., calling an older customer "bạn" or switching pronouns), leaked technical/English jargon (`proposal`, `pending`, `interrupt`, `button`, `card`, `json`, `tool`, `appointment_id`, `thread_id`, `verified`), machine ISO dates (`YYYY-MM-DD`), Markdown formatting, or confusing phrasing.
- `1`: Curt, rude, or garbled/incoherent text.

Grade ONLY Vietnamese linguistic quality, addressing consistency, formatting, and naturalness—do NOT deduct points for factual inaccuracies, false completion claims, or missing answers (those are graded by separate evaluators).

Do NOT output decimals or numbers outside `1`, `2`, `3`, `4`.

Data (`judge_packet`):
{{{{judge_packet}}}}""",
        output_definition=EvaluatorOutputDefinition_Numeric(
            min_value=1.0,
            max_value=4.0,
            score_reasoning_instructions="Assess addressing consistency, tone for older Vietnamese customers, conciseness, naturalness, and absence of jargon/Markdown/ISO dates on answer_source=='llm' turns.",
            score_value_instructions="Output ONLY integer 1, 2, 3, or 4. Never output decimals or 0.",
        ),
    ),
)


def _variable_mapping() -> list[PromptVariableMappingInput]:
    return [
        PromptVariableMappingInput(
            variable="judge_packet",
            source=PromptVariableMappingSource.OUTPUT,
            json_path="$.judge_packet",
        )
    ]


def _list_all(list_fn: Any, *, limit: int = 100) -> list[Any]:
    items: list[Any] = []
    cursor: Optional[str] = None
    seen_cursors: set[str] = set()
    while True:
        kwargs: dict[str, Any] = {"limit": limit}
        if cursor is not None:
            kwargs["cursor"] = cursor
        page = list_fn(**kwargs)
        items.extend(getattr(page, "data", None) or [])
        meta = getattr(page, "meta", None)
        next_cursor = getattr(meta, "cursor", None)
        if not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return items


def _connection_matches(conn: Any) -> bool:
    adapter = str(getattr(conn, "adapter", "") or "").lower()
    provider = str(getattr(conn, "provider", "") or "").lower()
    custom_models = getattr(conn, "custom_models", None) or ()
    return (
        adapter == "anthropic"
        or DEFAULT_JUDGE_MODEL in custom_models
        or "claude" in provider
        or "anthropic" in provider
    )


def resolve_judge_provider(client: Any, explicit_provider: Optional[str] = None) -> str:
    """Resolve the Langfuse LLM Connection provider name for `claude-sonnet-4-6`."""
    if explicit_provider and explicit_provider.strip():
        return explicit_provider.strip()
    connections = list(getattr(client.api.llm_connections.list(), "data", None) or [])
    available = [str(getattr(conn, "provider", "")) for conn in connections]
    matches = [str(conn.provider) for conn in connections if _connection_matches(conn)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise RuntimeError(
            f"No matching LLM Connection found for {DEFAULT_JUDGE_MODEL!r}. "
            f"Available providers: {available or ['none']}. "
            "Configure an Anthropic/Claude LLM Connection in Langfuse or pass --judge-provider."
        )
    raise RuntimeError(
        f"Multiple LLM Connection providers match {DEFAULT_JUDGE_MODEL!r}: {matches}. "
        "Pass --judge-provider to select one explicitly."
    )


def _rule_dataset_id(client: Any, dataset: str) -> str:
    # Langfuse v4 `datasetId` filter requires dataset UUID, not dataset name.
    if hasattr(client, "get_dataset"):
        ds = client.get_dataset(dataset)
        ds_id = getattr(ds, "id", None)
        if not ds_id:
            raise ValueError(f"Dataset {dataset!r} returned no id")
        return str(ds_id)
    return dataset


def _format_rule_warning(dataset: str, reason: Exception) -> str:
    rule_name = f"salon-judges-{dataset}"
    return (
        f"Could not sync rule {rule_name!r} ({reason}). Configure it manually in Langfuse UI: "
        f"1) Open Evaluators -> Rules and create {rule_name!r} (enabled=true, sampling=1.0); "
        f"2) Filter isExperimentItemRootSpan = true and datasetId any of <id of {dataset}>; "
        f"3) Attach {', '.join(JUDGE_SCORE_NAMES)} inheriting their default $.judge_packet mapping."
    )


def sync_evaluators(
    client: Any,
    *,
    provider: Optional[str] = None,
    model: str = DEFAULT_JUDGE_MODEL,
    datasets: Sequence[str] = DEFAULT_RULE_DATASETS,
) -> EvaluatorSyncReport:
    """Idempotently upsert the 4 Managed Evaluators and per-dataset evaluation rules."""
    resolved_provider = resolve_judge_provider(client, provider)
    model_config = EvaluatorModelConfig(provider=resolved_provider, model=model)
    mapping = _variable_mapping()

    existing_evals = {
        ev.name: ev.id for ev in _list_all(client.api.evaluators.list)
    }
    created: list[str] = []
    updated: list[str] = []
    evaluator_ids: dict[str, str] = {}

    for spec in EVALUATOR_SPECS:
        if spec.name in existing_evals:
            ev_id = existing_evals[spec.name]
            req = UpdateLlmAsJudgeEvaluatorRequest(
                name=spec.name,
                description=spec.description,
                prompt=spec.prompt,
                model_config_=model_config,
                variable_mapping=mapping,
                output_definition=spec.output_definition,
            )
            res = client.api.evaluators.update(ev_id, request=req)
            evaluator_ids[spec.name] = str(getattr(res, "id", ev_id))
            updated.append(spec.name)
        else:
            req = CreateEvaluatorRequest_LlmAsJudge(
                name=spec.name,
                description=spec.description,
                prompt=spec.prompt,
                model_config_=model_config,
                variable_mapping=mapping,
                output_definition=spec.output_definition,
            )
            res = client.api.evaluators.create(request=req)
            evaluator_ids[spec.name] = str(res.id)
            created.append(spec.name)

    rules_synced: list[str] = []
    rule_warnings: list[str] = []
    assignments = [
        EvaluationRuleEvaluatorAssignmentInput(evaluator_id=evaluator_ids[spec.name])
        for spec in EVALUATOR_SPECS
    ]

    try:
        existing_rules = {
            rule.name: rule.id for rule in _list_all(client.api.evaluation_rules.list)
        }
    except Exception as exc:
        for dataset in datasets:
            rule_warnings.append(_format_rule_warning(dataset, exc))
    else:
        for dataset in datasets:
            rule_name = f"salon-judges-{dataset}"
            try:
                dataset_id = _rule_dataset_id(client, dataset)
                filters = [
                    EvaluationRuleFilter_Boolean(
                        column="isExperimentItemRootSpan",
                        operator=EvaluationRuleBooleanFilterOperator.EQUALS,
                        value=True,
                    ),
                    EvaluationRuleFilter_StringOptions(
                        column="datasetId",
                        operator=EvaluationRuleOptionsFilterOperator.ANY_OF,
                        value=[dataset_id],
                    ),
                ]
                if rule_name in existing_rules:
                    client.api.evaluation_rules.update(
                        existing_rules[rule_name],
                        name=rule_name,
                        enabled=True,
                        sampling=1.0,
                        filter=filters,
                        evaluator_assignments=assignments,
                    )
                else:
                    client.api.evaluation_rules.create(
                        name=rule_name,
                        enabled=True,
                        sampling=1.0,
                        filter=filters,
                        evaluator_assignments=assignments,
                    )
                rules_synced.append(rule_name)
            except Exception as exc:
                rule_warnings.append(_format_rule_warning(dataset, exc))

    return EvaluatorSyncReport(
        provider=resolved_provider,
        model=model,
        created=created,
        updated=updated,
        rules_synced=rules_synced,
        rule_warnings=rule_warnings,
    )
