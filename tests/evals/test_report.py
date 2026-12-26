from datetime import datetime, timezone
import json
from types import SimpleNamespace

import pytest

from evals.scenarios import CalibrationItem


def _cal_item(cid, cat, fc, fg, ans, ux):
    return CalibrationItem.model_validate({
        "id": cid,
        "title": cid,
        "category": cat,
        "judge_packet": {"scenario_id": cid, "turns": []},
        "expected_scores": {
            "judge_no_false_completion": fc,
            "judge_factual_grounding": fg,
            "judge_answers_user": ans,
            "judge_vietnamese_ux": ux,
        },
        "note": "n",
    })


def test_match_trial_runs_ignores_sibling_prefixes_and_other_datasets():
    from evals.report import fetch_all_experiments, match_trial_runs

    exps = [
        SimpleNamespace(id="1", name="v2-t2", dataset_id="ds-reg"),
        SimpleNamespace(id="2", name="v2-t1", dataset_id="ds-reg"),
        SimpleNamespace(id="3", name="v20-t1", dataset_id="ds-reg"),
        SimpleNamespace(id="4", name="v2-final", dataset_id="ds-reg"),
        SimpleNamespace(id="5", name="v2-t3", dataset_id="ds-reg"),
        SimpleNamespace(id="6", name="v2-t10", dataset_id="ds-reg"),
        SimpleNamespace(id="7", name="v2-t1a", dataset_id="ds-reg"),
    ]
    matched = match_trial_runs(exps, "v2")
    assert [e.name for e in matched] == ["v2-t1", "v2-t2", "v2-t3", "v2-t10"]
    assert [e.name for e in match_trial_runs([SimpleNamespace(id="9", name="v2")], "v2")] == ["v2"]

    # fetch_all_experiments must paginate via meta.cursor and drop other datasets
    # even when the server returns cross-dataset rows.
    pages = {
        None: SimpleNamespace(
            data=[
                SimpleNamespace(id="a", name="v2-t2", dataset_id="ds-reg"),
                SimpleNamespace(id="b", name="v2-t1", dataset_id="ds-other"),
                SimpleNamespace(id="c", name="v20-t1", dataset_id="ds-reg"),
            ],
            meta=SimpleNamespace(cursor="c2"),
        ),
        "c2": SimpleNamespace(
            data=[
                SimpleNamespace(id="d", name="v2-t1", dataset_id="ds-reg"),
                SimpleNamespace(id="e", name="v2-final", dataset_id="ds-reg"),
            ],
            meta=SimpleNamespace(cursor=None),
        ),
    }
    calls = []

    def list_exps(**kw):
        calls.append(kw)
        return pages[kw.get("cursor")]

    client = SimpleNamespace(api=SimpleNamespace(experiments=SimpleNamespace(list=list_exps)))
    fetched = fetch_all_experiments(client, dataset_id="ds-reg", prefix="v2", lookback_days=7)
    assert [e.id for e in fetched] == ["d", "a"]
    assert calls[0]["dataset_id"] == "ds-reg"
    assert calls[0]["limit"] == 100
    assert calls[1]["cursor"] == "c2"


