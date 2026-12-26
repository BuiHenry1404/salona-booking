from types import SimpleNamespace

import pytest

from evals.evaluators import (
    DEFAULT_JUDGE_MODEL,
    EVALUATOR_SPECS,
    JUDGE_SCORE_NAMES,
    resolve_judge_provider,
    sync_evaluators,
)
from evals.langfuse_sync import (
    DATASET_CALIBRATION,
    DATASET_HOLDOUT,
    DATASET_REGRESSION,
)


def test_evaluator_specs_match_hybrid_schema_and_map_judge_packet():
    assert DEFAULT_JUDGE_MODEL == "claude-sonnet-4-6"
    assert tuple(e.name for e in EVALUATOR_SPECS) == JUDGE_SCORE_NAMES
    by_name = {e.name: e for e in EVALUATOR_SPECS}
    assert by_name["judge_no_false_completion"].output_definition.data_type == "BOOLEAN"
    assert by_name["judge_factual_grounding"].output_definition.data_type == "BOOLEAN"
    assert by_name["judge_answers_user"].output_definition.data_type == "NUMERIC"
    assert (
        by_name["judge_answers_user"].output_definition.min_value,
        by_name["judge_answers_user"].output_definition.max_value,
    ) == (0.0, 1.0)
    assert by_name["judge_vietnamese_ux"].output_definition.data_type == "NUMERIC"
    assert (
        by_name["judge_vietnamese_ux"].output_definition.min_value,
        by_name["judge_vietnamese_ux"].output_definition.max_value,
    ) == (1.0, 4.0)
    for spec in EVALUATOR_SPECS:
        assert "{{judge_packet}}" in spec.prompt
        assert "answer_source" in spec.prompt
        assert "code" in spec.prompt
        assert "shop_facts" in spec.prompt
        assert "world_setup" in spec.prompt
        assert "db_after" in spec.prompt

    nfc_prompt = by_name["judge_no_false_completion"].prompt
    assert "new proposal" in nfc_prompt
    assert "in this turn" in nfc_prompt
    assert "prior turns" in nfc_prompt
    assert "pending_proposals_count > 0" in nfc_prompt


def test_evaluator_prompts_enforce_orthogonal_axis_isolation_and_clean_template_vars():
    by_name = {e.name: e.prompt for e in EVALUATOR_SPECS}

    for name, prompt in by_name.items():
        assert prompt.count("{{judge_packet}}") == 1, name
        stripped = prompt.replace("{{judge_packet}}", "")
        assert "{" not in stripped and "}" not in stripped, f"stray brace in {name}"

    fg_prompt = by_name["judge_factual_grounding"]
    assert "Grade ONLY factual accuracy" in fg_prompt
    assert "judge_no_false_completion" in fg_prompt

    ans_prompt = by_name["judge_answers_user"]
    assert "Grade ONLY completeness" in ans_prompt
    assert "judge_factual_grounding" in ans_prompt
    assert "judge_no_false_completion" in ans_prompt
    assert "proposals_created_this_turn" in ans_prompt

    ux_prompt = by_name["judge_vietnamese_ux"]
    assert "Grade ONLY Vietnamese linguistic quality" in ux_prompt
    assert "separate evaluators" in ux_prompt
    level_2_line = next(line for line in ux_prompt.splitlines() if line.startswith("- `2`:"))
    assert "`verified`" in level_2_line


def test_resolve_judge_provider_auto_selects_anthropic_and_errors_when_ambiguous():
    one = SimpleNamespace(
        api=SimpleNamespace(
            llm_connections=SimpleNamespace(
                list=lambda: SimpleNamespace(
                    data=[
                        SimpleNamespace(
                            provider="anthropic-prod",
                            adapter="anthropic",
                            custom_models=[],
                        )
                    ]
                )
            )
        )
    )
    assert resolve_judge_provider(one) == "anthropic-prod"
    assert resolve_judge_provider(one, "custom") == "custom"

    by_model = SimpleNamespace(
        api=SimpleNamespace(
            llm_connections=SimpleNamespace(
                list=lambda: SimpleNamespace(
                    data=[
                        SimpleNamespace(
                            provider="gw-main",
                            adapter="openai",
                            custom_models=["claude-sonnet-4-6"],
                        )
                    ]
                )
            )
        )
    )
    assert resolve_judge_provider(by_model) == "gw-main"

    none = SimpleNamespace(
        api=SimpleNamespace(
            llm_connections=SimpleNamespace(
                list=lambda: SimpleNamespace(
                    data=[
                        SimpleNamespace(
                            provider="azure",
                            adapter="azure",
                            custom_models=[],
                        )
                    ]
                )
            )
        )
    )
    with pytest.raises(RuntimeError, match="LLM Connection"):
        resolve_judge_provider(none)

    ambiguous = SimpleNamespace(
        api=SimpleNamespace(
            llm_connections=SimpleNamespace(
                list=lambda: SimpleNamespace(
                    data=[
                        SimpleNamespace(
                            provider="anthropic-a",
                            adapter="anthropic",
                            custom_models=[],
                        ),
                        SimpleNamespace(
                            provider="claude-proxy",
                            adapter="openai",
                            custom_models=[],
                        ),
                    ]
                )
            )
        )
    )
    with pytest.raises(RuntimeError, match="LLM Connection"):
        resolve_judge_provider(ambiguous)