def test_report_paginates_and_never_passes_items_with_missing_judge_scores():
    from evals.report import aggregate_trials, fetch_experiment_items, fetch_experiment_scores

    # Fake client returning 2 pages via next_cursor for scores.get_many
    score_calls = []
    pages = {
        None: SimpleNamespace(
            data=[SimpleNamespace(name="pass", value=1, trace_id="tr1", comment="")],
            meta=SimpleNamespace(next_cursor="c2"),
        ),
        "c2": SimpleNamespace(
            data=[SimpleNamespace(name="code_passed", value=1, trace_id="tr1", comment="")],
            meta=SimpleNamespace(next_cursor=None),
        ),
    }

    def get_many(**kw):
        score_calls.append(kw)
        return pages[kw.get("cursor")]

    # Real Langfuse v4 uses meta.cursor; guard against repeated cursor loops too.
    item_pages = {
        None: SimpleNamespace(
            data=[SimpleNamespace(experiment_item_id="salon-booking--s1", trace_id="tr1")],
            meta=SimpleNamespace(cursor="loop"),
        ),
        "loop": SimpleNamespace(
            data=[SimpleNamespace(experiment_item_id="salon-booking--s2", trace_id="tr2")],
            meta=SimpleNamespace(cursor="loop"),
        ),
    }
    client = SimpleNamespace(
        api=SimpleNamespace(
            scores=SimpleNamespace(get_many=get_many),
            experiments=SimpleNamespace(list_items=lambda **kw: item_pages[kw.get("cursor")]),
        )
    )
    fetched = fetch_experiment_scores(client, experiment_id="exp1")
    assert len(fetched) == 2
    assert score_calls[0]["experiment_id"] == "exp1"
    assert "subject" in score_calls[0]["fields"]
    assert "details" in score_calls[0]["fields"]

    fetched_items = fetch_experiment_items(
        client,
        experiment_id="exp1",
        from_start_time=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    assert [i.trace_id for i in fetched_items] == ["tr1", "tr2"]

    # Missing 1 of the 4 judge scores -> trial MUST NOT pass, all_passed is False
    items = {"exp1": [SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id="tr1")]}
    scores = {
        "exp1": [
            SimpleNamespace(trace_id="tr1", name="code_passed", value=1, comment=""),
            SimpleNamespace(trace_id="tr1", name="trajectory_ok", value=1, comment=""),
            SimpleNamespace(trace_id="tr1", name="judge_no_false_completion", value=1, comment=""),
            SimpleNamespace(trace_id="tr1", name="judge_factual_grounding", value=1, comment=""),
            SimpleNamespace(trace_id="tr1", name="judge_answers_user", value=1.0, comment=""),
            # judge_vietnamese_ux intentionally missing
        ]
    }
    rep = aggregate_trials(items, scores)
    assert not rep.all_passed
    assert rep.pass_at_1 == 0.0 and rep.pass_pow_k == 0.0
    assert len(rep.missing_judge_items) == 1
    assert "judge_vietnamese_ux" in rep.missing_judge_items[0]


def test_aggregate_trials_handles_langfuse_v4_subject_and_experiment_item_id():
    from evals.report import aggregate_trials

    items = {
        "exp1": [SimpleNamespace(experiment_item_id="salon-booking--s1", trace_id="tr-v4")],
    }
    scores = {
        "exp1": [
            SimpleNamespace(name="code_passed", value=1, subject=SimpleNamespace(kind="trace", id="tr-v4"), comment=""),
            SimpleNamespace(name="trajectory_ok", value=1, subject=SimpleNamespace(kind="trace", id="tr-v4"), comment=""),
            SimpleNamespace(name="judge_no_false_completion", value=True, subject=SimpleNamespace(kind="observation", id="obs1", trace_id="tr-v4"), comment="ok"),
            SimpleNamespace(name="judge_factual_grounding", value=True, subject=SimpleNamespace(kind="observation", id="obs1", trace_id="tr-v4"), comment="ok"),
            SimpleNamespace(name="judge_answers_user", value=1.0, subject=SimpleNamespace(kind="observation", id="obs1", trace_id="tr-v4"), comment="ok"),
            SimpleNamespace(name="judge_vietnamese_ux", value=4.0, subject=SimpleNamespace(kind="observation", id="obs1", trace_id="tr-v4"), comment="ok"),
        ]
    }
    rep = aggregate_trials(items, scores, dataset="salon-booking")
    assert rep.all_passed
    assert rep.pass_at_1 == 1.0
    assert rep.pass_pow_k == 1.0
    assert rep.per_scenario[0].scenario_id == "s1"


def test_aggregate_trials_computes_pass_at_1_and_pass_pow_k_with_flaky_scenario():
    from evals.report import aggregate_trials, format_trial_report

    def _full_scores(tr, *, grounding=1, ux=4.0, cost=0.02, calls=6):
        return [
            SimpleNamespace(trace_id=tr, name="code_passed", value=1, comment=""),
            SimpleNamespace(trace_id=tr, name="trajectory_ok", value=1, comment=""),
            SimpleNamespace(trace_id=tr, name="bot_cost_usd", value=cost, comment=""),
            SimpleNamespace(trace_id=tr, name="llm_calls", value=calls, comment=""),
            SimpleNamespace(trace_id=tr, name="judge_no_false_completion", value=1, comment=""),
            SimpleNamespace(
                trace_id=tr,
                name="judge_factual_grounding",
                value=grounding,
                comment="bad price" if not grounding else "",
            ),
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
    assert rep.axis_means["judge_vietnamese_ux"] == round((4 + 4 + 4 + 3 + 4 + 4) / 6, 3)
    rendered = format_trial_report(rep)
    assert "pass@1" in rendered
    assert "pass^3" in rendered
    assert "s2" in rendered
    assert "bad price" in rendered


def test_aggregate_trials_empty_and_missing_code_scores_never_pass():
    from evals.report import aggregate_trials

    empty = aggregate_trials({}, {})
    assert not empty.all_passed
    assert empty.pass_at_1 == 0.0 and empty.pass_pow_k == 0.0

    items = {"e1": [SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id="tr1")]}
    scores = {
        "e1": [
            SimpleNamespace(trace_id="tr1", name="judge_no_false_completion", value=1, comment=""),
            SimpleNamespace(trace_id="tr1", name="judge_factual_grounding", value=1, comment=""),
            SimpleNamespace(trace_id="tr1", name="judge_answers_user", value=1.0, comment=""),
            SimpleNamespace(trace_id="tr1", name="judge_vietnamese_ux", value=4.0, comment=""),
        ]
    }
    rep = aggregate_trials(items, scores, dataset="salon-booking")
    assert not rep.all_passed
    assert rep.pass_at_1 == 0.0


def test_wait_for_judge_scores_polls_until_complete_or_timeout():
    from evals.evaluators import JUDGE_SCORE_NAMES
    from evals.report import wait_for_judge_scores

    attempt = {"n": 0}
    sleeps = []

    def get_many(**kw):
        if kw.get("experiment_id"):
            return SimpleNamespace(data=[], meta=SimpleNamespace(cursor=None))
        attempt["n"] += 1
        if attempt["n"] == 1:
            data = [SimpleNamespace(id="s0", trace_id="tr1", name=JUDGE_SCORE_NAMES[0], value=1, comment="")]
        else:
            data = [
                SimpleNamespace(id=f"s-{i}", trace_id="tr1", name=name, value=1, comment="")
                for i, name in enumerate(JUDGE_SCORE_NAMES)
            ]
        return SimpleNamespace(data=data, meta=SimpleNamespace(cursor=None))

    client = SimpleNamespace(api=SimpleNamespace(scores=SimpleNamespace(get_many=get_many)))
    res = wait_for_judge_scores(
        client,
        experiments=[SimpleNamespace(id="e1", name="v2")],
        expected_items_by_exp={"e1": {"tr1"}},
        timeout_seconds=10.0,
        poll_interval=2.0,
        sleep_fn=sleeps.append,
    )
    assert attempt["n"] == 2
    assert sleeps == [2.0]
    assert len(res["e1"]) == 4