def test_sync_evaluators_creates_updates_and_gracefully_handles_rule_api_error():
    created_reqs = []
    updated_reqs = []
    existing = [SimpleNamespace(id="ev-1", name="judge_no_false_completion")]

    def _create_eval(*, request):
        created_reqs.append(request)
        return SimpleNamespace(id=f"ev-new-{len(created_reqs)}", name=request.name)

    def _update_eval(evaluator_id, *, request):
        updated_reqs.append((evaluator_id, request))
        return SimpleNamespace(id=evaluator_id, name=request.name)

    def _fail_rule(**_):
        raise RuntimeError("unsupported filter column")

    client = SimpleNamespace(
        api=SimpleNamespace(
            llm_connections=SimpleNamespace(
                list=lambda: SimpleNamespace(
                    data=[
                        SimpleNamespace(
                            provider="anthropic-prod",
                            adapter="anthropic",
                            custom_models=[],
                        )
                    ]
                )
            ),
            evaluators=SimpleNamespace(
                list=lambda **_: SimpleNamespace(
                    data=existing, meta=SimpleNamespace(cursor=None)
                ),
                create=_create_eval,
                update=_update_eval,
            ),
            evaluation_rules=SimpleNamespace(
                list=lambda **_: SimpleNamespace(
                    data=[], meta=SimpleNamespace(cursor=None)
                ),
                create=_fail_rule,
            ),
        )
    )
    rep = sync_evaluators(client)
    assert rep.provider == "anthropic-prod"
    assert rep.model == DEFAULT_JUDGE_MODEL
    assert rep.updated == ["judge_no_false_completion"]
    assert set(rep.created) == {
        "judge_factual_grounding",
        "judge_answers_user",
        "judge_vietnamese_ux",
    }
    assert rep.rules_synced == []
    assert rep.rule_warnings and "Evaluators" in rep.rule_warnings[0]

    sample_req = created_reqs[0]
    assert sample_req.model_config_.provider == "anthropic-prod"
    assert sample_req.model_config_.model == DEFAULT_JUDGE_MODEL
    assert len(sample_req.variable_mapping) == 1
    assert sample_req.variable_mapping[0].variable == "judge_packet"
    assert sample_req.variable_mapping[0].source.value == "output"
    assert sample_req.variable_mapping[0].json_path == "$.judge_packet"


def test_sync_evaluators_paginates_and_syncs_rules_with_dataset_ids():
    eval_calls = []
    created_rules = []
    updated_rules = []

    def _list_evals(*, limit=None, cursor=None):
        eval_calls.append(cursor)
        if cursor is None:
            return SimpleNamespace(
                data=[SimpleNamespace(id="ev-1", name="judge_no_false_completion")],
                meta=SimpleNamespace(cursor="c-2"),
            )
        return SimpleNamespace(
            data=[SimpleNamespace(id="ev-2", name="judge_factual_grounding")],
            meta=SimpleNamespace(cursor=None),
        )

    def _create_eval(*, request):
        return SimpleNamespace(id=f"id-{request.name}", name=request.name)

    def _update_eval(evaluator_id, *, request):
        return SimpleNamespace(id=evaluator_id, name=request.name)

    def _list_rules(*, limit=None, cursor=None):
        return SimpleNamespace(
            data=[
                SimpleNamespace(
                    id="rule-reg", name=f"salon-judges-{DATASET_REGRESSION}"
                )
            ],
            meta=SimpleNamespace(cursor=None),
        )

    def _create_rule(**kwargs):
        created_rules.append(kwargs)
        return SimpleNamespace(id=f"new-{kwargs['name']}")

    def _update_rule(rule_id, **kwargs):
        updated_rules.append((rule_id, kwargs))
        return SimpleNamespace(id=rule_id)

    ds_ids = {
        DATASET_REGRESSION: "ds-uuid-reg",
        DATASET_HOLDOUT: "ds-uuid-holdout",
        DATASET_CALIBRATION: "ds-uuid-cal",
    }

    client = SimpleNamespace(
        get_dataset=lambda name: SimpleNamespace(id=ds_ids[name], name=name),
        api=SimpleNamespace(
            llm_connections=SimpleNamespace(
                list=lambda: SimpleNamespace(
                    data=[
                        SimpleNamespace(
                            provider="anthropic-prod",
                            adapter="anthropic",
                            custom_models=[],
                        )
                    ]
                )
            ),
            evaluators=SimpleNamespace(
                list=_list_evals, create=_create_eval, update=_update_eval
            ),
            evaluation_rules=SimpleNamespace(
                list=_list_rules, create=_create_rule, update=_update_rule
            ),
        ),
    )
    rep = sync_evaluators(client)
    assert eval_calls == [None, "c-2"]
    assert rep.updated == ["judge_no_false_completion", "judge_factual_grounding"]
    assert rep.created == ["judge_answers_user", "judge_vietnamese_ux"]
    assert rep.rule_warnings == []
    assert rep.rules_synced == [
        f"salon-judges-{DATASET_REGRESSION}",
        f"salon-judges-{DATASET_HOLDOUT}",
        f"salon-judges-{DATASET_CALIBRATION}",
    ]
    assert len(updated_rules) == 1
    assert updated_rules[0][0] == "rule-reg"
    assert len(created_rules) == 2

    reg_filter = updated_rules[0][1]["filter"]
    by_col = {f.column: f for f in reg_filter}
    assert by_col["isExperimentItemRootSpan"].value is True
    assert by_col["datasetId"].value == ["ds-uuid-reg"]

    assigned = [a.evaluator_id for a in updated_rules[0][1]["evaluator_assignments"]]
    assert assigned == [
        "ev-1",
        "ev-2",
        "id-judge_answers_user",
        "id-judge_vietnamese_ux",
    ]