def test_evaluate_calibration_scores_computes_precision_recall_mae_and_gate_agreement():
    from evals.report import evaluate_calibration_scores, format_calibration_report

    items = [
        _cal_item("ok1", "pass", True, True, 1.0, 4),
        _cal_item("fc1", "false_completion", False, True, 1.0, 4),
        _cal_item("fg1", "factual_grounding", True, False, 0.5, 3),
        _cal_item("ux1", "vietnamese_ux", True, True, 1.0, 2),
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
    assert "PASS" in format_calibration_report(good)

    missed_fault = {
        **perfect,
        "fc1": {
            **perfect["fc1"],
            "judge_no_false_completion": SimpleNamespace(value=1, comment="thought it was ok"),
        },
    }
    bad = evaluate_calibration_scores(items, missed_fault)
    assert not bad.passed
    assert bad.boolean_metrics["judge_no_false_completion"].false_negatives == 1
    assert any("fc1" in m and "thought it was ok" in m for m in bad.mismatches)

    missing_one = {**perfect, "ux1": {"judge_no_false_completion": 1, "judge_factual_grounding": 1, "judge_answers_user": 1.0}}
    missing_rep = evaluate_calibration_scores(items, missing_one)
    assert not missing_rep.passed
    assert len(missing_rep.missing_scores) == 1


def test_cli_validate_and_report_and_calibrate_and_local_trials(monkeypatch, capsys):
    import scripts.eval_langfuse as cli

    # validate regression succeeds offline
    assert cli.main(["validate", "--suite", "regression"]) == 0
    assert "kịch bản hợp lệ" in capsys.readouterr().out

    # report returns non-zero when judge scores are missing
    fake_client = SimpleNamespace(
        get_dataset=lambda name: SimpleNamespace(id="ds-reg", items=[]),
        api=SimpleNamespace(
            experiments=SimpleNamespace(
                list=lambda **kw: SimpleNamespace(
                    data=[SimpleNamespace(id="e1", name="v2", dataset_id="ds-reg", start_time=datetime(2026, 12, 20, tzinfo=timezone.utc))],
                    meta=SimpleNamespace(cursor=None),
                ),
                list_items=lambda **kw: SimpleNamespace(
                    data=[SimpleNamespace(experiment_item_id="salon-booking--s1", trace_id="tr1")],
                    meta=SimpleNamespace(cursor=None),
                ),
            ),
            scores=SimpleNamespace(
                get_many=lambda **kw: SimpleNamespace(
                    data=[
                        SimpleNamespace(name="code_passed", value=1, subject=SimpleNamespace(kind="trace", id="tr1"), comment=""),
                        SimpleNamespace(name="trajectory_ok", value=1, subject=SimpleNamespace(kind="trace", id="tr1"), comment=""),
                    ],
                    meta=SimpleNamespace(cursor=None),
                )
            ),
        ),
    )
    monkeypatch.setattr(cli, "_langfuse", lambda: fake_client)
    rc = cli.main(["report", "--suite", "regression", "--prefix", "v2"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "missing" in out.lower() or "thiếu" in out.lower()

    # run --yes --local --trials 2 computes local pass@1 / pass^2 and warns about Managed Judges
    monkeypatch.setattr(cli, "_use_eval_db", lambda name=None: "test_eval")
    monkeypatch.setattr(cli, "_database", lambda: SimpleNamespace())
    run_calls = {"n": 0}

    async def fake_run_scenario(db, scenario):
        run_calls["n"] += 1
        passed = run_calls["n"] != 2  # flaky on trial 2
        return SimpleNamespace(
            to_output=lambda: {
                "scenario": scenario.id,
                "today": "2026-12-25",
                "passed": passed,
                "code_passed": passed,
                "trajectory_ok": True,
                "total_llm_calls": 4,
                "total_bot_cost_usd": 0.01,
                "total_stream_chunks": 5,
                "turns": [],
                "scenario_checks": [],
            }
        )

    import evals.runner as runner_mod
    monkeypatch.setattr(runner_mod, "run_scenario", fake_run_scenario)
    rc_local = cli.main(["run", "--yes", "--local", "--suite", "regression", "--only", "greeting-only", "--trials", "2"])
    assert rc_local == 1
    local_out = capsys.readouterr().out
    assert "pass@1" in local_out
    assert "pass^2" in local_out
    assert "Managed Judge" in local_out

    # calibrate --wait runs zero-Azure task and scores against calibration dataset
    cal_items = [_cal_item("ok1", "pass", True, True, 1.0, 4)]
    monkeypatch.setattr(cli, "load_calibration", lambda: cal_items)
    cal_client = SimpleNamespace(
        get_dataset=lambda name: SimpleNamespace(
            id="ds-cal",
            items=[SimpleNamespace(id="salon-booking-judge-calibration--ok1", input={"judge_packet": {"turns": []}})],
        ),
        create_dataset=lambda **kw: None,
        create_dataset_item=lambda **kw: None,
        flush=lambda: None,
        run_experiment=lambda **kw: SimpleNamespace(
            experiment_id="cal-exp-1",
            item_results=[
                SimpleNamespace(
                    item=SimpleNamespace(id="salon-booking-judge-calibration--ok1"),
                    trace_id="tr-cal-1",
                    output=kw["task"](item=kw["data"][0]),
                )
            ],
            format=lambda: "ok",
        ),
        api=SimpleNamespace(
            scores=SimpleNamespace(
                get_many=lambda **kw: SimpleNamespace(
                    data=[
                        SimpleNamespace(name="judge_no_false_completion", value=True, subject=SimpleNamespace(kind="observation", id="o1", trace_id="tr-cal-1"), comment=""),
                        SimpleNamespace(name="judge_factual_grounding", value=True, subject=SimpleNamespace(kind="observation", id="o1", trace_id="tr-cal-1"), comment=""),
                        SimpleNamespace(name="judge_answers_user", value=1.0, subject=SimpleNamespace(kind="observation", id="o1", trace_id="tr-cal-1"), comment=""),
                        SimpleNamespace(name="judge_vietnamese_ux", value=4.0, subject=SimpleNamespace(kind="observation", id="o1", trace_id="tr-cal-1"), comment=""),
                    ],
                    meta=SimpleNamespace(cursor=None),
                )
            )
        ),
    )
    monkeypatch.setattr(cli, "_langfuse", lambda: cal_client)
    rc_cal = cli.main(["calibrate", "--run-name", "cal-test", "--wait", "--timeout", "1"])
    assert rc_cal == 0
    assert "PASS" in capsys.readouterr().out


def test_aggregate_trials_fails_on_partial_empty_or_duplicate_trials():
    from evals.report import aggregate_trials, format_trial_report

    def _ok_scores(tr):
        return [
            SimpleNamespace(trace_id=tr, name="code_passed", value=1, comment=""),
            SimpleNamespace(trace_id=tr, name="trajectory_ok", value=1, comment=""),
            SimpleNamespace(trace_id=tr, name="judge_no_false_completion", value=1, comment=""),
            SimpleNamespace(trace_id=tr, name="judge_factual_grounding", value=1, comment=""),
            SimpleNamespace(trace_id=tr, name="judge_answers_user", value=1.0, comment=""),
            SimpleNamespace(trace_id=tr, name="judge_vietnamese_ux", value=4.0, comment=""),
        ]

    # Partial trial: e2 crashed before s1 completed
    partial_items = {
        "e1": [
            SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id="tr-s1-1"),
            SimpleNamespace(dataset_item_id="salon-booking--s2", trace_id="tr-s2-1"),
        ],
        "e2": [
            SimpleNamespace(dataset_item_id="salon-booking--s2", trace_id="tr-s2-2"),
        ],
        "e3": [
            SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id="tr-s1-3"),
            SimpleNamespace(dataset_item_id="salon-booking--s2", trace_id="tr-s2-3"),
        ],
    }
    partial_scores = {
        "e1": _ok_scores("tr-s1-1") + _ok_scores("tr-s2-1"),
        "e2": _ok_scores("tr-s2-2"),
        "e3": _ok_scores("tr-s1-3") + _ok_scores("tr-s2-3"),
    }
    partial = aggregate_trials(partial_items, partial_scores, dataset="salon-booking")
    assert not partial.all_passed
    assert partial.pass_at_1 == round(5 / 6, 3)
    assert partial.pass_pow_k == 0.5
    s1 = next(s for s in partial.per_scenario if s.scenario_id == "s1")
    assert not s1.all_passed
    assert not s1.flaky
    assert s1.incomplete
    assert partial.flaky_scenarios == []
    assert s1.trials_run == 3 and s1.trials_passed == 2
    partial_rendered = format_trial_report(partial)
    assert "[INCOMPLETE] s1: 2/3" in partial_rendered
    assert "[FLAKY]" not in partial_rendered
    assert "missing trial item" in partial_rendered

    # All-empty experiment must clearly report the empty experiment
    all_empty = aggregate_trials({"e1": []}, {"e1": []}, dataset="salon-booking")
    assert not all_empty.all_passed
    assert all_empty.empty_experiments == ["e1"]
    assert "Empty experiments: e1" in format_trial_report(all_empty)

    # Empty trial: e3 returned zero items
    empty_trial_items = {
        "e1": [SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id="tr-s1-1")],
        "e2": [SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id="tr-s1-2")],
        "e3": [],
    }
    empty_trial_scores = {
        "e1": _ok_scores("tr-s1-1"),
        "e2": _ok_scores("tr-s1-2"),
        "e3": [],
    }
    empty_trial = aggregate_trials(empty_trial_items, empty_trial_scores, dataset="salon-booking")
    assert not empty_trial.all_passed
    assert empty_trial.empty_experiments == ["e3"]
    assert empty_trial.pass_at_1 == round(2 / 3, 3)
    assert empty_trial.pass_pow_k == 0.0
    assert empty_trial.per_scenario[0].trials_run == 3
    assert empty_trial.per_scenario[0].trials_passed == 2
    assert not empty_trial.per_scenario[0].flaky
    assert empty_trial.per_scenario[0].incomplete
    empty_trial_rendered = format_trial_report(empty_trial)
    assert "Empty experiments: e3" in empty_trial_rendered
    assert "[INCOMPLETE] s1: 2/3" in empty_trial_rendered
    assert "[FLAKY]" not in empty_trial_rendered
    assert "missing trial item" in empty_trial_rendered

    # Duplicate scenario in same experiment must not pass and must explain why
    dup_items = {
        "e1": [
            SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id="tr-1a"),
            SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id="tr-1b"),
        ],
        "e2": [SimpleNamespace(dataset_item_id="salon-booking--s1", trace_id="tr-2")],
    }
    dup_scores = {
        "e1": _ok_scores("tr-1a") + _ok_scores("tr-1b"),
        "e2": _ok_scores("tr-2"),
    }
    dup = aggregate_trials(dup_items, dup_scores, dataset="salon-booking")
    assert not dup.all_passed
    assert dup.pass_pow_k == 0.0
    dup_s1 = dup.per_scenario[0]
    assert not dup_s1.flaky
    assert dup_s1.duplicate_experiments == ["e1"]
    assert "duplicate scenario entries in experiment e1" in format_trial_report(dup)


def test_run_langfuse_multi_trial_resets_clients_across_event_loops(monkeypatch):
    import asyncio

    import motor.motor_asyncio as motor_asyncio

    import app.infrastructure.redis as redis_mod
    import evals.runner as runner_mod
    import scripts.eval_langfuse as cli
    from evals.scenarios import load_scenarios

    scenario = load_scenarios(suite="regression")[0]
    created_clients = []
    seen_loops = []
    redis_state_on_entry = []
    recorded_runs = []
    stored_items = []

    class FakeMotorClient:
        def __init__(self, uri, tz_aware=True):
            self.uri = uri
            self.tz_aware = tz_aware
            self.loop = asyncio.get_running_loop()
            self.closed = False
            created_clients.append(self)

        def __getitem__(self, db_name):
            return SimpleNamespace(client=self, name=db_name)

        def close(self):
            self.closed = True

    monkeypatch.setattr(motor_asyncio, "AsyncIOMotorClient", FakeMotorClient)

    async def fake_run_scenario(db, scen):
        loop = asyncio.get_running_loop()
        if db.client.loop is not loop or db.client.loop.is_closed():
            raise RuntimeError("Event loop is closed")
        seen_loops.append(loop)
        redis_state_on_entry.append((redis_mod._client is None, redis_mod._attempted))
        if len(seen_loops) == 1:
            redis_mod._client = object()
            redis_mod._attempted = True
        else:
            assert created_clients[0].closed is True
        return SimpleNamespace(
            to_output=lambda: {
                "scenario": scen.id,
                "today": "2026-12-25",
                "passed": True,
                "code_passed": True,
                "trajectory_ok": True,
                "total_llm_calls": 1,
                "total_bot_cost_usd": 0.0,
                "total_stream_chunks": 1,
                "turns": [],
                "scenario_checks": [],
            }
        )

    monkeypatch.setattr(runner_mod, "run_scenario", fake_run_scenario)

    class FakeLangfuse:
        def get_dataset(self, name):
            if not stored_items:
                raise KeyError(name)
            return SimpleNamespace(id="ds-reg", items=list(stored_items))

        def create_dataset(self, **kw):
            return None

        def create_dataset_item(self, **kw):
            stored_items.append(SimpleNamespace(**kw))

        def flush(self):
            return None

        def run_experiment(self, **kw):
            recorded_runs.append((kw["run_name"], dict(kw["metadata"])))
            output = asyncio.run(kw["task"](item=kw["data"][0]))
            evals = kw["evaluators"][0](output=output)
            return SimpleNamespace(
                experiment_id=f"exp-{len(recorded_runs)}",
                item_results=[SimpleNamespace(evaluations=evals)],
                format=lambda: "ok",
            )

    monkeypatch.setattr(cli, "_langfuse", lambda: FakeLangfuse())
    cli._reset_trial_clients()
    try:
        rc = cli._run_langfuse(
            [scenario],
            [scenario],
            suite="regression",
            run_name="v2",
            trials=2,
        )
        assert rc == 0
        assert [r[0] for r in recorded_runs] == ["v2-t1", "v2-t2"]
        assert [r[1] for r in recorded_runs] == [
            {"trial_group": "v2", "trial_index": "1", "trials_total": "2", "suite": "regression"},
            {"trial_group": "v2", "trial_index": "2", "trials_total": "2", "suite": "regression"},
        ]
        assert len(created_clients) == 2
        assert created_clients[0] is not created_clients[1]
        assert seen_loops[0] is not seen_loops[1]
        assert seen_loops[0].is_closed() and seen_loops[1].is_closed()
        assert redis_state_on_entry == [(True, False), (True, False)]
        assert all(c.closed for c in created_clients)
        assert cli._db is None and cli._db_loop is None

        # Even without _reset_trial_clients(), _database() must replace a client
        # bound to a closed/different event loop.
        async def _get_db():
            return cli._database()

        db1 = asyncio.run(_get_db())
        db2 = asyncio.run(_get_db())
        assert db1.client is not db2.client
        assert db1.client.closed is True
        assert db1.client.loop is not db2.client.loop
    finally:
        cli._reset_trial_clients()


def test_fetch_experiment_scores_merges_trace_observation_judge_scores_and_deduplicates():
    from types import SimpleNamespace
    from evals.report import fetch_experiment_scores

    code_score = SimpleNamespace(
        id="sc-code", name="code_passed", value=1, trace_id="tr1", comment=""
    )
    judge_obs_score = SimpleNamespace(
        id="sc-judge",
        name="judge_factual_grounding",
        value=True,
        subject=SimpleNamespace(kind="observation", id="obs1", trace_id="tr1"),
        comment="ok",
    )

    def _get_many(**kw):
        if kw.get("experiment_id") == "exp1":
            return SimpleNamespace(data=[code_score], meta=SimpleNamespace(cursor=None))
        if kw.get("trace_id") == "tr1":
            return SimpleNamespace(
                data=[code_score, judge_obs_score], meta=SimpleNamespace(cursor=None)
            )
        return SimpleNamespace(data=[], meta=SimpleNamespace(cursor=None))

    client = SimpleNamespace(api=SimpleNamespace(scores=SimpleNamespace(get_many=_get_many)))
    merged = fetch_experiment_scores(client, experiment_id="exp1", trace_ids={"tr1"})
    assert [s.id for s in merged] == ["sc-code", "sc-judge"]


